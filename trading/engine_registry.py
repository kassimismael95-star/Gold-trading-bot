
"""
Gold Scalper AI
File: trading/engine_registry.py

Per-account trading engine registry.

Responsibilities:
- Maintain isolated engine instances per account.
- Provide callbacks for AccountManager.
- Start and stop each account's engine independently.
- Require broker-position reconciliation before starting an engine.

The original trading engine is injected through engine_factory.
No strategy, lot sizing, trading thresholds, or entry rules are defined here.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
from dataclasses import dataclass, field
from typing import Any, Callable, Optional


logger = logging.getLogger(__name__)

EngineFactory = Callable[[str, dict[str, Any]], Any]
Callback = Callable[..., Any]


@dataclass
class EngineRecord:
    account_id: str
    engine: Any

    running: bool = False
    reconciled: bool = False
    last_error: Optional[str] = None

    lock: asyncio.Lock = field(
        default_factory=asyncio.Lock,
        repr=False
    )


class EngineRegistry:
    """
    Registry for independent trading engines.

    engine_factory(account_id, account_snapshot) must return the
    original engine instance assigned to that account.

    Required engine methods:
        start()
        stop()
        reconcile_positions(positions)

    These methods may be synchronous or asynchronous.

    If the original engine uses different method names or signatures,
    adapt it inside engine_factory or a wrapper class.

    An engine without reconcile_positions() cannot be started.
    This prevents trading before broker-position reconciliation.
    """

    def __init__(
        self,
        engine_factory: EngineFactory,
    ) -> None:
        if not callable(engine_factory):
            raise ValueError("engine_factory must be callable")

        self.engine_factory = engine_factory

        self._records: dict[str, EngineRecord] = {}
        self._registry_lock = asyncio.Lock()

    @staticmethod
    def _normalise_account_id(account_id: str) -> str:
        if account_id is None:
            raise ValueError("account_id is required")

        account_id = str(account_id).strip()

        if not account_id:
            raise ValueError("account_id cannot be empty")

        return account_id

    @staticmethod
    def _validate_snapshot(snapshot: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(snapshot, dict):
            raise TypeError("Account snapshot must be a dictionary")

        positions = snapshot.get("positions")

        if not isinstance(positions, list):
            raise ValueError(
                "Account snapshot must contain broker positions as a list"
            )

        return snapshot

    @staticmethod
    def _check_result(result: Any, operation: str) -> None:
        """
        Raise when an engine explicitly reports that an operation failed.

        None is accepted for synchronous/asynchronous methods that use
        exceptions rather than return values to report failures.
        """
        if result is False:
            raise RuntimeError(
                f"Engine refused to {operation}"
            )

        if isinstance(result, dict):
            if result.get("success") is False:
                raise RuntimeError(
                    result.get(
                        "error",
                        f"Engine failed to {operation}"
                    )
                )

            if result.get("accepted") is False:
                raise RuntimeError(
                    result.get(
                        "error",
                        f"Engine refused to {operation}"
                    )
                )

    async def _invoke(
        self,
        callback: Optional[Callback],
        *args: Any,
    ) -> Any:
        if callback is None:
            return None

        result = callback(*args)

        if inspect.isawaitable(result):
            return await result

        return result

    def _get_record(self, account_id: str) -> EngineRecord:
        account_id = self._normalise_account_id(account_id)

        record = self._records.get(account_id)

        if record is None:
            raise KeyError(
                f"No engine registered for account: {account_id}"
            )

        return record

    async def create_engine(
        self,
        account_id: str,
        account_snapshot: dict[str, Any],
    ) -> dict[str, Any]:
        account_id = self._normalise_account_id(account_id)
        account_snapshot = self._validate_snapshot(account_snapshot)

        snapshot_account_id = account_snapshot.get("account_id")

        if (
            snapshot_account_id is not None
            and str(snapshot_account_id).strip() != account_id
        ):
            raise ValueError(
                "Account snapshot belongs to a different account"
            )

        async with self._registry_lock:
            existing = self._records.get(account_id)

            if existing is not None:
                return {
                    "success": True,
                    "account_id": account_id,
                    "created": False,
                    "already_registered": True,
                }

            engine = await self._invoke(
                self.engine_factory,
                account_id,
                dict(account_snapshot),
            )

            if engine is None:
                raise RuntimeError(
                    "engine_factory returned no engine instance"
                )

            self._records[account_id] = EngineRecord(
                account_id=account_id,
                engine=engine,
            )

        return {
            "success": True,
            "account_id": account_id,
            "created": True,
        }

    async def reconcile_account(
        self,
        account_id: str,
        snapshot: dict[str, Any],
    ) -> dict[str, Any]:
        """
        Reconcile engine state against a current broker snapshot.

        Successful reconciliation is mandatory before engine startup.
        """
        account_id = self._normalise_account_id(account_id)
        snapshot = self._validate_snapshot(snapshot)

        snapshot_account_id = snapshot.get("account_id")

        if (
            snapshot_account_id is not None
            and str(snapshot_account_id).strip() != account_id
        ):
            raise ValueError(
                "Broker snapshot belongs to a different account"
            )

        record = self._get_record(account_id)

        async with record.lock:
            try:
                method = getattr(
                    record.engine,
                    "reconcile_positions",
                    None,
                )

                if not callable(method):
                    raise RuntimeError(
                        "Engine does not provide reconcile_positions(); "
                        "startup is blocked until reconciliation is supported"
                    )

                positions = snapshot["positions"]

                result = await self._invoke(
                    method,
                    positions,
                )

                self._check_result(
                    result,
                    "reconcile broker positions"
                )

                record.reconciled = True
                record.last_error = None

                return {
                    "success": True,
                    "account_id": record.account_id,
                    "positions_reconciled": True,
                    "positions_count": len(positions),
                }

            except Exception as exc:
                record.reconciled = False
                record.last_error = str(exc)

                logger.exception(
                    "Engine reconciliation failed for account %s",
                    record.account_id,
                )

                return {
                    "success": False,
                    "account_id": record.account_id,
                    "positions_reconciled": False,
                    "error": str(exc),
                }

    async def start_account(
        self,
        account_id: str,
        snapshot: dict[str, Any],
    ) -> dict[str, Any]:
        """
        Start one account engine.

        The supplied snapshot must be reconciled successfully before
        this method is called.
        """
        account_id = self._normalise_account_id(account_id)
        snapshot = self._validate_snapshot(snapshot)

        snapshot_account_id = snapshot.get("account_id")

        if (
            snapshot_account_id is not None
            and str(snapshot_account_id).strip() != account_id
        ):
            raise ValueError(
                "Account snapshot belongs to a different account"
            )

        record = self._get_record(account_id)

        async with record.lock:
            if record.running:
                return {
                    "success": True,
                    "account_id": record.account_id,
                    "running": True,
                    "already_running": True,
                }

            if not record.reconciled:
                return {
                    "success": False,
                    "account_id": record.account_id,
                    "running": False,
                    "error": (
                        "Engine has not successfully reconciled "
                        "broker positions"
                    ),
                }

            try:
                method = getattr(
                    record.engine,
                    "start",
                    None,
                )

                if not callable(method):
                    raise RuntimeError(
                        "Engine does not provide a start() method"
                    )

                result = await self._invoke(method)

                self._check_result(
                    result,
                    "start"
                )

                record.running = True
                record.last_error = None

                return {
                    "success": True,
                    "account_id": record.account_id,
                    "running": True,
                }

            except Exception as exc:
                record.running = False
                record.last_error = str(exc)

                logger.exception(
                    "Engine start failed for account %s",
                    record.account_id,
                )

                return {
                    "success": False,
                    "account_id": record.account_id,
                    "running": False,
                    "error": str(exc),
                }

    async def stop_account(
        self,
        account_id: str,
    ) -> dict[str, Any]:
        account_id = self._normalise_account_id(account_id)
        record = self._get_record(account_id)

        async with record.lock:
            if not record.running:
                return {
                    "success": True,
                    "account_id": record.account_id,
                    "running": False,
                    "already_stopped": True,
                }

            try:
                method = getattr(
                    record.engine,
                    "stop",
                    None,
                )

                if not callable(method):
                    raise RuntimeError(
                        "Engine does not provide a stop() method"
                    )

                result = await self._invoke(method)

                self._check_result(
                    result,
                    "stop"
                )

                record.running = False
                record.last_error = None

                return {
                    "success": True,
                    "account_id": record.account_id,
                    "running": False,
                }

            except Exception as exc:
                # Do not claim the engine stopped if the stop operation
                # failed or its result was rejected.
                record.last_error = str(exc)

                logger.exception(
                    "Engine stop failed for account %s",
                    record.account_id,
                )

                return {
                    "success": False,
                    "account_id": record.account_id,
                    "running": record.running,
                    "error": str(exc),
                }

    async def remove_account(
        self,
        account_id: str,
    ) -> dict[str, Any]:
        """
        Remove an engine only after it has stopped successfully.

        The per-engine lock is held throughout removal so another
        start operation cannot race with the removal.
        """
        account_id = self._normalise_account_id(account_id)
        record = self._get_record(account_id)

        async with record.lock:
            if record.running:
                try:
                    method = getattr(
                        record.engine,
                        "stop",
                        None,
                    )

                    if not callable(method):
                        raise RuntimeError(
                            "Cannot remove a running engine without stop()"
                        )

                    result = await self._invoke(method)

                    self._check_result(
                        result,
                        "stop before removal"
                    )

                    record.running = False

                except Exception as exc:
                    record.last_error = str(exc)

                    logger.exception(
                        "Could not stop engine before removal: %s",
                        account_id,
                    )

                    return {
                        "success": False,
                        "account_id": account_id,
                        "removed": False,
                        "running": record.running,
                        "error": str(exc),
                    }

            async with self._registry_lock:
                current = self._records.get(account_id)

                if current is not record:
                    return {
                        "success": False,
                        "account_id": account_id,
                        "removed": False,
                        "error": "Engine registry record changed during removal",
                    }

                self._records.pop(account_id, None)

        return {
            "success": True,
            "account_id": account_id,
            "removed": True,
        }

    def get_status(
        self,
        account_id: str,
    ) -> dict[str, Any]:
        record = self._get_record(account_id)

        return {
            "account_id": record.account_id,
            "running": record.running,
            "reconciled": record.reconciled,
            "last_error": record.last_error,
        }

    def get_all_statuses(self) -> list[dict[str, Any]]:
        return [
            self.get_status(account_id)
            for account_id in list(self._records.keys())
        ]

    # ------------------------------------------------------------------
    # AccountManager callback adapters
    # ------------------------------------------------------------------

    async def account_manager_reconcile_callback(
        self,
        account_id: str,
        snapshot: dict[str, Any],
    ) -> dict[str, Any]:
        """
        Create the account engine if needed, then reconcile it.
        """
        account_id = self._normalise_account_id(account_id)
        snapshot = self._validate_snapshot(snapshot)

        if account_id not in self._records:
            await self.create_engine(
                account_id,
                snapshot,
            )

        return await self.reconcile_account(
            account_id,
            snapshot,
        )

    async def account_manager_start_callback(
        self,
        account_id: str,
        snapshot: dict[str, Any],
    ) -> dict[str, Any]:
        """
        AccountManager start callback.

        Reconcile the current broker snapshot before engine startup.
        """
        account_id = self._normalise_account_id(account_id)
        snapshot = self._validate_snapshot(snapshot)

        if account_id not in self._records:
            await self.create_engine(
                account_id,
                snapshot,
            )

        reconciliation = await self.reconcile_account(
            account_id,
            snapshot,
        )

        if not reconciliation.get("success"):
            return reconciliation

        return await self.start_account(
            account_id,
            snapshot,
        )

    async def account_manager_stop_callback(
        self,
        account_id: str,
    ) -> dict[str, Any]:
        """
        AccountManager stop callback.
        """
        account_id = self._normalise_account_id(account_id)

        if account_id not in self._records:
            return {
                "success": True,
                "account_id": account_id,
                "running": False,
                "engine_not_registered": True,
            }

        return await self.stop_account(account_id)

    async def shutdown(self) -> dict[str, Any]:
        """
        Stop all registered engines independently.

        A failure for one account does not prevent attempts to stop
        the remaining accounts.
        """
        results = []

        for account_id in list(self._records.keys()):
            if account_id not in self._records:
                continue

            try:
                result = await self.stop_account(account_id)
                results.append(result)

            except Exception as exc:
                logger.exception(
                    "Unexpected shutdown error for account %s",
                    account_id,
                )

                results.append({
                    "success": False,
                    "account_id": account_id,
                    "error": str(exc),
                })

        return {
            "success": all(
                result.get("success", False)
                for result in results
            ),
            "accounts_processed": len(results),
            "results": results,
        }
