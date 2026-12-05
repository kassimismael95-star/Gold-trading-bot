
"""
GOLD SCALPER AI
File: trading/orchestrator.py

Multi-account lifecycle orchestration.

Responsibilities:
- Connect AccountManager to EngineRegistry.
- Maintain isolated engine instances for each account.
- Route registration, start, stop, status, removal and shutdown.
- Ensure broker-position reconciliation occurs before engine startup.
- Propagate lifecycle failures instead of reporting false success.

This layer does not create trading signals, change confidence
calculations, modify lot sizing, or impose trading entry filters.

MT5 credentials are passed to AccountManager and are never
passed to the engine factory or included in returned results.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import math

from typing import Any, Callable


from .account_manager import AccountManager
from .engine_registry import EngineRegistry


logger = logging.getLogger(__name__)


class TradingOrchestrator:
    """
    Central lifecycle coordinator for multiple trading accounts.

    engine_factory(account_id, account_snapshot) must return an
    independent engine instance for that account.

    The factory receives broker account information and positions,
    never the customer's private MT5 credentials.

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

    def __init__(
        self,
        connector: Any,
        engine_factory: Callable[[str, dict[str, Any]], Any],
    ) -> None:

        if connector is None:
            raise ValueError("connector is required")

        if not callable(engine_factory):
            raise TypeError(
                "engine_factory must be callable"
            )

        self.connector = connector
        self._closed = False
        self._shutdown_lock = asyncio.Lock()

        self.engine_registry = EngineRegistry(
            engine_factory=engine_factory
        )

        self.account_manager = AccountManager(
            connector=connector,
            reconcile_callback=(
                self.engine_registry.account_manager_reconcile_callback
            ),
            start_callback=(
                self.engine_registry.account_manager_start_callback
            ),
            stop_callback=(
                self.engine_registry.account_manager_stop_callback
            ),
        )

    # ========================================================
    # VALIDATION
    # ========================================================

    @staticmethod
    def _validate_account_id(account_id: Any) -> str:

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

        # Copy containers so callers cannot mutate the dictionaries
        # while registration is being processed.
        return {
            "credentials": dict(credentials),
            "symbol": symbol.strip(),
            "timeout": timeout,
            "settings": dict(settings),
        }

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

        Synchronous methods execute outside the event loop.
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
    def _operation_succeeded(result: Any) -> bool:

        if result is False:
            return False

        if isinstance(result, dict):
            if result.get("success") is False:
                return False

            if result.get("accepted") is False:
                return False

        return True

    @staticmethod
    def _error_message(result: Any, fallback: str) -> str:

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

        try:
            result = await self.account_manager.register_account(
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

            # Do not log credentials or the account configuration.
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

        Required sequence:

        1. Connect to the broker.
        2. Verify account information and broker state.
        3. Retrieve current broker positions.
        4. Reconcile existing positions with the engine.
        5. Start the engine only after successful reconciliation.

        This layer does not modify the original entry strategy.
        """

        self._ensure_open()

        account_id = self._validate_account_id(
            account_id
        )

        try:
            result = await self.account_manager.start_account(
                account_id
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

        try:
            result = await self.account_manager.stop_account(
                account_id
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

        account_status = (
            self.account_manager.get_account_status(
                account_id
            )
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

    async def get_all_statuses(self) -> dict[str, Any]:

        self._ensure_open()

        return {
            "accounts": (
                self.account_manager.get_all_account_statuses()
            ),
            "engines": (
                self.engine_registry.get_all_statuses()
            ),
        }

    # ========================================================
    # ACCOUNT REMOVAL
    # ========================================================

    async def remove_account(
        self,
        account_id: str,
    ) -> dict[str, Any]:

        """
        Remove an account only after its engine has stopped
        and its broker connector has been disconnected.

        EngineRegistry removal happens after AccountManager removal
        because AccountManager invokes the engine stop callback.
        """

        self._ensure_open()

        account_id = self._validate_account_id(
            account_id
        )

        try:
            result = await self.account_manager.remove_account(
                account_id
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

            engine_result = (
                await self.engine_registry.remove_account(
                    account_id
                )
            )

            if not self._operation_succeeded(engine_result):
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
        Stop engines before disconnecting broker connectors.

        EngineRegistry is stopped first. AccountManager then performs
        its own stop verification, disconnects accounts and shuts
        down the connector.

        Shutdown is idempotent.
        """

        async with self._shutdown_lock:

            if self._closed:
                return {
                    "success": True,
                    "already_shutdown": True,
                }

            self._closed = True

            results = {}

            # First attempt to stop every engine.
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

            # AccountManager owns connector lifecycle and performs
            # a second stop verification before disconnection.
            try:
                await self.account_manager.shutdown()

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

            success = all(
                result.get("success", False)
                for result in results.values()
                if isinstance(result, dict)
            )

            return {
                "success": success,
                "shutdown": True,
                "components": results,
            }

    # ========================================================
    # ASYNC CONTEXT MANAGER
    # ========================================================

    async def __aenter__(self) -> "TradingOrchestrator":

        self._ensure_open()
        return self

    async def __aexit__(
        self,
        exc_type: Any,
        exc_value: Any,
        traceback: Any,
    ) -> None:

        await self.shutdown()
