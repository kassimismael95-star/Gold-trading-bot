
"""
GOLD SCALPER AI
File: trading/mt5_connector.py

MT5 account connection and lifecycle manager.

Responsibilities:
    - Register account-specific Oracle bridge connections.
    - Check bridge health.
    - Verify MT5 account information.
    - Maintain isolated connection status.
    - Support reconnecting after temporary failures.
    - Safely remove account connections.

No MetaApi.
No trading strategy.
No order execution rules.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import math
import time

from dataclasses import dataclass, field
from enum import Enum
from typing import Optional

from trading.broker_adapter import (
    MetaTraderBrokerAdapter,
    MT5BridgeClient,
    BrokerAdapterError,
)


logger = logging.getLogger("gold_scalper.mt5_connector")


class ConnectionState(str, Enum):
    DISCONNECTED = "disconnected"
    CONNECTING = "connecting"
    CONNECTED = "connected"
    RECONNECTING = "reconnecting"
    ERROR = "error"
    STOPPED = "stopped"


@dataclass
class MT5AccountConnection:
    account_id: str
    bridge_url: str
    api_key: str = field(repr=False)
    timeout: float = 10.0
    symbol: str = "XAUUSD"

    state: ConnectionState = ConnectionState.DISCONNECTED
    connected_at: Optional[float] = None
    last_successful_check: Optional[float] = None
    last_error: Optional[str] = None
    reconnect_attempts: int = 0

    broker_login: Optional[str] = None
    broker_server: Optional[str] = None

    _client: Optional[MT5BridgeClient] = field(
        default=None,
        repr=False,
    )

    _lock: asyncio.Lock = field(
        default_factory=asyncio.Lock,
        repr=False,
    )

    def public_status(self) -> dict:
        return {
            "account_id": self.account_id,
            "symbol": self.symbol,
            "state": self.state.value,
            "connected": self.state == ConnectionState.CONNECTED,
            "connected_at": self.connected_at,
            "last_successful_check": self.last_successful_check,
            "last_error": self.last_error,
            "reconnect_attempts": self.reconnect_attempts,
            "broker_login": self.broker_login,
            "broker_server": self.broker_server,
        }


class MT5Connector:

    def __init__(
        self,
        broker_adapter: Optional[MetaTraderBrokerAdapter] = None,
    ):
        self.broker_adapter = (
            broker_adapter or MetaTraderBrokerAdapter()
        )

        self._accounts: dict[str, MT5AccountConnection] = {}
        self._registry_lock = asyncio.Lock()
        self._shutdown = False

    # --------------------------------------------------------
    # VALIDATION
    # --------------------------------------------------------

    @staticmethod
    def _validate_text(value, name):
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{name} is required")
        return value.strip()

    @staticmethod
    def _validate_timeout(timeout):
        try:
            timeout = float(timeout)
        except (TypeError, ValueError, OverflowError):
            raise ValueError("timeout must be numeric")

        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be finite and positive")

        return timeout

    @staticmethod
    def _validate_account_information(account_info):
        if not isinstance(account_info, dict):
            raise BrokerAdapterError(
                "Invalid MT5 account information"
            )

        login = account_info.get("login")
        server = account_info.get("server")

        if login is None or str(login).strip() == "":
            raise BrokerAdapterError(
                "MT5 account information has no login"
            )

        if server is None or str(server).strip() == "":
            raise BrokerAdapterError(
                "MT5 account information has no server"
            )

        return str(login).strip(), str(server).strip()

    async def _adapter_call(self, method_name, *args, **kwargs):
        method = getattr(self.broker_adapter, method_name, None)

        if not callable(method):
            raise BrokerAdapterError(
                f"Broker adapter does not implement {method_name}"
            )

        result = method(*args, **kwargs)

        if inspect.isawaitable(result):
            result = await result

        return result

    async def _verify_client(self, client):
        if client is None:
            raise BrokerAdapterError(
                "Broker adapter returned no bridge client"
            )

        await client.health_check()

        account_info = await client.get_account_information()

        return self._validate_account_information(account_info)

    # --------------------------------------------------------
    # REGISTER ACCOUNT
    # --------------------------------------------------------

    async def register_account(
        self,
        account_id: str,
        bridge_url: str,
        api_key: str,
        symbol: str = "XAUUSD",
        timeout: float = 10.0,
    ) -> MT5AccountConnection:

        if self._shutdown:
            raise RuntimeError("Connector has been shut down")

        account_id = self._validate_text(account_id, "account_id")
        bridge_url = self._validate_text(bridge_url, "bridge_url")
        api_key = self._validate_text(api_key, "api_key")
        symbol = self._validate_text(symbol, "symbol")
        timeout = self._validate_timeout(timeout)

        if not bridge_url.startswith(("http://", "https://")):
            raise ValueError("bridge_url must use HTTP or HTTPS")

        async with self._registry_lock:
            if self._shutdown:
                raise RuntimeError("Connector has been shut down")

            existing = self._accounts.get(account_id)

            if existing is not None:
                async with existing._lock:
                    await self._disconnect_record(existing)

                    existing.state = ConnectionState.STOPPED
                    existing.api_key = ""

            record = MT5AccountConnection(
                account_id=account_id,
                bridge_url=bridge_url.rstrip("/"),
                api_key=api_key,
                symbol=symbol,
                timeout=timeout,
            )

            self._accounts[account_id] = record

        return record

    # --------------------------------------------------------
    # CONNECT ACCOUNT
    # --------------------------------------------------------

    async def connect_account(self, account_id: str) -> dict:
        record = self._get_record(account_id)

        async with record._lock:
            if record.state == ConnectionState.CONNECTED:
                return record.public_status()

            if record.state == ConnectionState.STOPPED:
                raise BrokerAdapterError(
                    "Account connection has been stopped"
                )

            record.state = ConnectionState.CONNECTING
            record.last_error = None

            client = None

            try:
                client = await self._adapter_call(
                    "register_account",
                    account_id=record.account_id,
                    bridge_url=record.bridge_url,
                    api_key=record.api_key,
                    timeout=record.timeout,
                )

                record._client = client

                login, server = await self._verify_client(client)

                record.broker_login = login
                record.broker_server = server
                record.state = ConnectionState.CONNECTED
                record.connected_at = time.time()
                record.last_successful_check = record.connected_at
                record.last_error = None
                record.reconnect_attempts = 0

                logger.info(
                    "MT5 bridge connected for account %s",
                    record.account_id,
                )

                return record.public_status()

            except Exception as exc:
                record.state = ConnectionState.ERROR
                record.last_error = str(exc)

                # Clean up a partially registered client.
                if client is not None:
                    try:
                        await self._adapter_call(
                            "remove_account",
                            record.account_id,
                        )
                    except Exception:
                        logger.exception(
                            "Failed to clean up partial connection for %s",
                            record.account_id,
                        )

                record._client = None
                record.connected_at = None

                logger.warning(
                    "MT5 connection failed for account %s: %s",
                    record.account_id,
                    exc,
                )
                raise

    # --------------------------------------------------------
    # DISCONNECT ACCOUNT
    # --------------------------------------------------------

    async def _disconnect_record(
        self,
        record: MT5AccountConnection,
    ):
        if record._client is not None:
            await self._adapter_call(
                "remove_account",
                record.account_id,
            )

        record._client = None
        record.connected_at = None
        record.broker_login = None
        record.broker_server = None

    async def disconnect_account(self, account_id: str) -> dict:
        record = self._get_record(account_id)

        async with record._lock:
            try:
                await self._disconnect_record(record)
                record.state = ConnectionState.DISCONNECTED
                record.last_error = None

            except Exception as exc:
                record.state = ConnectionState.ERROR
                record.last_error = str(exc)
                raise

            return record.public_status()

    # --------------------------------------------------------
    # CONNECTION CHECK
    # --------------------------------------------------------

    async def check_connection(self, account_id: str) -> dict:
        record = self._get_record(account_id)

        async with record._lock:
            if record._client is None:
                if record.state != ConnectionState.STOPPED:
                    record.state = ConnectionState.DISCONNECTED

                return record.public_status()

            try:
                login, server = await self._verify_client(
                    record._client
                )

                record.broker_login = login
                record.broker_server = server
                record.state = ConnectionState.CONNECTED
                record.last_successful_check = time.time()
                record.last_error = None

            except Exception as exc:
                record.state = ConnectionState.ERROR
                record.last_error = str(exc)

                logger.warning(
                    "Connection check failed for account %s: %s",
                    record.account_id,
                    exc,
                )

            return record.public_status()

    # --------------------------------------------------------
    # RECONNECT ACCOUNT
    # --------------------------------------------------------

    async def reconnect_account(self, account_id: str) -> dict:
        record = self._get_record(account_id)

        async with record._lock:
            if record.state == ConnectionState.STOPPED:
                raise BrokerAdapterError(
                    "Cannot reconnect a stopped account"
                )

            record.state = ConnectionState.RECONNECTING
            record.reconnect_attempts += 1

            try:
                await self._disconnect_record(record)

                client = await self._adapter_call(
                    "register_account",
                    account_id=record.account_id,
                    bridge_url=record.bridge_url,
                    api_key=record.api_key,
                    timeout=record.timeout,
                )

                record._client = client

                login, server = await self._verify_client(client)

                record.broker_login = login
                record.broker_server = server
                record.state = ConnectionState.CONNECTED
                record.connected_at = time.time()
                record.last_successful_check = record.connected_at
                record.last_error = None

                logger.info(
                    "MT5 bridge reconnected for account %s",
                    record.account_id,
                )

                return record.public_status()

            except Exception as exc:
                record.state = ConnectionState.ERROR
                record.last_error = str(exc)

                # Do not silently retain a partially connected client.
                try:
                    await self._disconnect_record(record)
                except Exception:
                    logger.exception(
                        "Reconnect cleanup failed for account %s",
                        record.account_id,
                    )

                logger.warning(
                    "Reconnect failed for account %s: %s",
                    record.account_id,
                    exc,
                )
                raise

    # --------------------------------------------------------
    # GET ACCOUNT CLIENT
    # --------------------------------------------------------

    async def get_client(self, account_id: str) -> MT5BridgeClient:
        record = self._get_record(account_id)

        async with record._lock:
            if record.state != ConnectionState.CONNECTED:
                raise BrokerAdapterError(
                    f"Account {account_id} is not connected"
                )

            if record._client is None:
                raise BrokerAdapterError(
                    f"No bridge client exists for account {account_id}"
                )

            return record._client

    # --------------------------------------------------------
    # ACCOUNT STATUS
    # --------------------------------------------------------

    def get_connection_status(self, account_id: str) -> dict:
        return self._get_record(account_id).public_status()

    def get_all_connection_statuses(self) -> list[dict]:
        return [
            record.public_status()
            for record in list(self._accounts.values())
        ]

    # --------------------------------------------------------
    # REMOVE ACCOUNT
    # --------------------------------------------------------

    async def remove_account(self, account_id: str) -> dict:
        account_id = self._validate_text(account_id, "account_id")

        async with self._registry_lock:
            record = self._accounts.get(account_id)

            if record is None:
                return {
                    "success": True,
                    "account_id": account_id,
                    "removed": False,
                }

            async with record._lock:
                # Only remove the record after adapter cleanup succeeds.
                await self._disconnect_record(record)

                record.state = ConnectionState.STOPPED
                record.api_key = ""

                if self._accounts.get(account_id) is record:
                    del self._accounts[account_id]

        return {
            "success": True,
            "account_id": account_id,
            "removed": True,
        }

    # --------------------------------------------------------
    # INTERNAL
    # --------------------------------------------------------

    def _get_record(self, account_id: str) -> MT5AccountConnection:
        account_id = self._validate_text(
            account_id,
            "account_id",
        )

        record = self._accounts.get(account_id)

        if record is None:
            raise KeyError(
                f"Account {account_id} is not registered"
            )

        return record

    # --------------------------------------------------------
    # SHUTDOWN
    # --------------------------------------------------------

    async def shutdown(self):
        if self._shutdown:
            return

        self._shutdown = True

        account_ids = list(self._accounts.keys())
        errors = []

        for account_id in account_ids:
            try:
                await self.remove_account(account_id)
            except Exception as exc:
                errors.append((account_id, str(exc)))

                logger.exception(
                    "Error shutting down account %s",
                    account_id,
                )

        try:
            await self._adapter_call("close")
        except Exception as exc:
            errors.append(("broker_adapter", str(exc)))
            logger.exception("Broker adapter shutdown failed")

        if errors:
            raise RuntimeError(
                f"Connector shutdown had {len(errors)} error(s)"
            )


# Compatibility alias
MT5ConnectionManager = MT5Connector
