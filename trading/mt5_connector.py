"""
GOLD SCALPER AI
File: trading/mt5_connector.py

MT5 ACCOUNT CONNECTION LIFECYCLE MANAGER

Responsibilities:
- Register isolated MT5 account connections.
- Verify broker account information.
- Track connection health.
- Support controlled reconnection.
- Safely remove account connections.
- Clean up connectors during shutdown.

The actual MT5 adapter must be registered with
BrokerConnectorRegistry separately.

Supports DEMO and LIVE account connections.
No DEMO-only restriction.
No Oracle bridge.
No MetaApi.
No trading strategy.

IMPORTANT:
This module manages adapter lifecycle only. It does not launch
MT5 terminals, log in to broker servers independently, or
execute trading orders.
"""

from __future__ import annotations

import asyncio
import copy
import logging
import time

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional

from trading.broker_adapter import (
    BrokerConnectorRegistry,
    BrokerAdapterBase,
    BrokerAdapterError,
    BrokerConnectionError,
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

    credentials: dict[str, Any] = field(
        default_factory=dict,
        repr=False,
    )

    settings: dict[str, Any] = field(
        default_factory=dict,
        repr=False,
    )

    symbol: str = "XAUUSD"

    state: ConnectionState = ConnectionState.DISCONNECTED

    connected_at: Optional[float] = None
    last_successful_check: Optional[float] = None
    last_error: Optional[str] = None

    reconnect_attempts: int = 0

    broker_login: Optional[str] = None
    broker_server: Optional[str] = None

    _client: Optional[BrokerAdapterBase] = field(
        default=None,
        repr=False,
    )

    _lock: asyncio.Lock = field(
        default_factory=asyncio.Lock,
        repr=False,
    )

    _removed: bool = field(
        default=False,
        repr=False,
    )

    def public_status(self) -> dict[str, Any]:
        """
        Return account status without exposing credentials,
        passwords, connector objects, or private settings.
        """

        return {
            "account_id": self.account_id,
            "platform": "MT5",
            "symbol": self.symbol,
            "state": self.state.value,
            "connected": (
                self.state == ConnectionState.CONNECTED
                and self._client is not None
                and not self._removed
            ),
            "connected_at": self.connected_at,
            "last_successful_check": (
                self.last_successful_check
            ),
            "last_error": self.last_error,
            "reconnect_attempts": self.reconnect_attempts,
            "broker_login": self.broker_login,
            "broker_server": self.broker_server,
        }


class MT5Connector:
    """
    Manages independently registered MT5 account connections.

    Required adapter registration:

        registry.register_factory("MT5", mt5_factory)

    The factory must return a BrokerAdapterBase implementation.

    Account registration does not automatically establish
    a broker connection. Call connect_account() separately.
    """

    def __init__(
        self,
        broker_adapter: Optional[BrokerConnectorRegistry] = None,
    ):
        self.broker_adapter = (
            broker_adapter
            if broker_adapter is not None
            else BrokerConnectorRegistry()
        )

        self._accounts: dict[str, MT5AccountConnection] = {}

        self._registry_lock = asyncio.Lock()
        self._shutdown_lock = asyncio.Lock()

        self._shutdown = False

    # ========================================================
    # VALIDATION
    # ========================================================

    @staticmethod
    def _validate_text(
        value: Any,
        name: str,
    ) -> str:

        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{name} is required")

        return value.strip()

    @staticmethod
    def _validate_account_information(
        account_info: Any,
    ) -> tuple[str, str]:

        if not isinstance(account_info, dict):
            raise BrokerAdapterError(
                "Invalid MT5 account information"
            )

        login = account_info.get("login")
        server = account_info.get("server")

        if login is None or not str(login).strip():
            raise BrokerAdapterError(
                "MT5 account information has no login"
            )

        if server is None or not str(server).strip():
            raise BrokerAdapterError(
                "MT5 account information has no server"
            )

        return (
            str(login).strip(),
            str(server).strip(),
        )

    @staticmethod
    def _validate_credentials(
        credentials: Any,
    ) -> dict[str, Any]:

        if not isinstance(credentials, dict) or not credentials:
            raise ValueError(
                "MT5 credentials are required"
            )

        try:
            result = copy.deepcopy(credentials)
        except Exception as exc:
            raise ValueError(
                "MT5 credentials could not be copied"
            ) from exc

        if not all(
            isinstance(key, str)
            for key in result
        ):
            raise ValueError(
                "Credential field names must be strings"
            )

        if not result.get("login"):
            raise ValueError("MT5 login is required")

        if not result.get("server"):
            raise ValueError("MT5 server is required")

        if not result.get("password"):
            raise ValueError("MT5 password is required")

        return result

    @staticmethod
    def _validate_settings(
        settings: Any,
    ) -> dict[str, Any]:

        if settings is None:
            return {}

        if not isinstance(settings, dict):
            raise ValueError(
                "settings must be a dictionary"
            )

        try:
            return copy.deepcopy(settings)
        except Exception as exc:
            raise ValueError(
                "Account settings could not be copied"
            ) from exc

    @staticmethod
    def _validate_account_mode(
        settings: dict[str, Any],
    ) -> None:
        """
        Both DEMO and LIVE are supported.

        Missing mode remains permitted for compatibility
        with existing callers.
        """

        mode = settings.get("mode")

        if mode is None:
            return

        if str(mode).strip().lower() not in {
            "demo",
            "live",
        }:
            raise ValueError(
                "Account mode must be demo or live"
            )

    @staticmethod
    def _expected_identity(
        record: MT5AccountConnection,
    ) -> tuple[str, str]:

        return (
            str(record.credentials.get("login", "")).strip(),
            str(record.credentials.get("server", "")).strip(),
        )

    # ========================================================
    # INTERNAL STATE HELPERS
    # ========================================================

    @staticmethod
    def _clear_connection_details(
        record: MT5AccountConnection,
    ) -> None:

        record._client = None
        record.connected_at = None
        record.broker_login = None
        record.broker_server = None

    async def _get_record(
        self,
        account_id: str,
    ) -> MT5AccountConnection:

        account_id = self._validate_text(
            account_id,
            "account_id",
        )

        async with self._registry_lock:
            record = self._accounts.get(account_id)

        if record is None:
            raise KeyError(
                f"Account {account_id} is not registered"
            )

        return record

    def _ensure_record_active(
        self,
        record: MT5AccountConnection,
    ) -> None:

        if record._removed:
            raise BrokerConnectionError(
                "MT5 account registration has been removed"
            )

        if self._shutdown:
            raise BrokerConnectionError(
                "MT5 connector is shutting down"
            )

    # ========================================================
    # CONNECTOR CLEANUP
    # ========================================================

    async def _disconnect_record(
        self,
        record: MT5AccountConnection,
    ) -> None:
        """
        Remove the adapter registration before clearing the
        local client reference.

        If removal fails, retain the reference so the caller
        does not lose track of a potentially active connector.
        """

        if record._client is not None:
            await self.broker_adapter.remove_account(
                record.account_id
            )

        self._clear_connection_details(record)

    async def _cleanup_failed_connection(
        self,
        record: MT5AccountConnection,
    ) -> None:
        """
        Attempt cleanup even when registration or health checks
        fail partway through connection establishment.
        """

        try:
            await self.broker_adapter.remove_account(
                record.account_id
            )

        except Exception:
            logger.exception(
                "Failed to clean up connector for account %s",
                record.account_id,
            )

        finally:
            self._clear_connection_details(record)

    # ========================================================
    # INTERNAL CONNECTION OPERATION
    # ========================================================

    async def _establish_connection(
        self,
        record: MT5AccountConnection,
        *,
        reconnecting: bool = False,
    ) -> dict[str, Any]:

        self._ensure_record_active(record)

        record.state = (
            ConnectionState.RECONNECTING
            if reconnecting
            else ConnectionState.CONNECTING
        )

        record.last_error = None

        try:
            client = await self.broker_adapter.register_account(
                account_id=record.account_id,
                platform="MT5",
                credentials=record.credentials,
                settings=record.settings,
            )

            if client is None:
                raise BrokerConnectionError(
                    "MT5 adapter returned no client"
                )

            record._client = client

            await client.health_check()

            account_info = (
                await client.get_account_information()
            )

            login, server = (
                self._validate_account_information(
                    account_info
                )
            )

            expected_login, expected_server = (
                self._expected_identity(record)
            )

            if login != expected_login:
                raise BrokerAdapterError(
                    "Connected MT5 login does not match "
                    "the assigned account"
                )

            if server != expected_server:
                raise BrokerAdapterError(
                    "Connected MT5 server does not match "
                    "the assigned account"
                )

            self._ensure_record_active(record)

            now = time.time()

            record.broker_login = login
            record.broker_server = server

            record.state = ConnectionState.CONNECTED
            record.connected_at = now
            record.last_successful_check = now
            record.last_error = None

            if not reconnecting:
                record.reconnect_attempts = 0

            logger.info(
                "MT5 connection established for account %s",
                record.account_id,
            )

            return record.public_status()

        except BaseException as exc:
            record.state = ConnectionState.ERROR
            record.last_error = type(exc).__name__

            try:
                await asyncio.shield(
                    self._cleanup_failed_connection(record)
                )
            except BaseException:
                logger.exception(
                    "Emergency connector cleanup failed for %s",
                    record.account_id,
                )

            record.state = ConnectionState.ERROR
            record.last_error = type(exc).__name__

            logger.warning(
                "MT5 connection failed for account %s: %s",
                record.account_id,
                type(exc).__name__,
            )

            raise

    # ========================================================
    # REGISTER ACCOUNT
    # ========================================================

    async def register_account(
        self,
        account_id: str,
        credentials: dict[str, Any],
        symbol: str = "XAUUSD",
        settings: Optional[dict[str, Any]] = None,
    ) -> MT5AccountConnection:

        account_id = self._validate_text(
            account_id,
            "account_id",
        )

        symbol = self._validate_text(
            symbol,
            "symbol",
        )

        private_credentials = (
            self._validate_credentials(credentials)
        )

        private_settings = (
            self._validate_settings(settings)
        )

        self._validate_account_mode(private_settings)

        new_record = MT5AccountConnection(
            account_id=account_id,
            credentials=private_credentials,
            settings=private_settings,
            symbol=symbol,
        )

        while True:
            async with self._registry_lock:
                if self._shutdown:
                    raise RuntimeError(
                        "MT5 connector has been shut down"
                    )

                existing = self._accounts.get(account_id)

                if existing is None:
                    self._accounts[account_id] = new_record
                    return new_record

            # Never hold the global registry lock while waiting
            # for an account-specific operation.
            async with existing._lock:

                async with self._registry_lock:
                    current = self._accounts.get(account_id)

                    if current is not existing:
                        continue

                    if self._shutdown:
                        raise RuntimeError(
                            "MT5 connector has been shut down"
                        )

                if existing._removed:
                    continue

                # Disconnect must succeed before replacement.
                await self._disconnect_record(existing)

                existing.credentials.clear()
                existing.settings.clear()
                existing.state = ConnectionState.STOPPED
                existing._removed = True

                async with self._registry_lock:
                    if self._shutdown:
                        raise RuntimeError(
                            "MT5 connector has been shut down"
                        )

                    if self._accounts.get(account_id) is existing:
                        self._accounts[account_id] = new_record
                        return new_record

                # Another operation changed the registration.
                # Retry against the current registry state.

    # ========================================================
    # CONNECT ACCOUNT
    # ========================================================

    async def connect_account(
        self,
        account_id: str,
    ) -> dict[str, Any]:

        record = await self._get_record(account_id)

        async with record._lock:

            self._ensure_record_active(record)

            if record.state == ConnectionState.CONNECTED:
                if record._client is not None:
                    return record.public_status()

                record.state = ConnectionState.ERROR

            if record.state == ConnectionState.STOPPED:
                raise BrokerAdapterError(
                    "Account connection has been stopped"
                )

            return await self._establish_connection(
                record,
                reconnecting=False,
            )

    # ========================================================
    # DISCONNECT ACCOUNT
    # ========================================================

    async def disconnect_account(
        self,
        account_id: str,
    ) -> dict[str, Any]:

        record = await self._get_record(account_id)

        async with record._lock:

            self._ensure_record_active(record)

            try:
                await self._disconnect_record(record)

                record.state = ConnectionState.DISCONNECTED
                record.last_error = None

            except Exception as exc:
                record.state = ConnectionState.ERROR
                record.last_error = type(exc).__name__

                logger.exception(
                    "MT5 disconnect failed for account %s",
                    record.account_id,
                )

                raise

            return record.public_status()

    # ========================================================
    # CONNECTION HEALTH CHECK
    # ========================================================

    async def check_connection(
        self,
        account_id: str,
    ) -> dict[str, Any]:

        record = await self._get_record(account_id)

        async with record._lock:

            self._ensure_record_active(record)

            if record._client is None:

                if record.state != ConnectionState.STOPPED:
                    record.state = ConnectionState.DISCONNECTED

                return record.public_status()

            try:
                await record._client.health_check()

                account_info = (
                    await record._client.get_account_information()
                )

                login, server = (
                    self._validate_account_information(
                        account_info
                    )
                )

                expected_login, expected_server = (
                    self._expected_identity(record)
                )

                if (
                    login != expected_login
                    or server != expected_server
                ):
                    raise BrokerAdapterError(
                        "Connected broker account identity changed"
                    )

                record.broker_login = login
                record.broker_server = server

                record.state = ConnectionState.CONNECTED
                record.last_successful_check = time.time()
                record.last_error = None

            except Exception as exc:
                record.state = ConnectionState.ERROR
                record.last_error = type(exc).__name__

                logger.warning(
                    "MT5 health check failed for account %s: %s",
                    record.account_id,
                    type(exc).__name__,
                )

            return record.public_status()

    # ========================================================
    # RECONNECT ACCOUNT
    # ========================================================

    async def reconnect_account(
        self,
        account_id: str,
    ) -> dict[str, Any]:

        record = await self._get_record(account_id)

        async with record._lock:

            self._ensure_record_active(record)

            if record.state == ConnectionState.STOPPED:
                raise BrokerAdapterError(
                    "Cannot reconnect a stopped account"
                )

            record.reconnect_attempts += 1

            try:
                await self._disconnect_record(record)

            except Exception as exc:
                record.state = ConnectionState.ERROR
                record.last_error = type(exc).__name__

                raise BrokerConnectionError(
                    "Existing MT5 connection could not be "
                    "safely disconnected; reconnect aborted"
                ) from exc

            return await self._establish_connection(
                record,
                reconnecting=True,
            )

    # ========================================================
    # GET CONNECTED CLIENT
    # ========================================================

    async def get_client(
        self,
        account_id: str,
    ) -> BrokerAdapterBase:

        record = await self._get_record(account_id)

        async with record._lock:

            self._ensure_record_active(record)

            if record.state != ConnectionState.CONNECTED:
                raise BrokerConnectionError(
                    "MT5 account is not connected"
                )

            if record._client is None:
                raise BrokerConnectionError(
                    "MT5 account has no active connector"
                )

            # This returns a borrowed connector reference.
            # Callers must not retain it across disconnect,
            # removal, reconnection, or shutdown operations.
            return record._client

    # ========================================================
    # ACCOUNT STATUS
    # ========================================================

    async def get_connection_status(
        self,
        account_id: str,
    ) -> dict[str, Any]:

        record = await self._get_record(account_id)

        async with record._lock:
            return record.public_status()

    async def get_all_connection_statuses(
        self,
    ) -> list[dict[str, Any]]:

        async with self._registry_lock:
            records = list(self._accounts.values())

        statuses = []

        for record in records:
            async with record._lock:
                if not record._removed:
                    statuses.append(
                        record.public_status()
                    )

        return statuses

    # ========================================================
    # REMOVE ACCOUNT
    # ========================================================

    async def remove_account(
        self,
        account_id: str,
    ) -> dict[str, Any]:

        account_id = self._validate_text(
            account_id,
            "account_id",
        )

        async with self._registry_lock:
            record = self._accounts.get(account_id)

        if record is None:
            return {
                "success": True,
                "account_id": account_id,
                "removed": False,
            }

        async with record._lock:

            async with self._registry_lock:
                current = self._accounts.get(account_id)

                if current is not record:
                    return {
                        "success": True,
                        "account_id": account_id,
                        "removed": False,
                    }

            if record._removed:
                return {
                    "success": True,
                    "account_id": account_id,
                    "removed": False,
                }

            # If disconnect fails, keep the record registered.
            # This avoids losing track of a possibly active
            # broker connector.
            await self._disconnect_record(record)

            record.state = ConnectionState.STOPPED
            record._removed = True

            record.credentials.clear()
            record.settings.clear()

            async with self._registry_lock:
                if self._accounts.get(account_id) is record:
                    del self._accounts[account_id]

        return {
            "success": True,
            "account_id": account_id,
            "removed": True,
        }

    # ========================================================
    # SHUTDOWN
    # ========================================================

    async def shutdown(self) -> None:
        """
        Stop accepting new account registrations and remove
        existing account connectors.

        Failed removals are reported rather than silently
        discarding their account records.
        """

        async with self._shutdown_lock:

            async with self._registry_lock:
                if self._shutdown:
                    return

                self._shutdown = True
                account_ids = list(self._accounts.keys())

            errors: list[str] = []

            for account_id in account_ids:
                try:
                    await self.remove_account(account_id)

                except Exception:
                    errors.append(account_id)

                    logger.exception(
                        "MT5 account shutdown failed for %s",
                        account_id,
                    )

            try:
                await self.broker_adapter.close()

            except Exception:
                errors.append("broker_adapter")

                logger.exception(
                    "MT5 broker registry shutdown failed"
                )

            if errors:
                raise RuntimeError(
                    "MT5 shutdown had "
                    f"{len(errors)} error(s): "
                    + ", ".join(errors)
                )


# Backward-compatible class name.
MT5ConnectionManager = MT5Connector
