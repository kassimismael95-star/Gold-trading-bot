"""
GOLD SCALPER AI
File: trading/broker_adapter.py

Platform-independent broker execution interfaces.

MT4        -> Dedicated MT4 execution connector
MT5        -> Dedicated MT5 execution connector
EXNESS_API -> Dedicated eligible Exness API connector

The central API coordinates accounts, commands and telemetry.
Tick-level strategy execution remains close to the broker.

Safety:
- One connector instance per trading account.
- No cross-account credential sharing.
- No blind retry after an uncertain execution result.
- Reconcile broker orders and positions before retrying.
- Connector implementations must be registered explicitly.
- Connector replacement is isolated from active account operations.
- Closing the registry prevents new registrations and operations.
"""

from __future__ import annotations

import asyncio
import inspect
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
    """Broker authentication failed."""


class BrokerConnectionError(BrokerAdapterError):
    """Broker connector is unavailable."""


class BrokerRequestError(BrokerAdapterError):
    """Broker rejected a request."""


class BrokerResponseError(BrokerRequestError):
    """Broker returned an invalid response."""


class BrokerCommandTimeout(BrokerAdapterError):
    """
    Execution outcome is unknown.

    The caller must reconcile broker state before retrying.
    """

    def __init__(self, message: str, command_id: Optional[str] = None):
        super().__init__(message)
        self.command_id = command_id


class BrokerStateUnavailable(BrokerAdapterError):
    """A trustworthy broker snapshot is unavailable."""


class BrokerPlatformNotImplemented(BrokerAdapterError):
    """No connector implementation is registered for this platform."""


class BrokerAccountConflict(BrokerAdapterError):
    """An account is already registered with another platform."""


# ============================================================
# PLATFORM VALIDATION
# ============================================================

SUPPORTED_PLATFORMS = {
    "MT4",
    "MT5",
    "EXNESS_API",
}


def normalize_platform(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("platform_must_be_string")

    platform = value.strip().upper().replace("-", "_")

    aliases = {
        "EXNESS": "EXNESS_API",
        "EXNESSAPI": "EXNESS_API",
        "METATRADER4": "MT4",
        "METATRADER5": "MT5",
        "MT_4": "MT4",
        "MT_5": "MT5",
    }

    platform = aliases.get(platform, platform)

    if platform not in SUPPORTED_PLATFORMS:
        raise ValueError("unsupported_platform")

    return platform


def finite_number(value: Any, name: str, minimum=None) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{name}_must_be_numeric")

    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{name}_must_be_numeric") from exc

    if not math.isfinite(number):
        raise ValueError(f"{name}_must_be_finite")

    if minimum is not None and number < minimum:
        raise ValueError(f"{name}_below_minimum")

    return number


def required_text(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name}_required")

    return value.strip()


def validate_dictionary(value: Any, name: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{name}_must_be_dictionary")

    return dict(value)


def validate_connector_result(
    result: Any,
    expected_type: type,
    operation: str,
):
    if not isinstance(result, expected_type):
        raise BrokerResponseError(
            f"{operation}_returned_invalid_response"
        )

    return result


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
# COMMON BROKER CONNECTOR INTERFACE
# ============================================================

class BrokerAdapterBase(ABC):
    """
    Common asynchronous interface for broker connectors.

    Every instance belongs to exactly one trading account.

    Implementations must:
    - Use only credentials supplied for their account.
    - Never access another account's credentials.
    - Return broker-confirmed information.
    - Raise BrokerCommandTimeout for uncertain execution outcomes.
    - Avoid blind retries of uncertain trading actions.
    """

    def __init__(self, config: BrokerAccountConfig):
        if not isinstance(config, BrokerAccountConfig):
            raise TypeError("config_must_be_BrokerAccountConfig")

        self.config = config
        self.account_id = config.account_id
        self.platform = config.platform
        self._closed = False

    def _ensure_open(self):
        if self._closed:
            raise BrokerConnectionError("broker_adapter_closed")

    @abstractmethod
    async def health_check(self) -> dict[str, Any]:
        """Return connector and broker connection health."""
        raise NotImplementedError

    @abstractmethod
    async def get_account_information(self) -> dict[str, Any]:
        """Return balance, equity, margin and account information."""
        raise NotImplementedError

    @abstractmethod
    async def get_positions(self) -> list[dict[str, Any]]:
        """Return currently open broker positions."""
        raise NotImplementedError

    @abstractmethod
    async def get_symbol_price(self, symbol: str) -> dict[str, Any]:
        """Return a broker price snapshot for a symbol."""
        raise NotImplementedError

    @abstractmethod
    async def execute_action(
        self,
        action: dict[str, Any],
    ) -> dict[str, Any]:
        """
        Execute one validated broker action.

        Implementations must raise BrokerCommandTimeout when the
        outcome is uncertain. They must not blindly resubmit.
        """
        raise NotImplementedError

    @abstractmethod
    async def close(self):
        """Release connector resources."""
        raise NotImplementedError

    async def get_broker_snapshot(
        self,
        symbol: Optional[str] = None,
    ) -> dict[str, Any]:

        self._ensure_open()

        try:
            account, positions = await asyncio.gather(
                self.get_account_information(),
                self.get_positions(),
            )

            validate_connector_result(
                account,
                dict,
                "get_account_information",
            )

            validate_connector_result(
                positions,
                list,
                "get_positions",
            )

        except BrokerAdapterError:
            raise

        except Exception as exc:
            raise BrokerStateUnavailable(
                "broker_snapshot_unavailable"
            ) from exc

        snapshot = {
            "account_id": self.account_id,
            "platform": self.platform,
            "account": account,
            "positions": positions,
        }

        if symbol is not None:
            symbol = required_text(symbol, "symbol")

            try:
                price = await self.get_symbol_price(symbol)

                validate_connector_result(
                    price,
                    dict,
                    "get_symbol_price",
                )

                snapshot["price"] = price

            except BrokerAdapterError:
                raise

            except Exception as exc:
                raise BrokerStateUnavailable(
                    "broker_price_snapshot_unavailable"
                ) from exc

        return snapshot


# ============================================================
# CONNECTOR REGISTRY
# ============================================================

class BrokerConnectorRegistry:
    """
    Maintains isolated connector instances by trading account.

    Factories are registered by platform.

    A factory may be:
    - A normal function returning a connector.
    - An asynchronous function returning a connector.

    Account operations are serialized independently.

    The registry does not itself implement broker connectivity.
    """

    def __init__(self):
        self._clients: dict[str, BrokerAdapterBase] = {}
        self._platforms: dict[str, str] = {}
        self._factories: dict[str, Any] = {}

        self._lock = asyncio.Lock()
        self._account_locks: dict[str, asyncio.Lock] = {}

        self._closing = False
        self._closed = False

    # --------------------------------------------------------
    # INTERNAL STATE
    # --------------------------------------------------------

    def _get_account_lock(self, account_id: str) -> asyncio.Lock:
        """
        Return the lock dedicated to one account.

        This method contains no await, so lock creation is atomic
        within the registry's event loop.
        """

        lock = self._account_locks.get(account_id)

        if lock is None:
            lock = asyncio.Lock()
            self._account_locks[account_id] = lock

        return lock

    def _ensure_available(self):
        if self._closing or self._closed:
            raise BrokerConnectionError(
                "broker_registry_is_closing"
            )

    # --------------------------------------------------------
    # FACTORY REGISTRATION
    # --------------------------------------------------------

    def register_factory(self, platform: str, factory):
        platform = normalize_platform(platform)

        if not callable(factory):
            raise TypeError("factory_must_be_callable")

        self._ensure_available()

        self._factories[platform] = factory

    def has_factory(self, platform: str) -> bool:
        platform = normalize_platform(platform)
        return platform in self._factories

    def registered_platforms(self) -> list[str]:
        return sorted(self._factories.keys())

    # --------------------------------------------------------
    # ACCOUNT REGISTRATION
    # --------------------------------------------------------

    async def register_account(
        self,
        account_id: str,
        platform: str,
        credentials: dict[str, Any],
        settings: Optional[dict[str, Any]] = None,
    ) -> BrokerAdapterBase:

        account_id = required_text(
            account_id,
            "account_id",
        )

        platform = normalize_platform(platform)

        credentials = validate_dictionary(
            credentials,
            "credentials",
        )

        settings = validate_dictionary(
            settings if settings is not None else {},
            "settings",
        )

        self._ensure_available()

        factory = self._factories.get(platform)

        if factory is None:
            raise BrokerPlatformNotImplemented(
                f"No {platform} connector implementation is registered"
            )

        config = BrokerAccountConfig(
            account_id=account_id,
            platform=platform,
            timeout=settings.get("timeout", 10.0),
        )

        account_lock = self._get_account_lock(account_id)

        async with account_lock:
            self._ensure_available()

            factory = self._factories.get(platform)

            if factory is None:
                raise BrokerPlatformNotImplemented(
                    f"No {platform} connector implementation is registered"
                )

            client = None

            try:
                client = factory(
                    config=config,
                    credentials=dict(credentials),
                    settings=dict(settings),
                )

                if inspect.isawaitable(client):
                    client = await asyncio.wait_for(
                        client,
                        timeout=config.timeout,
                    )

            except asyncio.TimeoutError as exc:
                raise BrokerConnectionError(
                    "connector_initialization_timeout"
                ) from exc

            except BrokerAdapterError:
                raise

            except Exception as exc:
                raise BrokerConnectionError(
                    "connector_initialization_failed"
                ) from exc

            if not isinstance(client, BrokerAdapterBase):
                close_method = getattr(client, "close", None)

                if callable(close_method):
                    try:
                        result = close_method()

                        if inspect.isawaitable(result):
                            await result

                    except Exception:
                        pass

                raise TypeError(
                    "connector_factory_must_return_BrokerAdapterBase"
                )

            if client.account_id != account_id:
                try:
                    await client.close()
                except Exception:
                    pass

                raise BrokerAccountConflict(
                    "connector_account_identity_mismatch"
                )

            if client.platform != platform:
                try:
                    await client.close()
                except Exception:
                    pass

                raise BrokerAccountConflict(
                    "connector_platform_identity_mismatch"
                )

            if client._closed:
                raise BrokerConnectionError(
                    "connector_factory_returned_closed_client"
                )

            # Install the new client atomically.
            async with self._lock:
                self._ensure_available()

                previous = self._clients.get(account_id)

                self._clients[account_id] = client
                self._platforms[account_id] = platform

            # The account lock ensures no registry-managed operation
            # is using the old connector during this replacement.
            if previous is not None and previous is not client:
                try:
                    await previous.close()
                except Exception:
                    # Keep the newly installed connector.
                    pass

            return client

    # --------------------------------------------------------
    # ACCOUNT LOOKUP
    # --------------------------------------------------------

    async def get_account_client(
        self,
        account_id: str,
        platform: Optional[str] = None,
    ) -> BrokerAdapterBase:

        account_id = required_text(
            account_id,
            "account_id",
        )

        self._ensure_available()

        async with self._lock:
            client = self._clients.get(account_id)
            registered_platform = self._platforms.get(account_id)

        if client is None:
            raise BrokerConnectionError(
                "no_connector_registered_for_account"
            )

        if platform is not None:
            expected = normalize_platform(platform)

            if registered_platform != expected:
                raise BrokerRequestError(
                    "account_platform_mismatch"
                )

        client._ensure_open()

        return client

    # Compatibility method used by older application code.
    async def get_client(
        self,
        account_id: str,
        platform: Optional[str] = None,
    ) -> BrokerAdapterBase:

        return await self.get_account_client(
            account_id,
            platform,
        )

    # --------------------------------------------------------
    # ACCOUNT REMOVAL
    # --------------------------------------------------------

    async def remove_account(self, account_id: str):
        account_id = required_text(
            account_id,
            "account_id",
        )

        account_lock = self._get_account_lock(account_id)

        async with account_lock:
            async with self._lock:
                client = self._clients.pop(account_id, None)
                self._platforms.pop(account_id, None)

            if client is not None:
                try:
                    await client.close()
                except Exception as exc:
                    raise BrokerConnectionError(
                        "account_connector_close_failed"
                    ) from exc

    # --------------------------------------------------------
    # SERIALIZED ACCOUNT OPERATIONS
    # --------------------------------------------------------

    async def _run_account_operation(
        self,
        account_id: str,
        method_name: str,
        *args,
    ):

        account_id = required_text(
            account_id,
            "account_id",
        )

        self._ensure_available()

        account_lock = self._get_account_lock(account_id)

        async with account_lock:
            self._ensure_available()

            client = await self.get_account_client(account_id)

            method = getattr(client, method_name, None)

            if method is None or not callable(method):
                raise BrokerRequestError(
                    "broker_operation_not_supported"
                )

            try:
                result = await asyncio.wait_for(
                    method(*args),
                    timeout=client.config.timeout,
                )

            except asyncio.TimeoutError as exc:
                if method_name == "execute_action":
                    command_id = None

                    if args and isinstance(args[0], dict):
                        command_id = args[0].get("command_id")

                    raise BrokerCommandTimeout(
                        "broker_execution_outcome_unknown",
                        command_id=command_id,
                    ) from exc

                raise BrokerConnectionError(
                    f"{method_name}_timeout"
                ) from exc

            except BrokerAdapterError:
                raise

            except Exception as exc:
                if method_name == "execute_action":
                    # An unexpected connector failure during an
                    # execution action may have an uncertain outcome.
                    raise BrokerCommandTimeout(
                        "broker_execution_outcome_unknown"
                    ) from exc

                raise BrokerConnectionError(
                    f"{method_name}_failed"
                ) from exc

            return result

    # --------------------------------------------------------
    # PUBLIC BROKER OPERATIONS
    # --------------------------------------------------------

    async def health_check(self, account_id: str):
        result = await self._run_account_operation(
            account_id,
            "health_check",
        )

        return validate_connector_result(
            result,
            dict,
            "health_check",
        )

    async def get_positions(self, account_id: str):
        result = await self._run_account_operation(
            account_id,
            "get_positions",
        )

        return validate_connector_result(
            result,
            list,
            "get_positions",
        )

    async def get_account_information(self, account_id: str):
        result = await self._run_account_operation(
            account_id,
            "get_account_information",
        )

        return validate_connector_result(
            result,
            dict,
            "get_account_information",
        )

    async def get_symbol_price(
        self,
        account_id: str,
        symbol: str,
    ):

        symbol = required_text(symbol, "symbol")

        result = await self._run_account_operation(
            account_id,
            "get_symbol_price",
            symbol,
        )

        return validate_connector_result(
            result,
            dict,
            "get_symbol_price",
        )

    async def get_broker_snapshot(
        self,
        account_id: str,
        symbol: Optional[str] = None,
    ):

        if symbol is not None:
            symbol = required_text(symbol, "symbol")

        result = await self._run_account_operation(
            account_id,
            "get_broker_snapshot",
            symbol,
        )

        return validate_connector_result(
            result,
            dict,
            "get_broker_snapshot",
        )

    async def execute_action(
        self,
        account_id: str,
        action: dict[str, Any],
    ):

        action = validate_dictionary(
            action,
            "action",
        )

        # Do not retry here. The connector must report the result.
        # An uncertain result must be reconciled against broker state.
        result = await self._run_account_operation(
            account_id,
            "execute_action",
            action,
        )

        return validate_connector_result(
            result,
            dict,
            "execute_action",
        )

    # --------------------------------------------------------
    # REGISTRY SHUTDOWN
    # --------------------------------------------------------

    async def close(self):
        if self._closed:
            return

        if self._closing:
            return

        self._closing = True

        account_ids = list(self._clients.keys())
        failures = []

        for account_id in account_ids:
            account_lock = self._get_account_lock(account_id)

            async with account_lock:
                async with self._lock:
                    client = self._clients.pop(account_id, None)
                    self._platforms.pop(account_id, None)

                if client is None:
                    continue

                try:
                    await client.close()
                except Exception as exc:
                    failures.append(exc)

        self._closed = True

        if failures:
            raise BrokerConnectionError(
                f"{len(failures)} connector(s) failed to close"
            )


# ============================================================
# LEGACY MT5 BRIDGE COMPATIBILITY
# ============================================================

class MT5BridgeClient:
    """
    Retired legacy bridge compatibility class.

    This class deliberately refuses to create a connection.

    Register an actual MT5 BrokerAdapterBase implementation
    through BrokerConnectorRegistry instead.

    This class does not execute trades or communicate with
    the MT5 bridge server.
    """

    def __init__(
        self,
        account_id: str,
        bridge_url: str,
        api_key: str,
        timeout: float = 10.0,
    ):

        required_text(account_id, "account_id")
        required_text(bridge_url, "bridge_url")
        required_text(api_key, "api_key")

        finite_number(
            timeout,
            "timeout",
            minimum=0.000001,
        )

        raise BrokerPlatformNotImplemented(
            "Legacy MT5 bridge is retired. "
            "Register a dedicated MT5 connector instead."
        )

    async def close(self):
        return None


# ============================================================
# BACKWARD-COMPATIBILITY NAMES
# ============================================================

class MetaTraderBrokerAdapter(BrokerConnectorRegistry):
    """Compatibility name for older application imports."""
    pass


BrokerAdapter = BrokerConnectorRegistry
