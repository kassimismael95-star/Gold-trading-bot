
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
"""

from __future__ import annotations

import asyncio
import inspect
import logging
from typing import Any, Callable, Dict

from .account_manager import AccountManager
from .engine_registry import EngineRegistry


logger = logging.getLogger(__name__)


class TradingOrchestrator:
    """
    Central lifecycle coordinator for multiple trading accounts.

    engine_factory(account_id, account_snapshot) must return an
    independent engine instance for that account.

    The factory receives the broker account snapshot, not the
    customer's private bridge API key.
    """

    def __init__(
        self,
        connector: Any,
        engine_factory: Callable[[str, Dict[str, Any]], Any],
    ) -> None:
        if connector is None:
            raise ValueError("connector is required")

        if not callable(engine_factory):
            raise TypeError("engine_factory must be callable")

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

    @staticmethod
    async def _call_maybe_async(
        function: Callable[..., Any],
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        """
        Support both synchronous and asynchronous component methods.

        Synchronous methods execute in a worker thread so that they
        do not block the asyncio event loop.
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
        """
        Interpret lifecycle operation results consistently.

        A component returning False or {"success": False} must not
        be reported as a successful operation.
        """
        if result is False:
            return False

        if isinstance(result, dict):
            return result.get("success") is not False

        return True

    def _ensure_open(self) -> None:
        if self._closed:
            raise RuntimeError(
                "TradingOrchestrator is shut down"
            )

    async def register_account(
        self,
        account_id: str,
        account_config: Dict[str, Any],
    ) -> Dict[str, Any]:
        """
        Register one isolated MT5 account.

        Required account_config fields:
            bridge_url
            api_key

        Optional fields:
            symbol
            timeout

        Private credentials are never included in returned results
        or logged by this orchestration layer.
        """
        self._ensure_open()

        if not isinstance(account_id, str) or not account_id.strip():
            raise ValueError(
                "account_id must be a non-empty string"
            )

        if not isinstance(account_config, dict):
            raise TypeError(
                "account_config must be a dictionary"
            )

        bridge_url = account_config.get("bridge_url")
        api_key = account_config.get("api_key")
        symbol = account_config.get("symbol", "XAUUSD")
        timeout = account_config.get("timeout", 10.0)

        if not isinstance(bridge_url, str) or not bridge_url.strip():
            raise ValueError(
                "account_config.bridge_url is required"
            )

        if not isinstance(api_key, str) or not api_key:
            raise ValueError(
                "account_config.api_key is required"
            )

        if not isinstance(symbol, str) or not symbol.strip():
            raise ValueError(
                "account_config.symbol must be a non-empty string"
            )

        try:
            timeout = float(timeout)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(
                "account_config.timeout must be a valid number"
            ) from exc

        if timeout <= 0:
            raise ValueError(
                "account_config.timeout must be positive"
            )

        try:
            result = await self.account_manager.register_account(
                account_id=account_id.strip(),
                bridge_url=bridge_url.strip(),
                api_key=api_key,
                symbol=symbol.strip(),
                timeout=timeout,
            )

            success = self._operation_succeeded(result)

            return {
                "success": success,
                "account_id": account_id.strip(),
                "result": result,
            }

        except Exception:
            logger.exception(
                "Account registration failed for account_id=%s",
                account_id,
            )

            return {
                "success": False,
                "account_id": account_id,
                "error": "Account registration failed",
            }

    async def start_account(
        self,
        account_id: str,
    ) -> Dict[str, Any]:
        """
        Connect, verify readiness, reconcile broker positions,
        and start the account's independent trading engine.

        No engine should open new trades before reconciliation succeeds.
        """
        self._ensure_open()

        try:
            result = await self.account_manager.start_account(
                account_id
            )

            success = self._operation_succeeded(result)

            return {
                "success": success,
                "account_id": account_id,
                "result": result,
            }

        except Exception:
            logger.exception(
                "Account start failed for account_id=%s",
                account_id,
            )

            return {
                "success": False,
                "account_id": account_id,
                "error": "Account could not be started",
            }

    async def stop_account(
        self,
        account_id: str,
    ) -> Dict[str, Any]:
        """
        Stop the account's engine.

        Stopping the engine does not automatically close broker
        positions. Existing positions remain subject to the engine's
        position-management and broker-management policies.
        """
        self._ensure_open()

        try:
            result = await self.account_manager.stop_account(
                account_id
            )

            success = self._operation_succeeded(result)

            return {
                "success": success,
                "account_id": account_id,
                "result": result,
            }

        except Exception:
            logger.exception(
                "Account stop failed for account_id=%s",
                account_id,
            )

            return {
                "success": False,
                "account_id": account_id,
                "error": "Account could not be stopped",
            }

    async def get_account_status(
        self,
        account_id: str,
    ) -> Dict[str, Any]:
        """
        Return account connection and engine lifecycle status.
        """
        self._ensure_open()

        account_status = self.account_manager.get_account_status(
            account_id
        )

        engine_status = self.engine_registry.get_status(
            account_id
        )

        return {
            "account_id": account_id,
            "account": account_status,
            "engine": engine_status,
        }

    async def get_all_statuses(self) -> Dict[str, Any]:
        """
        Return status for all registered accounts and engines.
        """
        self._ensure_open()

        account_statuses = (
            self.account_manager.get_all_account_statuses()
        )

        engine_statuses = (
            self.engine_registry.get_all_statuses()
        )

        return {
            "accounts": account_statuses,
            "engines": engine_statuses,
        }

    async def remove_account(
        self,
        account_id: str,
    ) -> Dict[str, Any]:
        """
        Stop and disconnect an account before removing its engine.

        A failed account-manager removal must not be reported as success.
        """
        self._ensure_open()

        try:
            result = await self.account_manager.remove_account(
                account_id
            )

            if not self._operation_succeeded(result):
                return {
                    "success": False,
                    "account_id": account_id,
                    "error": "Account manager refused removal",
                    "result": result,
                }

            engine_result = await self.engine_registry.remove_account(
                account_id
            )

            if not self._operation_succeeded(engine_result):
                return {
                    "success": False,
                    "account_id": account_id,
                    "error": "Engine registry refused removal",
                    "result": engine_result,
                }

            return {
                "success": True,
                "account_id": account_id,
                "result": result,
                "engine_result": engine_result,
            }

        except Exception:
            logger.exception(
                "Account removal failed for account_id=%s",
                account_id,
            )

            return {
                "success": False,
                "account_id": account_id,
                "error": "Account could not be removed",
            }

    async def shutdown(self) -> None:
        """
        Stop orchestration and release resources.

        Shutdown is idempotent.

        AccountManager owns connector shutdown, so the connector is
        deliberately not shut down a second time here.
        """
        async with self._shutdown_lock:
            if self._closed:
                return

            self._closed = True

            shutdown_errors = []

            # AccountManager first:
            # stops engines through its configured callback,
            # disconnects accounts, then shuts down the connector.
            components = (
                ("account_manager", self.account_manager),
                ("engine_registry", self.engine_registry),
            )

            for component_name, component in components:
                shutdown_method = getattr(
                    component,
                    "shutdown",
                    None,
                )

                if not callable(shutdown_method):
                    continue

                try:
                    await self._call_maybe_async(
                        shutdown_method
                    )

                except Exception:
                    shutdown_errors.append(component_name)

                    logger.exception(
                        "Shutdown failed for component=%s",
                        component_name,
                    )

            if shutdown_errors:
                logger.error(
                    "Orchestrator shutdown completed with errors: %s",
                    ", ".join(shutdown_errors),
                )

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
