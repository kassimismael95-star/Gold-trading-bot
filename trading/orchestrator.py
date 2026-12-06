"""
GOLD SCALPER AI
File: trading/orchestrator.py

MULTI-ACCOUNT LIFECYCLE ORCHESTRATION

Responsibilities:
- Connect AccountManager to EngineRegistry.
- Maintain isolated engine instances for each account.
- Route registration, start, stop, status, removal and shutdown.
- Require broker-position reconciliation before engine startup.
- Serialize lifecycle operations per account.
- Keep private MT5 credentials away from engine_factory.
- Propagate lifecycle failures instead of reporting false success.

This layer does not create trading signals, change confidence
calculations, modify lot sizing, or impose trading entry filters.

No trading strategy is implemented here.
"""

from __future__ import annotations

import asyncio
import copy
import inspect
import logging
import math

from typing import Any, Callable, Optional

from .account_manager import AccountManager
from .engine_registry import EngineRegistry


logger = logging.getLogger("gold_scalper.orchestrator")


class TradingOrchestrator:
    """
    Central lifecycle coordinator for multiple trading accounts.

    engine_factory(account_id, account_snapshot) must return an
    independent engine instance for that account.

    The factory receives a sanitized account snapshot and broker
    positions. Private MT5 credentials are removed before the
    snapshot reaches EngineRegistry.

    Account registration expects:

        {
            "credentials": {
                "login": "...",
                "password": "...",
                "server": "..."
            },
            "symbol": "XAUUSD",
            "timeout": 10.0,
            "settings": {}
        }

    The actual credential fields required by the registered MT5
    broker adapter must be respected.
    """

    _SENSITIVE_KEYS = {
        "credentials",
        "credential",
        "password",
        "passwd",
        "passphrase",
        "secret",
        "client_secret",
        "api_key",
        "apikey",
        "access_token",
        "refresh_token",
        "auth_token",
        "token",
        "private_key",
        "login",
    }

    def __init__(
        self,
        connector: Any,
        engine_factory: Callable[[str, dict[str, Any]], Any],
    ) -> None:

        if connector is None:
            raise ValueError(
                "connector is required"
            )

        if not callable(engine_factory):
            raise TypeError(
                "engine_factory must be callable"
            )

        self.connector = connector

        self._closed = False

        self._shutdown_lock = asyncio.Lock()
        self._account_locks_lock = asyncio.Lock()

        self._account_locks: dict[str, asyncio.Lock] = {}

        self.engine_registry = EngineRegistry(
            engine_factory=engine_factory
        )

        self.account_manager = AccountManager(
            connector=connector,
            reconcile_callback=(
                self._account_manager_reconcile_callback
            ),
            start_callback=(
                self._account_manager_start_callback
            ),
            stop_callback=(
                self.engine_registry.account_manager_stop_callback
            ),
        )

    # ========================================================
    # VALIDATION
    # ========================================================

    @staticmethod
    def _validate_account_id(
        account_id: Any,
    ) -> str:

        if not isinstance(account_id, str):
            raise ValueError(
                "account_id must be a non-empty string"
            )

        account_id = account_id.strip()

        if not account_id:
            raise ValueError(
                "account_id must be a non-empty string"
            )

        return account_id

    @staticmethod
    def _validate_account_config(
        account_config: Any,
    ) -> dict[str, Any]:

        if not isinstance(account_config, dict):
            raise TypeError(
                "account_config must be a dictionary"
            )

        credentials = account_config.get("credentials")

        if not isinstance(credentials, dict) or not credentials:
            raise ValueError(
                "account_config.credentials must be a non-empty dictionary"
            )

        if not all(
            isinstance(key, str)
            for key in credentials
        ):
            raise ValueError(
                "Credential field names must be strings"
            )

        symbol = account_config.get(
            "symbol",
            "XAUUSD",
        )

        if not isinstance(symbol, str) or not symbol.strip():
            raise ValueError(
                "account_config.symbol must be a non-empty string"
            )

        timeout = account_config.get(
            "timeout",
            10.0,
        )

        if isinstance(timeout, bool):
            raise ValueError(
                "account_config.timeout must be positive and finite"
            )

        try:
            timeout = float(timeout)

        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(
                "account_config.timeout must be positive and finite"
            ) from exc

        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError(
                "account_config.timeout must be positive and finite"
            )

        settings = account_config.get(
            "settings",
            {},
        )

        if not isinstance(settings, dict):
            raise ValueError(
                "account_config.settings must be a dictionary"
            )

        try:
            private_credentials = copy.deepcopy(
                credentials
            )

            private_settings = copy.deepcopy(
                settings
            )

        except Exception as exc:
            raise ValueError(
                "Account configuration could not be copied safely"
            ) from exc

        return {
            "credentials": private_credentials,
            "symbol": symbol.strip(),
            "timeout": timeout,
            "settings": private_settings,
        }

    # ========================================================
    # CREDENTIAL PROTECTION
    # ========================================================

    @classmethod
    def _sanitise_snapshot_value(
        cls,
        value: Any,
    ) -> Any:
        """
        Recursively remove credential fields from snapshots.

        The original snapshot is not modified.

        This prevents nested credential dictionaries from being
        passed to the engine factory through AccountManager
        reconciliation or startup callbacks.
        """

        if isinstance(value, dict):

            cleaned = {}

            for key, item in value.items():

                if not isinstance(key, str):
                    continue

                normalised_key = (
                    key.strip()
                    .lower()
                    .replace("-", "_")
                    .replace(" ", "_")
                )

                if normalised_key in cls._SENSITIVE_KEYS:
                    continue

                cleaned[key] = cls._sanitise_snapshot_value(
                    item
                )

            return cleaned

        if isinstance(value, list):
            return [
                cls._sanitise_snapshot_value(item)
                for item in value
            ]

        if isinstance(value, tuple):
            return tuple(
                cls._sanitise_snapshot_value(item)
                for item in value
            )

        if isinstance(value, set):
            return {
                cls._sanitise_snapshot_value(item)
                for item in value
            }

        try:
            return copy.deepcopy(value)

        except Exception as exc:
            raise ValueError(
                "Account snapshot contains a value that "
                "cannot be safely copied"
            ) from exc

    @classmethod
    def _sanitise_snapshot(
        cls,
        snapshot: Any,
    ) -> dict[str, Any]:

        if not isinstance(snapshot, dict):
            raise TypeError(
                "Account snapshot must be a dictionary"
            )

        cleaned = cls._sanitise_snapshot_value(
            snapshot
        )

        if not isinstance(cleaned, dict):
            raise ValueError(
                "Sanitized account snapshot is invalid"
            )

        if not isinstance(cleaned.get("positions"), list):
            raise ValueError(
                "Account snapshot must contain broker positions as a list"
            )

        return cleaned

    # ========================================================
    # INTERNAL HELPERS
    # ========================================================

    @staticmethod
    async def _call_maybe_async(
        function: Callable[..., Any],
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        """
        Support synchronous and asynchronous component methods.

        Synchronous methods run outside the event loop.
        """

        if inspect.iscoroutinefunction(function):
            return await function(*args, **kwargs)

        result = await asyncio.to_thread(
            function,
            *args,
            **kwargs,
        )

        if inspect.isawaitable(result):
            return await result

        return result

    @staticmethod
    def _operation_succeeded(
        result: Any,
    ) -> bool:

        if result is False:
            return False

        if isinstance(result, dict):

            if result.get("success") is False:
                return False

            if result.get("accepted") is False:
                return False

        return True

    @staticmethod
    def _error_message(
        result: Any,
        fallback: str,
    ) -> str:

        if isinstance(result, dict):

            error = result.get("error")

            if isinstance(error, str) and error.strip():
                return error

        return fallback

    def _ensure_open(self) -> None:

        if self._closed:
            raise RuntimeError(
                "TradingOrchestrator is shut down"
            )

    async def _get_account_lock(
        self,
        account_id: str,
    ) -> asyncio.Lock:

        account_id = self._validate_account_id(
            account_id
        )

        async with self._account_locks_lock:

            lock = self._account_locks.get(account_id)

            if lock is None:
                lock = asyncio.Lock()

                self._account_locks[account_id] = lock

            return lock

    async def _account_manager_reconcile_callback(
        self,
        account_id: str,
        snapshot: dict[str, Any],
    ) -> dict[str, Any]:
        """
        AccountManager reconciliation callback.

        Only the sanitized snapshot is passed into EngineRegistry.
        """

        account_id = self._validate_account_id(
            account_id
        )

        safe_snapshot = self._sanitise_snapshot(
            snapshot
        )

        return await (
            self.engine_registry.account_manager_reconcile_callback(
                account_id,
                safe_snapshot,
            )
        )

    async def _account_manager_start_callback(
        self,
        account_id: str,
        snapshot: dict[str, Any],
    ) -> dict[str, Any]:
        """
        AccountManager startup callback.

        The same credential sanitization is applied to startup
        snapshots before they reach EngineRegistry.
        """

        account_id = self._validate_account_id(
            account_id
        )

        safe_snapshot = self._sanitise_snapshot(
            snapshot
        )

        return await (
            self.engine_registry.account_manager_start_callback(
                account_id,
                safe_snapshot,
            )
        )

    # ========================================================
    # ACCOUNT REGISTRATION
    # ========================================================

    async def register_account(
        self,
        account_id: str,
        account_config: dict[str, Any],
    ) -> dict[str, Any]:

        """
        Register one isolated MT5 account.

        Required:
            account_id
            account_config.credentials

        Optional:
            account_config.symbol
            account_config.timeout
            account_config.settings

        Retired bridge_url and api_key registration is not supported.
        """

        self._ensure_open()

        account_id = self._validate_account_id(
            account_id
        )

        config = self._validate_account_config(
            account_config
        )

        lock = await self._get_account_lock(
            account_id
        )

        async with lock:

            self._ensure_open()

            try:
                result = await self._call_maybe_async(
                    self.account_manager.register_account,
                    account_id=account_id,
                    credentials=config["credentials"],
                    symbol=config["symbol"],
                    timeout=config["timeout"],
                    settings=config["settings"],
                )

                success = self._operation_succeeded(
                    result
                )

                return {
                    "success": success,
                    "account_id": account_id,
                    "result": result,
                }

            except Exception as exc:

                # Never log credentials or account configuration.
                logger.error(
                    "Account registration failed for account_id=%s (%s)",
                    account_id,
                    type(exc).__name__,
                )

                return {
                    "success": False,
                    "account_id": account_id,
                    "error": str(exc),
                }

    # ========================================================
    # ACCOUNT START
    # ========================================================

    async def start_account(
        self,
        account_id: str,
    ) -> dict[str, Any]:

        """
        Start one account.

        Required sequence is controlled by AccountManager:

        1. Connect to the broker.
        2. Verify broker account information and state.
        3. Retrieve current broker positions.
        4. Reconcile positions with the account engine.
        5. Start the engine only after reconciliation succeeds.

        This layer does not modify the original entry strategy.
        """

        self._ensure_open()

        account_id = self._validate_account_id(
            account_id
        )

        lock = await self._get_account_lock(
            account_id
        )

        async with lock:

            self._ensure_open()

            try:
                result = await self._call_maybe_async(
                    self.account_manager.start_account,
                    account_id,
                )

                success = self._operation_succeeded(
                    result
                )

                return {
                    "success": success,
                    "account_id": account_id,
                    "result": result,
                    "error": (
                        None
                        if success
                        else self._error_message(
                            result,
                            "Account could not be started",
                        )
                    ),
                }

            except Exception as exc:

                logger.error(
                    "Account start failed for account_id=%s (%s)",
                    account_id,
                    type(exc).__name__,
                )

                return {
                    "success": False,
                    "account_id": account_id,
                    "error": str(exc),
                }

    # ========================================================
    # ACCOUNT STOP
    # ========================================================

    async def stop_account(
        self,
        account_id: str,
    ) -> dict[str, Any]:

        """
        Stop the account's trading engine.

        Ordinary Stop does not close existing broker positions.
        """

        self._ensure_open()

        account_id = self._validate_account_id(
            account_id
        )

        lock = await self._get_account_lock(
            account_id
        )

        async with lock:

            self._ensure_open()

            try:
                result = await self._call_maybe_async(
                    self.account_manager.stop_account,
                    account_id,
                )

                success = self._operation_succeeded(
                    result
                )

                return {
                    "success": success,
                    "account_id": account_id,
                    "result": result,
                    "error": (
                        None
                        if success
                        else self._error_message(
                            result,
                            "Account could not be stopped",
                        )
                    ),
                }

            except Exception as exc:

                logger.error(
                    "Account stop failed for account_id=%s (%s)",
                    account_id,
                    type(exc).__name__,
                )

                return {
                    "success": False,
                    "account_id": account_id,
                    "error": str(exc),
                }

    # ========================================================
    # ACCOUNT STATUS
    # ========================================================

    async def get_account_status(
        self,
        account_id: str,
    ) -> dict[str, Any]:

        self._ensure_open()

        account_id = self._validate_account_id(
            account_id
        )

        lock = await self._get_account_lock(
            account_id
        )

        async with lock:

            self._ensure_open()

            account_status = await self._call_maybe_async(
                self.account_manager.get_account_status,
                account_id,
            )

            engine_status = (
                self.engine_registry.get_status(
                    account_id
                )
            )

            return {
                "account_id": account_id,
                "account": account_status,
                "engine": engine_status,
            }

    async def get_all_statuses(
        self,
    ) -> dict[str, Any]:

        self._ensure_open()

        accounts = await self._call_maybe_async(
            self.account_manager.get_all_account_statuses
        )

        engines = self.engine_registry.get_all_statuses()

        return {
            "accounts": accounts,
            "engines": engines,
        }

    # ========================================================
    # ACCOUNT REMOVAL
    # ========================================================

    async def remove_account(
        self,
        account_id: str,
    ) -> dict[str, Any]:

        """
        Remove an account after its engine has stopped and its
        broker connector has been disconnected.

        AccountManager owns the broker connection lifecycle.
        EngineRegistry owns the engine lifecycle.
        """

        self._ensure_open()

        account_id = self._validate_account_id(
            account_id
        )

        lock = await self._get_account_lock(
            account_id
        )

        async with lock:

            self._ensure_open()

            try:
                result = await self._call_maybe_async(
                    self.account_manager.remove_account,
                    account_id,
                )

                if not self._operation_succeeded(result):
                    return {
                        "success": False,
                        "account_id": account_id,
                        "error": self._error_message(
                            result,
                            "Account manager refused removal",
                        ),
                        "result": result,
                    }

                engine_result = await (
                    self.engine_registry.remove_account(
                        account_id
                    )
                )

                if not self._operation_succeeded(
                    engine_result
                ):
                    return {
                        "success": False,
                        "account_id": account_id,
                        "error": self._error_message(
                            engine_result,
                            "Engine registry refused removal",
                        ),
                        "result": result,
                        "engine_result": engine_result,
                    }

                return {
                    "success": True,
                    "account_id": account_id,
                    "result": result,
                    "engine_result": engine_result,
                }

            except Exception as exc:

                logger.error(
                    "Account removal failed for account_id=%s (%s)",
                    account_id,
                    type(exc).__name__,
                )

                return {
                    "success": False,
                    "account_id": account_id,
                    "error": str(exc),
                }

    # ========================================================
    # SHUTDOWN
    # ========================================================

    async def shutdown(self) -> dict[str, Any]:

        """
        Stop engines before AccountManager disconnects broker
        connectors.

        Shutdown is idempotent.

        New lifecycle operations are rejected after shutdown
        begins. Operations already holding an account lock are
        allowed to finish before component shutdown proceeds.
        """

        async with self._shutdown_lock:

            if self._closed:
                return {
                    "success": True,
                    "already_shutdown": True,
                }

            self._closed = True

            # Snapshot the known account locks. Since _closed is
            # already true, no new public operation can create
            # another account lock.
            async with self._account_locks_lock:
                account_locks = list(
                    self._account_locks.values()
                )

            # Wait for in-flight account lifecycle operations.
            for lock in account_locks:
                await lock.acquire()

            results: dict[str, Any] = {}

            try:
                try:
                    results["engine_registry"] = (
                        await self.engine_registry.shutdown()
                    )

                except Exception as exc:
                    logger.error(
                        "Engine registry shutdown failed (%s)",
                        type(exc).__name__,
                    )

                    results["engine_registry"] = {
                        "success": False,
                        "error": str(exc),
                    }

                # AccountManager owns connector disconnection.
                try:
                    await self._call_maybe_async(
                        self.account_manager.shutdown
                    )

                    results["account_manager"] = {
                        "success": True,
                    }

                except Exception as exc:
                    logger.error(
                        "Account manager shutdown failed (%s)",
                        type(exc).__name__,
                    )

                    results["account_manager"] = {
                        "success": False,
                        "error": str(exc),
                    }

            finally:
                for lock in reversed(account_locks):
                    lock.release()

            success = all(
                isinstance(result, dict)
                and result.get("success", False)
                for result in results.values()
            )

            return {
                "success": success,
                "shutdown": True,
                "components": results,
            }

    # ========================================================
    # ASYNC CONTEXT MANAGER
    # ========================================================

    async def __aenter__(
        self,
    ) -> "TradingOrchestrator":

        self._ensure_open()

        return self

    async def __aexit__(
        self,
        exc_type: Any,
        exc_value: Any,
        traceback: Any,
    ) -> None:

        await self.shutdown()
