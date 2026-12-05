
"""
GOLD SCALPER AI
File: trading/account_manager.py

Multi-account orchestration layer.

Coordinates isolated MT5 account connections and injected trading engines.

Does not implement:
- Entry strategy.
- Signal calculations.
- Lot sizing.
- Trading rules.
- Independent risk or spread filters.

Existing broker positions must be reconciled before engine startup.
Ordinary Stop must not close existing broker positions.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import math
import time

from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from trading.mt5_connector import MT5Connector


logger = logging.getLogger(__name__)

Callback = Callable[..., Any]


@dataclass
class AccountRuntime:
    account_id: str
    symbol: str
    timeout: float = 10.0

    registered: bool = False
    connected: bool = False
    readiness_verified: bool = False
    trading_enabled: bool = False

    last_check_time: Optional[float] = None
    last_error: Optional[str] = None
    runtime_started_at: Optional[float] = None

    account_snapshot: Optional[dict[str, Any]] = None
    positions_snapshot: list[dict[str, Any]] = field(
        default_factory=list
    )
    price_snapshot: Optional[dict[str, Any]] = None

    lock: asyncio.Lock = field(
        default_factory=asyncio.Lock,
        repr=False,
    )


class AccountManager:
    """
    Coordinates MT5 account connections and engine lifecycle.

    Callback signatures:

        reconcile_callback(account_id, snapshot)
        start_callback(account_id, snapshot)
        stop_callback(account_id)

    Callbacks may be synchronous or asynchronous.

    Broker credentials are passed only to MT5Connector.
    They are not stored in AccountRuntime or exposed in status.

    Reconciliation is mandatory before engine startup.
    """

    def __init__(
        self,
        connector: Optional[MT5Connector] = None,
        *,
        reconcile_callback: Optional[Callback] = None,
        start_callback: Optional[Callback] = None,
        stop_callback: Optional[Callback] = None,
    ) -> None:

        self.connector = connector or MT5Connector()

        self.reconcile_callback = reconcile_callback
        self.start_callback = start_callback
        self.stop_callback = stop_callback

        self._accounts: dict[str, AccountRuntime] = {}
        self._registry_lock = asyncio.Lock()

        self._shutdown = False

    # ========================================================
    # VALIDATION
    # ========================================================

    @staticmethod
    def _validate_text(value: Any, name: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{name} is required")

        return value.strip()

    @staticmethod
    def _validate_timeout(value: Any) -> float:
        if isinstance(value, bool):
            raise ValueError(
                "timeout must be a positive finite number"
            )

        try:
            timeout = float(value)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(
                "timeout must be a positive finite number"
            ) from exc

        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError(
                "timeout must be a positive finite number"
            )

        return timeout

    @staticmethod
    def _validate_credentials(
        credentials: Any,
    ) -> dict[str, Any]:

        if not isinstance(credentials, dict) or not credentials:
            raise ValueError(
                "MT5 credentials must be a non-empty dictionary"
            )

        if not all(isinstance(key, str) for key in credentials):
            raise ValueError(
                "Credential field names must be strings"
            )

        return dict(credentials)

    @staticmethod
    def _validate_settings(settings: Any) -> dict[str, Any]:
        if settings is None:
            return {}

        if not isinstance(settings, dict):
            raise ValueError(
                "settings must be a dictionary"
            )

        return dict(settings)

    @staticmethod
    def _check_result(result: Any, operation: str) -> None:
        if result is False:
            raise RuntimeError(
                f"{operation} was rejected"
            )

        if isinstance(result, dict):
            if result.get("success") is False:
                raise RuntimeError(
                    result.get("error")
                    or f"{operation} failed"
                )

            if result.get("accepted") is False:
                raise RuntimeError(
                    result.get("error")
                    or f"{operation} was not accepted"
                )

    @staticmethod
    def _validate_snapshot(
        snapshot: Any,
        *,
        verify_price: bool,
    ) -> tuple[dict, list, Optional[dict]]:

        if not isinstance(snapshot, dict):
            raise RuntimeError(
                "Invalid broker snapshot"
            )

        account_data = snapshot.get("account")
        positions_data = snapshot.get("positions")
        price_data = snapshot.get("price")

        if not isinstance(account_data, dict):
            raise RuntimeError(
                "Broker account data unavailable"
            )

        if not isinstance(positions_data, list):
            raise RuntimeError(
                "Broker positions data unavailable"
            )

        if any(
            not isinstance(position, dict)
            for position in positions_data
        ):
            raise RuntimeError(
                "Broker snapshot contains an invalid position"
            )

        if verify_price and not isinstance(price_data, dict):
            raise RuntimeError(
                "Broker price data unavailable"
            )

        return (
            dict(account_data),
            [dict(position) for position in positions_data],
            dict(price_data) if isinstance(price_data, dict) else None,
        )

    # ========================================================
    # CALLBACK EXECUTION
    # ========================================================

    async def _invoke(
        self,
        callback: Optional[Callback],
        *args: Any,
    ) -> Any:

        if callback is None:
            return None

        if inspect.iscoroutinefunction(callback):
            return await callback(*args)

        result = await asyncio.to_thread(
            callback,
            *args,
        )

        if inspect.isawaitable(result):
            return await result

        return result

    # ========================================================
    # INTERNAL ACCOUNT LOOKUP
    # ========================================================

    def _get_runtime(
        self,
        account_id: str,
    ) -> AccountRuntime:

        account_id = self._validate_text(
            account_id,
            "account_id",
        )

        runtime = self._accounts.get(account_id)

        if runtime is None:
            raise KeyError(
                f"Account is not registered: {account_id}"
            )

        return runtime

    # ========================================================
    # REGISTRATION
    # ========================================================

    async def register_account(
        self,
        *,
        account_id: str,
        credentials: Optional[dict[str, Any]] = None,
        symbol: str = "XAUUSD",
        timeout: float = 10.0,
        settings: Optional[dict[str, Any]] = None,
        bridge_url: Optional[str] = None,
        api_key: Optional[str] = None,
    ) -> dict[str, Any]:

        """
        Register an isolated MT5 account.

        Required:
            account_id
            credentials

        Optional:
            symbol
            timeout
            settings

        bridge_url and api_key are accepted only to produce
        a clear error for callers still using the retired bridge.
        They are never used as MT5 broker credentials.
        """

        account_id = self._validate_text(
            account_id,
            "account_id",
        )

        symbol = self._validate_text(
            symbol,
            "symbol",
        )

        timeout = self._validate_timeout(timeout)

        if bridge_url is not None or api_key is not None:
            raise ValueError(
                "Legacy bridge registration is retired. "
                "Provide MT5 credentials instead."
            )

        private_credentials = self._validate_credentials(
            credentials
        )

        private_settings = self._validate_settings(settings)
        private_settings["timeout"] = timeout

        if self._shutdown:
            raise RuntimeError(
                "AccountManager is shutting down"
            )

        async with self._registry_lock:

            if self._shutdown:
                raise RuntimeError(
                    "AccountManager is shutting down"
                )

            existing = self._accounts.get(account_id)

            if existing is not None:
                async with existing.lock:

                    if existing.trading_enabled:
                        raise RuntimeError(
                            "Stop trading before replacing account configuration"
                        )

                    disconnect_result = (
                        await self.connector.disconnect_account(
                            account_id
                        )
                    )

                    self._check_result(
                        disconnect_result,
                        "Existing account disconnection",
                    )

                    existing.connected = False
                    existing.readiness_verified = False

            # MT5Connector.register_account is asynchronous.
            # It accepts credentials, symbol and settings.
            await self.connector.register_account(
                account_id=account_id,
                credentials=private_credentials,
                symbol=symbol,
                settings=private_settings,
            )

            runtime = AccountRuntime(
                account_id=account_id,
                symbol=symbol,
                timeout=timeout,
                registered=True,
            )

            self._accounts[account_id] = runtime

        return {
            "success": True,
            "account_id": account_id,
            "registered": True,
            "symbol": symbol,
        }

    # ========================================================
    # CONNECTION
    # ========================================================

    async def connect_account(
        self,
        account_id: str,
        *,
        verify_price: bool = True,
    ) -> dict[str, Any]:

        runtime = self._get_runtime(account_id)

        async with runtime.lock:
            return await self._connect_locked(
                runtime,
                verify_price,
            )

    async def _connect_locked(
        self,
        runtime: AccountRuntime,
        verify_price: bool,
    ) -> dict[str, Any]:

        runtime.last_error = None
        runtime.readiness_verified = False

        try:
            connection_result = (
                await self.connector.connect_account(
                    runtime.account_id
                )
            )

            self._check_result(
                connection_result,
                "Broker connection",
            )

            # get_client is asynchronous in MT5Connector.
            client = await self.connector.get_client(
                runtime.account_id
            )

            if client is None:
                raise RuntimeError(
                    "Account client is unavailable"
                )

            # get_broker_snapshot accepts symbol only.
            snapshot = await client.get_broker_snapshot(
                symbol=runtime.symbol if verify_price else None
            )

            (
                account_data,
                positions_data,
                price_data,
            ) = self._validate_snapshot(
                snapshot,
                verify_price=verify_price,
            )

            runtime.account_snapshot = account_data
            runtime.positions_snapshot = positions_data
            runtime.price_snapshot = price_data

            runtime.connected = True
            runtime.readiness_verified = True
            runtime.last_check_time = time.time()
            runtime.last_error = None

            return {
                "success": True,
                "account_id": runtime.account_id,
                "connected": True,
                "readiness_verified": True,
                "symbol": runtime.symbol,
                "positions_count": len(positions_data),
            }

        except Exception as exc:

            runtime.connected = False
            runtime.readiness_verified = False
            runtime.trading_enabled = False
            runtime.runtime_started_at = None
            runtime.last_error = str(exc)

            logger.warning(
                "Account readiness failed for %s: %s",
                runtime.account_id,
                type(exc).__name__,
            )

            return {
                "success": False,
                "account_id": runtime.account_id,
                "connected": False,
                "readiness_verified": False,
                "trading_enabled": False,
                "error": str(exc),
            }

    # ========================================================
    # REFRESH
    # ========================================================

    async def refresh_account(
        self,
        account_id: str,
    ) -> dict[str, Any]:

        runtime = self._get_runtime(account_id)

        async with runtime.lock:
            try:
                client = await self.connector.get_client(
                    runtime.account_id
                )

                snapshot = await client.get_broker_snapshot(
                    symbol=runtime.symbol
                )

                (
                    account_data,
                    positions_data,
                    price_data,
                ) = self._validate_snapshot(
                    snapshot,
                    verify_price=True,
                )

                runtime.account_snapshot = account_data
                runtime.positions_snapshot = positions_data
                runtime.price_snapshot = price_data

                runtime.connected = True
                runtime.readiness_verified = True
                runtime.last_check_time = time.time()
                runtime.last_error = None

                return {
                    "success": True,
                    "account_id": runtime.account_id,
                    "connected": True,
                    "readiness_verified": True,
                    "positions_count": len(positions_data),
                }

            except Exception as exc:
                runtime.readiness_verified = False
                runtime.last_error = str(exc)

                return {
                    "success": False,
                    "account_id": runtime.account_id,
                    "connected": runtime.connected,
                    "readiness_verified": False,
                    "error": str(exc),
                }

    # ========================================================
    # ENGINE START
    # ========================================================

    async def start_account(
        self,
        account_id: str,
    ) -> dict[str, Any]:

        runtime = self._get_runtime(account_id)

        readiness = await self.connect_account(
            runtime.account_id
        )

        if not readiness.get("success"):
            return {
                "success": False,
                "account_id": runtime.account_id,
                "trading_enabled": False,
                "error": readiness.get(
                    "error",
                    "Account not ready",
                ),
            }

        async with runtime.lock:

            if runtime.trading_enabled:
                return {
                    "success": True,
                    "account_id": runtime.account_id,
                    "trading_enabled": True,
                    "already_running": True,
                }

            if self.reconcile_callback is None:
                return {
                    "success": False,
                    "account_id": runtime.account_id,
                    "trading_enabled": False,
                    "error": (
                        "Position reconciliation callback "
                        "is not configured"
                    ),
                }

            if self.start_callback is None:
                return {
                    "success": False,
                    "account_id": runtime.account_id,
                    "trading_enabled": False,
                    "error": (
                        "Trading engine start_callback "
                        "is not configured"
                    ),
                }

            if not runtime.connected or not runtime.readiness_verified:
                return {
                    "success": False,
                    "account_id": runtime.account_id,
                    "trading_enabled": False,
                    "error": "Account readiness is not verified",
                }

            snapshot = {
                "account": dict(runtime.account_snapshot or {}),
                "positions": [
                    dict(position)
                    for position in runtime.positions_snapshot
                ],
                "price": (
                    dict(runtime.price_snapshot)
                    if runtime.price_snapshot is not None
                    else None
                ),
                "symbol": runtime.symbol,
            }

            try:
                # Existing broker positions must be reconciled
                # before the entry engine starts.
                reconcile_result = await self._invoke(
                    self.reconcile_callback,
                    runtime.account_id,
                    snapshot,
                )

                self._check_result(
                    reconcile_result,
                    "Position reconciliation",
                )

                start_result = await self._invoke(
                    self.start_callback,
                    runtime.account_id,
                    snapshot,
                )

                self._check_result(
                    start_result,
                    "Trading engine start",
                )

                runtime.trading_enabled = True
                runtime.runtime_started_at = time.time()
                runtime.last_error = None

                return {
                    "success": True,
                    "account_id": runtime.account_id,
                    "trading_enabled": True,
                    "positions_reconciled": True,
                }

            except Exception as exc:
                runtime.trading_enabled = False
                runtime.runtime_started_at = None
                runtime.last_error = str(exc)

                if self.stop_callback is not None:
                    try:
                        await self._invoke(
                            self.stop_callback,
                            runtime.account_id,
                        )
                    except Exception:
                        logger.exception(
                            "Engine rollback failed for account %s",
                            runtime.account_id,
                        )

                logger.exception(
                    "Trading start failed for account %s",
                    runtime.account_id,
                )

                return {
                    "success": False,
                    "account_id": runtime.account_id,
                    "trading_enabled": False,
                    "error": str(exc),
                }

    # ========================================================
    # ENGINE STOP
    # ========================================================

    async def stop_account(
        self,
        account_id: str,
    ) -> dict[str, Any]:

        runtime = self._get_runtime(account_id)

        async with runtime.lock:

            if not runtime.trading_enabled:
                return {
                    "success": True,
                    "account_id": runtime.account_id,
                    "trading_enabled": False,
                    "already_stopped": True,
                    "positions_closed": False,
                }

            if self.stop_callback is None:
                runtime.last_error = (
                    "Trading engine stop_callback is not configured"
                )

                return {
                    "success": False,
                    "account_id": runtime.account_id,
                    "trading_enabled": True,
                    "error": runtime.last_error,
                }

            try:
                result = await self._invoke(
                    self.stop_callback,
                    runtime.account_id,
                )

                self._check_result(
                    result,
                    "Trading engine stop",
                )

                runtime.trading_enabled = False
                runtime.runtime_started_at = None
                runtime.last_error = None

                return {
                    "success": True,
                    "account_id": runtime.account_id,
                    "trading_enabled": False,
                    "positions_closed": False,
                }

            except Exception as exc:
                runtime.last_error = str(exc)

                return {
                    "success": False,
                    "account_id": runtime.account_id,
                    "trading_enabled": runtime.trading_enabled,
                    "error": str(exc),
                }

    # ========================================================
    # DISCONNECTION
    # ========================================================

    async def disconnect_account(
        self,
        account_id: str,
        *,
        stop_trading: bool = True,
    ) -> dict[str, Any]:

        runtime = self._get_runtime(account_id)

        if stop_trading and runtime.trading_enabled:
            stop_result = await self.stop_account(
                runtime.account_id
            )

            if not stop_result.get("success"):
                return stop_result

        async with runtime.lock:

            if runtime.trading_enabled:
                return {
                    "success": False,
                    "account_id": runtime.account_id,
                    "error": (
                        "Cannot disconnect while trading "
                        "is still enabled"
                    ),
                }

            try:
                result = await self.connector.disconnect_account(
                    runtime.account_id
                )

                self._check_result(
                    result,
                    "Broker disconnection",
                )

                runtime.connected = False
                runtime.readiness_verified = False
                runtime.last_error = None

                return {
                    "success": True,
                    "account_id": runtime.account_id,
                    "connected": False,
                    "trading_enabled": False,
                }

            except Exception as exc:
                runtime.last_error = str(exc)

                return {
                    "success": False,
                    "account_id": runtime.account_id,
                    "connected": runtime.connected,
                    "error": str(exc),
                }

    # ========================================================
    # ACCOUNT REMOVAL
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

            runtime = self._accounts.get(account_id)

            if runtime is None:
                return {
                    "success": False,
                    "account_id": account_id,
                    "removed": False,
                    "error": "Account is not registered",
                }

            async with runtime.lock:
                try:
                    if runtime.trading_enabled:
                        if self.stop_callback is None:
                            raise RuntimeError(
                                "Cannot remove an account without "
                                "a configured stop callback"
                            )

                        stop_result = await self._invoke(
                            self.stop_callback,
                            account_id,
                        )

                        self._check_result(
                            stop_result,
                            "Trading engine stop",
                        )

                        runtime.trading_enabled = False
                        runtime.runtime_started_at = None

                    disconnect_result = (
                        await self.connector.disconnect_account(
                            account_id
                        )
                    )

                    self._check_result(
                        disconnect_result,
                        "Broker disconnection",
                    )

                    runtime.connected = False
                    runtime.readiness_verified = False

                    remove_result = await self.connector.remove_account(
                        account_id
                    )

                    self._check_result(
                        remove_result,
                        "Connector account removal",
                    )

                    self._accounts.pop(account_id, None)

                    return {
                        "success": True,
                        "account_id": account_id,
                        "removed": True,
                    }

                except Exception as exc:
                    runtime.last_error = str(exc)

                    logger.exception(
                        "Account removal failed for %s",
                        account_id,
                    )

                    return {
                        "success": False,
                        "account_id": account_id,
                        "removed": False,
                        "error": str(exc),
                    }

    # ========================================================
    # ACCOUNT STATUS
    # ========================================================

    def get_account_status(
        self,
        account_id: str,
    ) -> dict[str, Any]:

        runtime = self._get_runtime(account_id)

        return {
            "account_id": runtime.account_id,
            "symbol": runtime.symbol,
            "registered": runtime.registered,
            "connected": runtime.connected,
            "readiness_verified": runtime.readiness_verified,
            "trading_enabled": runtime.trading_enabled,
            "positions_count": len(runtime.positions_snapshot),
            "last_check_time": runtime.last_check_time,
            "runtime_started_at": runtime.runtime_started_at,
            "last_error": runtime.last_error,
        }

    def get_all_account_statuses(
        self,
    ) -> list[dict[str, Any]]:

        return [
            self.get_account_status(account_id)
            for account_id in list(self._accounts.keys())
        ]

    # ========================================================
    # SHUTDOWN
    # ========================================================

    async def shutdown(self) -> None:

        if self._shutdown:
            return

        self._shutdown = True

        # Do not disconnect the broker if an engine could not be
        # confirmed stopped. Disconnecting it could interrupt
        # management of existing positions.
        all_engines_stopped = True

        for account_id in list(self._accounts.keys()):

            runtime = self._accounts.get(account_id)

            if runtime is None:
                continue

            if runtime.trading_enabled:
                result = await self.stop_account(account_id)

                if not result.get("success"):
                    all_engines_stopped = False

                    logger.error(
                        "Could not confirm engine stop for %s: %s",
                        account_id,
                        result.get("error"),
                    )

                    continue

            try:
                result = await self.disconnect_account(
                    account_id,
                    stop_trading=False,
                )

                if not result.get("success"):
                    all_engines_stopped = False

                    logger.warning(
                        "Account disconnection failed for %s: %s",
                        account_id,
                        result.get("error"),
                    )

            except Exception:
                all_engines_stopped = False

                logger.exception(
                    "Shutdown disconnection failed for %s",
                    account_id,
                )

        if all_engines_stopped:
            await self.connector.shutdown()
        else:
            logger.error(
                "Connector shutdown skipped because one or more "
                "account engines could not be safely stopped."
            )
