
"""
GOLD SCALPER AI
File: trading/broker_adapter.py

Broker execution adapter interfaces.

Supported architecture:
    MT4       -> dedicated MT4 execution connector
    MT5       -> dedicated MT5 execution connector
    Exness API -> dedicated Exness API connector

Important:
- MT4 and MT5 are separate execution platforms.
- Exness API is not an MT4/MT5 terminal connection.
- Tick-level strategy execution must remain close to the broker.
- Central API services should handle account control and telemetry,
  not forward every market tick.
- Unknown command outcomes must never trigger blind order retries.
- Reconcile broker state before retrying an uncertain command.

Legacy MT5 bridge classes remain temporarily for compatibility.
They are not an endorsement of Oracle infrastructure.
"""

from __future__ import annotations

import asyncio
import math

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Optional


# ============================================================
# EXCEPTIONS
# ============================================================

class BrokerAdapterError(Exception):
    """Base exception for broker adapter failures."""


class BrokerAuthenticationError(BrokerAdapterError):
    """Broker connector authentication failed."""


class BrokerConnectionError(BrokerAdapterError):
    """Broker connector is unavailable."""


class BrokerRequestError(BrokerAdapterError):
    """Broker rejected or could not process a request."""


class BrokerResponseError(BrokerRequestError):
    """Broker returned an invalid response."""


class BrokerCommandTimeout(BrokerAdapterError):
    """
    Execution state is unknown.

    The caller must reconcile broker positions and order history
    before considering another submission.
    """

    def __init__(self, message, command_id=None):
        super().__init__(message)
        self.command_id = command_id


class BrokerStateUnavailable(BrokerAdapterError):
    """A trustworthy broker snapshot is unavailable."""


class BrokerPlatformNotImplemented(BrokerAdapterError):
    """The requested platform connector is not implemented."""


# ============================================================
# VALIDATION
# ============================================================

SUPPORTED_PLATFORMS = {
    "MT4",
    "MT5",
    "EXNESS_API",
}


def normalize_platform(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("platform must be a string")

    platform = value.strip().upper().replace("-", "_")

    aliases = {
        "EXNESS": "EXNESS_API",
        "EXNESSAPI": "EXNESS_API",
        "EXNESS_API": "EXNESS_API",
        "METATRADER4": "MT4",
        "METATRADER5": "MT5",
    }

    platform = aliases.get(platform, platform)

    if platform not in SUPPORTED_PLATFORMS:
        raise ValueError("unsupported_platform")

    return platform


def finite_number(value, name, minimum=None):
    if isinstance(value, bool):
        raise ValueError(f"{name} must be numeric")

    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{name} must be numeric") from exc

    if not math.isfinite(number):
        raise ValueError(f"{name} must be finite")

    if minimum is not None and number < minimum:
        raise ValueError(f"{name} must be at least {minimum}")

    return number


def required_text(value, name):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} is required")

    return value.strip()


# ============================================================
# ACCOUNT CONFIGURATION
# ============================================================

@dataclass(frozen=True)
class BrokerAccountConfig:
    account_id: str
    platform: str
    timeout: float = 10.0

    def __post_init__(self):
        object.__setattr__(
            self,
            "account_id",
            required_text(self.account_id, "account_id"),
        )

        object.__setattr__(
            self,
            "platform",
            normalize_platform(self.platform),
        )

        object.__setattr__(
            self,
            "timeout",
            finite_number(
                self.timeout,
                "timeout",
                minimum=0.000001,
            ),
        )


# ============================================================
# BROKER ADAPTER INTERFACE
# ============================================================

class BrokerAdapterBase(ABC):
    """
    Common interface for broker-specific execution connectors.

    Each implementation must be isolated to one trading account.
    """

    def __init__(self, config: BrokerAccountConfig):
        if not isinstance(config, BrokerAccountConfig):
            raise TypeError("config must be BrokerAccountConfig")

        self.config = config
        self.account_id = config.account_id
        self.platform = config.platform
        self._closed = False

    def _ensure_open(self):
        if self._closed:
            raise BrokerConnectionError(
                "Broker adapter has been closed"
            )

    @abstractmethod
    async def health_check(self) -> dict[str, Any]:
        raise NotImplementedError

    @abstractmethod
    async def get_account_information(self) -> dict[str, Any]:
        raise NotImplementedError

    @abstractmethod
    async def get_positions(self) -> list[dict[str, Any]]:
        raise NotImplementedError

    @abstractmethod
    async def get_symbol_price(self, symbol: str) -> dict[str, Any]:
        raise NotImplementedError

    @abstractmethod
    async def execute_action(
        self,
        action: dict[str, Any],
    ) -> dict[str, Any]:
        raise NotImplementedError

    @abstractmethod
    async def close(self):
        raise NotImplementedError

    async def get_broker_snapshot(
        self,
        symbol: Optional[str] = None,
    ) -> dict[str, Any]:
        self._ensure_open()

        account, positions = await asyncio.gather(
            self.get_account_information(),
            self.get_positions(),
        )

        snapshot = {
            "account_id": self.account_id,
            "platform": self.platform,
            "account": account,
            "positions": positions,
        }

        if symbol:
            snapshot["price"] = await self.get_symbol_price(symbol)

        return snapshot


# ============================================================
# CONNECTOR REGISTRY
# ============================================================

class BrokerConnectorRegistry:
    """
    Stores one isolated adapter per trading account.

    Connector factories must be registered by the application
    after their implementations are available.
    """

    def __init__(self):
        self._clients: dict[str, BrokerAdapterBase] = {}
        self._factories = {}
        self._lock = asyncio.Lock()

    def register_factory(self, platform: str, factory):
        platform = normalize_platform(platform)

        if not callable(factory):
            raise TypeError("factory must be callable")

        self._factories[platform] = factory

    async def register_account(
        self,
        account_id: str,
        platform: str,
        credentials: dict[str, Any],
        settings: Optional[dict[str, Any]] = None,
    ) -> BrokerAdapterBase:
        account_id = required_text(account_id, "account_id")
        platform = normalize_platform(platform)

        if not isinstance(credentials, dict):
            raise ValueError("credentials must be a dictionary")

        if settings is None:
            settings = {}

        if not isinstance(settings, dict):
            raise ValueError("settings must be a dictionary")

        factory = self._factories.get(platform)

        if factory is None:
            raise BrokerPlatformNotImplemented(
                f"No {platform} connector has been registered"
            )

        config = BrokerAccountConfig(
            account_id=account_id,
            platform=platform,
            timeout=settings.get("timeout", 10.0),
        )

        # Build the replacement before removing the current adapter.
        client = factory(
            config=config,
            credentials=dict(credentials),
            settings=dict(settings),
        )

        if not isinstance(client, BrokerAdapterBase):
            raise TypeError(
                "Connector factory must return BrokerAdapterBase"
            )

        async with self._lock:
            previous = self._clients.get(account_id)

            self._clients[account_id] = client

            if previous is not None:
                await previous.close()

        return client

    async def get_account_client(
        self,
        account_id: str,
        platform: Optional[str] = None,
    ) -> BrokerAdapterBase:
        account_id = required_text(account_id, "account_id")

        client = self._clients.get(account_id)

        if client is None:
            raise BrokerConnectionError(
                "No broker connector registered for this account"
            )

        if platform is not None:
            expected = normalize_platform(platform)

            if client.platform != expected:
                raise BrokerRequestError(
                    "Account platform does not match connector"
                )

        client._ensure_open()
        return client

    async def remove_account(self, account_id: str):
        account_id = required_text(account_id, "account_id")

        async with self._lock:
            client = self._clients.pop(account_id, None)

        if client is not None:
            await client.close()

    async def health_check(self, account_id: str):
        client = await self.get_account_client(account_id)
        return await client.health_check()

    async def get_positions(self, account_id: str):
        client = await self.get_account_client(account_id)
        return await client.get_positions()

    async def get_account_information(self, account_id: str):
        client = await self.get_account_client(account_id)
        return await client.get_account_information()

    async def get_symbol_price(self, account_id: str, symbol: str):
        client = await self.get_account_client(account_id)
        return await client.get_symbol_price(symbol)

    async def get_broker_snapshot(
        self,
        account_id: str,
        symbol: Optional[str] = None,
    ):
        client = await self.get_account_client(account_id)
        return await client.get_broker_snapshot(symbol)

    async def execute_action(
        self,
        account_id: str,
        action: dict[str, Any],
    ):
        client = await self.get_account_client(account_id)
        return await client.execute_action(action)

    async def close(self):
        async with self._lock:
            clients = list(self._clients.values())
            self._clients.clear()

        await asyncio.gather(
            *(client.close() for client in clients),
            return_exceptions=True,
        )


# ============================================================
# LEGACY MT5 BRIDGE COMPATIBILITY
# ============================================================

class MT5BridgeClient:
    """
    Legacy bridge client retained for existing imports.

    This class is transitional. It must not be used as the
    final MT4, MT5 and Exness multi-platform architecture.

    The actual bridge URL and API key must come from secure
    server-side configuration, never from customer browser code.
    """

    def __init__(
        self,
        account_id: str,
        bridge_url: str,
        api_key: str,
        timeout: float = 10.0,
    ):
        self.account_id = required_text(account_id, "account_id")
        self.bridge_url = required_text(bridge_url, "bridge_url").rstrip("/")
        self.api_key = required_text(api_key, "api_key")
        self.timeout = finite_number(timeout, "timeout", 0.000001)
        self._closed = False

        raise BrokerPlatformNotImplemented(
            "The legacy Oracle MT5 bridge is disabled in this "
            "architecture. Register a supported MT5 connector instead."
        )

    async def close(self):
        self._closed = True


# ============================================================
# COMPATIBILITY NAMES
# ============================================================

class MetaTraderBrokerAdapter(BrokerConnectorRegistry):
    """
    Compatibility name for older imports.

    New code should use BrokerConnectorRegistry.
    """

    pass


BrokerAdapter = BrokerConnectorRegistry
