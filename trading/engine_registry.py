"""
GOLD SCALPER AI
File: trading/engine_registry.py

PER-ACCOUNT TRADING ENGINE REGISTRY

Responsibilities:
- Maintain isolated engine instances per account.
- Provide callbacks for AccountManager.
- Start and stop each account's engine independently.
- Require successful broker-position reconciliation before startup.
- Verify that startup uses the same positions that were reconciled.
- Protect account lifecycle operations against concurrent changes.

The original trading engine is injected through engine_factory.

No strategy, lot sizing, trading thresholds, or entry rules
are defined or modified here.
"""

from __future__ import annotations

import asyncio
import copy
import inspect
import logging

from dataclasses import dataclass, field
from typing import Any, Callable, Optional


logger = logging.getLogger("gold_scalper.engine_registry")

EngineFactory = Callable[[str, dict[str, Any]], Any]
Callback = Callable[..., Any]


@dataclass
class EngineRecord:
    account_id: str
    engine: Any

    running: bool = False
    reconciled: bool = False
    reconciled_positions: Optional[list[dict[str, Any]]] = None

    last_error: Optional[str] = None

    lock: asyncio.Lock = field(
        default_factory=asyncio.Lock,
        repr=False,
    )


class EngineRegistry:
    """
    Registry for independent trading engines.

    engine_factory(account_id, account_snapshot) must return
    the original engine instance assigned to that account.

    Required engine methods:
        start()
        stop()
        reconcile_positions(positions)

    Methods may be synchronous or asynchronous.

    An engine without reconcile_positions() cannot be started.
    """

    def __init__(
        self,
        engine_factory: EngineFactory,
    ) -> None:

        if not callable(engine_factory):
            raise ValueError(
                "engine_factory must be callable"
            )

        self.engine_factory = engine_factory

        self._records: dict[str, EngineRecord] = {}

        self._registry_lock = asyncio.Lock()

        # Serializes creation attempts for the same account
        # without blocking creation or operations for other accounts.
        self._creation_locks: dict[str, asyncio.Lock] = {}

        self._shutdown = False

    # =========================================================
    # NORMALISATION AND VALIDATION
    # =========================================================

    @staticmethod
    def _normalise_account_id(
        account_id: str,
    ) -> str:

        if account_id is None:
            raise ValueError(
                "account_id is required"
            )

        account_id = str(account_id).strip()

        if not account_id:
            raise ValueError(
                "account_id cannot be empty"
            )

        return account_id

    @staticmethod
    def _validate_snapshot(
        snapshot: dict[str, Any],
    ) -> dict[str, Any]:

        if not isinstance(snapshot, dict):
            raise TypeError(
                "Account snapshot must be a dictionary"
            )

        positions = snapshot.get("positions")

        if not isinstance(positions, list):
            raise ValueError(
                "Account snapshot must contain broker positions as a list"
            )

        try:
            copied = copy.deepcopy(snapshot)

        except Exception as exc:
            raise ValueError(
                "Account snapshot could not be copied safely"
            ) from exc

        return copied

    @staticmethod
    def _validate_snapshot_account(
        account_id: str,
        snapshot: dict[str, Any],
    ) -> None:

        snapshot_account_id = snapshot.get("account_id")

        if snapshot_account_id is None:
            return

        if str(snapshot_account_id).strip() != account_id:
            raise ValueError(
                "Account snapshot belongs to a different account"
            )

    @staticmethod
    def _check_result(
        result: Any,
        operation: str,
    ) -> None:
        """
        Reject explicit failure responses.

        None is accepted for engines that report failures
        through exceptions.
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
                        f"Engine failed to {operation}",
                    )
                )

            if result.get("accepted") is False:
                raise RuntimeError(
                    result.get(
                        "error",
                        f"Engine refused to {operation}",
                    )
                )

    @staticmethod
    async def _invoke(
        callback: Optional[Callback],
        *args: Any,
    ) -> Any:

        if callback is None:
            return None

        result = callback(*args)

        if inspect.isawaitable(result):
            return await result

        return result

    async def _get_record(
        self,
        account_id: str,
    ) -> EngineRecord:

        account_id = self._normalise_account_id(
            account_id
        )

        async with self._registry_lock:

            record = self._records.get(account_id)

            if record is None:
                raise KeyError(
                    f"No engine registered for account: {account_id}"
                )

            return record

    @staticmethod
    def _invalidate_reconciliation(
        record: EngineRecord,
    ) -> None:

        record.reconciled = False
        record.reconciled_positions = None

    @staticmethod
    def _status_from_record(
        record: EngineRecord,
    ) -> dict[str, Any]:

        return {
            "account_id": record.account_id,
            "running": record.running,
            "reconciled": record.reconciled,
            "last_error": record.last_error,
        }

    # =========================================================
    # ENGINE CREATION
    # =========================================================

    async def create_engine(
        self,
        account_id: str,
        account_snapshot: dict[str, Any],
    ) -> dict[str, Any]:

        account_id = self._normalise_account_id(
            account_id
        )

        snapshot = self._validate_snapshot(
            account_snapshot
        )

        self._validate_snapshot_account(
            account_id,
            snapshot,
        )

        # Obtain a per-account creation lock.
        # The global lock is held only while accessing the lock map.
        async with self._registry_lock:

            if self._shutdown:
                raise RuntimeError(
                    "Engine registry has been shut down"
                )

            creation_lock = self._creation_locks.get(
                account_id
            )

            if creation_lock is None:
                creation_lock = asyncio.Lock()

                self._creation_locks[account_id] = (
                    creation_lock
                )

        async with creation_lock:

            async with self._registry_lock:

                if self._shutdown:
                    raise RuntimeError(
                        "Engine registry has been shut down"
                    )

                existing = self._records.get(account_id)

                if existing is not None:
                    return {
                        "success": True,
                        "account_id": account_id,
                        "created": False,
                        "already_registered": True,
                    }

            # Never hold the global registry lock while invoking
            # user-supplied engine_factory code.
            engine = await self._invoke(
                self.engine_factory,
                account_id,
                copy.deepcopy(snapshot),
            )

            if engine is None:
                raise RuntimeError(
                    "engine_factory returned no engine instance"
                )

            record = EngineRecord(
                account_id=account_id,
                engine=engine,
            )

            async with self._registry_lock:

                if self._shutdown:
                    # The registry closed while the factory was running.
                    # Attempt to stop the newly created engine rather
                    # than leaving an unmanaged instance behind.
                    shutdown_during_creation = True

                else:
                    shutdown_during_creation = False

                    existing = self._records.get(account_id)

                    if existing is not None:
                        # Defensive protection against unexpected
                        # duplicate registration.
                        return {
                            "success": True,
                            "account_id": account_id,
                            "created": False,
                            "already_registered": True,
                        }

                    self._records[account_id] = record

            if shutdown_during_creation:

                stop_method = getattr(
                    engine,
                    "stop",
                    None,
                )

                if callable(stop_method):

                    try:
                        stop_result = await self._invoke(
                            stop_method
                        )

                        self._check_result(
                            stop_result,
                            "stop engine created during shutdown",
                        )

                    except Exception:
                        logger.exception(
                            "Could not stop engine created during shutdown "
                            "for account %s",
                            account_id,
                        )

                raise RuntimeError(
                    "Engine registry shut down during engine creation"
                )

        logger.info(
            "Trading engine registered for account %s",
            account_id,
        )

        return {
            "success": True,
            "account_id": account_id,
            "created": True,
        }

    # =========================================================
    # BROKER POSITION RECONCILIATION
    # =========================================================

    async def reconcile_account(
        self,
        account_id: str,
        snapshot: dict[str, Any],
    ) -> dict[str, Any]:
        """
        Reconcile the engine against broker-confirmed positions.

        Startup remains blocked if reconciliation fails.

        The exact reconciled position snapshot is saved. Startup
        must receive the same positions before it can proceed.
        """

        account_id = self._normalise_account_id(
            account_id
        )

        snapshot = self._validate_snapshot(snapshot)

        self._validate_snapshot_account(
            account_id,
            snapshot,
        )

        record = await self._get_record(account_id)

        async with record.lock:

            if record.running:
                return {
                    "success": False,
                    "account_id": account_id,
                    "positions_reconciled": False,
                    "error": (
                        "Cannot reconcile a running engine; "
                        "stop it before reconciliation"
                    ),
                }

            self._invalidate_reconciliation(record)

            try:
                method = getattr(
                    record.engine,
                    "reconcile_positions",
                    None,
                )

                if not callable(method):
                    raise RuntimeError(
                        "Engine does not provide reconcile_positions(); "
                        "startup is blocked"
                    )

                positions = copy.deepcopy(
                    snapshot["positions"]
                )

                result = await self._invoke(
                    method,
                    positions,
                )

                self._check_result(
                    result,
                    "reconcile broker positions",
                )

                # Store only after the engine confirms success.
                record.reconciled_positions = copy.deepcopy(
                    positions
                )

                record.reconciled = True
                record.last_error = None

                logger.info(
                    "Broker positions reconciled for account %s",
                    account_id,
                )

                return {
                    "success": True,
                    "account_id": account_id,
                    "positions_reconciled": True,
                    "positions_count": len(positions),
                }

            except Exception as exc:

                self._invalidate_reconciliation(record)

                record.last_error = str(exc)

                logger.exception(
                    "Engine reconciliation failed for account %s",
                    account_id,
                )

                return {
                    "success": False,
                    "account_id": account_id,
                    "positions_reconciled": False,
                    "error": str(exc),
                }

    # =========================================================
    # ENGINE STARTUP
    # =========================================================

    async def start_account(
        self,
        account_id: str,
        snapshot: dict[str, Any],
    ) -> dict[str, Any]:
        """
        Start one account engine.

        Successful broker-position reconciliation is mandatory.

        The supplied startup positions must match the positions
        that were successfully reconciled.
        """

        account_id = self._normalise_account_id(
            account_id
        )

        snapshot = self._validate_snapshot(
            snapshot
        )

        self._validate_snapshot_account(
            account_id,
            snapshot,
        )

        record = await self._get_record(account_id)

        async with record.lock:

            if record.running:
                return {
                    "success": True,
                    "account_id": account_id,
                    "running": True,
                    "already_running": True,
                }

            if not record.reconciled:
                return {
                    "success": False,
                    "account_id": account_id,
                    "running": False,
                    "error": (
                        "Engine has not successfully reconciled "
                        "broker positions"
                    ),
                }

            if (
                record.reconciled_positions
                != snapshot["positions"]
            ):

                self._invalidate_reconciliation(record)

                record.last_error = (
                    "Startup positions differ from the "
                    "successfully reconciled broker positions"
                )

                return {
                    "success": False,
                    "account_id": account_id,
                    "running": False,
                    "error": record.last_error,
                }

            method = getattr(
                record.engine,
                "start",
                None,
            )

            if not callable(method):
                record.last_error = (
                    "Engine does not provide a start() method"
                )

                return {
                    "success": False,
                    "account_id": account_id,
                    "running": False,
                    "error": record.last_error,
                }

            try:
                result = await self._invoke(method)

                self._check_result(
                    result,
                    "start",
                )

                record.running = True
                record.last_error = None

                logger.info(
                    "Trading engine started for account %s",
                    account_id,
                )

                return {
                    "success": True,
                    "account_id": account_id,
                    "running": True,
                }

            except Exception as exc:

                record.last_error = str(exc)

                logger.exception(
                    "Engine start failed for account %s",
                    account_id,
                )

                # Startup may have partially succeeded before
                # raising. Attempt a safe rollback.
                stop_method = getattr(
                    record.engine,
                    "stop",
                    None,
                )

                if callable(stop_method):

                    try:
                        stop_result = await self._invoke(
                            stop_method
                        )

                        self._check_result(
                            stop_result,
                            "rollback failed startup",
                        )

                        # A successful rollback confirms stopped state.
                        record.running = False

                        # Require fresh broker reconciliation before retry.
                        self._invalidate_reconciliation(record)

                    except Exception as stop_exc:

                        # Actual engine state is uncertain.
                        # Keep it marked as running to prevent
                        # duplicate startup or unsafe removal.
                        record.running = True

                        record.last_error = (
                            f"Startup failed: {exc}; "
                            f"rollback failed: {stop_exc}"
                        )

                        logger.exception(
                            "Engine startup rollback failed "
                            "for account %s",
                            account_id,
                        )

                else:
                    # No stop method means the engine state cannot
                    # safely be assumed to be stopped.
                    record.running = True

                    record.last_error = (
                        "Startup failed and no stop() method exists: "
                        f"{exc}"
                    )

                return {
                    "success": False,
                    "account_id": account_id,
                    "running": record.running,
                    "error": record.last_error,
                }

    # =========================================================
    # ENGINE STOP
    # =========================================================

    async def stop_account(
        self,
        account_id: str,
    ) -> dict[str, Any]:

        account_id = self._normalise_account_id(
            account_id
        )

        record = await self._get_record(account_id)

        async with record.lock:

            if not record.running:
                return {
                    "success": True,
                    "account_id": account_id,
                    "running": False,
                    "already_stopped": True,
                }

            method = getattr(
                record.engine,
                "stop",
                None,
            )

            if not callable(method):
                record.last_error = (
                    "Engine does not provide a stop() method"
                )

                return {
                    "success": False,
                    "account_id": account_id,
                    "running": True,
                    "error": record.last_error,
                }

            try:
                result = await self._invoke(method)

                self._check_result(
                    result,
                    "stop",
                )

                record.running = False
                record.last_error = None

                # A new startup must reconcile again.
                self._invalidate_reconciliation(record)

                logger.info(
                    "Trading engine stopped for account %s",
                    account_id,
                )

                return {
                    "success": True,
                    "account_id": account_id,
                    "running": False,
                }

            except Exception as exc:

                # Do not claim the engine stopped when its
                # stop operation failed.
                record.running = True
                record.last_error = str(exc)

                logger.exception(
                    "Engine stop failed for account %s",
                    account_id,
                )

                return {
                    "success": False,
                    "account_id": account_id,
                    "running": True,
                    "error": str(exc),
                }

    # =========================================================
    # ACCOUNT REMOVAL
    # =========================================================

    async def remove_account(
        self,
        account_id: str,
    ) -> dict[str, Any]:
        """
        Remove an engine only after it has stopped successfully.

        The record lock is held until registry removal completes,
        preventing another lifecycle operation from using the
        engine while it is being removed.
        """

        account_id = self._normalise_account_id(
            account_id
        )

        try:
            record = await self._get_record(account_id)

        except KeyError:
            return {
                "success": True,
                "account_id": account_id,
                "removed": False,
                "already_removed": True,
            }

        async with record.lock:

            if record.running:

                method = getattr(
                    record.engine,
                    "stop",
                    None,
                )

                if not callable(method):
                    return {
                        "success": False,
                        "account_id": account_id,
                        "removed": False,
                        "running": True,
                        "error": (
                            "Cannot remove a running engine "
                            "without stop()"
                        ),
                    }

                try:
                    result = await self._invoke(method)

                    self._check_result(
                        result,
                        "stop before removal",
                    )

                    record.running = False
                    self._invalidate_reconciliation(record)

                except Exception as exc:

                    record.running = True
                    record.last_error = str(exc)

                    logger.exception(
                        "Could not stop engine before removal: %s",
                        account_id,
                    )

                    return {
                        "success": False,
                        "account_id": account_id,
                        "removed": False,
                        "running": True,
                        "error": str(exc),
                    }

            async with self._registry_lock:

                current = self._records.get(account_id)

                if current is not record:
                    return {
                        "success": False,
                        "account_id": account_id,
                        "removed": False,
                        "error": (
                            "Engine registry record changed "
                            "during removal"
                        ),
                    }

                self._records.pop(account_id, None)

        logger.info(
            "Trading engine removed for account %s",
            account_id,
        )

        return {
            "success": True,
            "account_id": account_id,
            "removed": True,
        }

    # =========================================================
    # STATUS
    # =========================================================

    def get_status(
        self,
        account_id: str,
    ) -> dict[str, Any]:

        account_id = self._normalise_account_id(
            account_id
        )

        # Dictionary lookup is atomic in the event loop.
        # This synchronous method intentionally does not acquire
        # an asyncio lock, preserving compatibility with callers
        # that expect an ordinary status dictionary.
        record = self._records.get(account_id)

        if record is None:
            raise KeyError(
                f"No engine registered for account: {account_id}"
            )

        return self._status_from_record(record)

    def get_all_statuses(self) -> list[dict[str, Any]]:

        records = list(
            self._records.values()
        )

        return [
            self._status_from_record(record)
            for record in records
        ]

    # =========================================================
    # ACCOUNT MANAGER CALLBACKS
    # =========================================================

    async def account_manager_reconcile_callback(
        self,
        account_id: str,
        snapshot: dict[str, Any],
    ) -> dict[str, Any]:
        """
        AccountManager callback.

        Create the account engine if necessary, then reconcile
        the current broker-confirmed positions.

        Failed reconciliation raises an exception so the
        AccountManager cannot continue with startup.
        """

        account_id = self._normalise_account_id(
            account_id
        )

        snapshot = self._validate_snapshot(snapshot)

        self._validate_snapshot_account(
            account_id,
            snapshot,
        )

        await self.create_engine(
            account_id,
            snapshot,
        )

        result = await self.reconcile_account(
            account_id,
            snapshot,
        )

        if not result.get("success"):
            raise RuntimeError(
                result.get(
                    "error",
                    "Broker-position reconciliation failed",
                )
            )

        return result

    async def account_manager_start_callback(
        self,
        account_id: str,
        snapshot: dict[str, Any],
    ) -> dict[str, Any]:
        """
        AccountManager startup callback.

        AccountManager should invoke the reconciliation callback
        before this callback.
        """

        account_id = self._normalise_account_id(
            account_id
        )

        snapshot = self._validate_snapshot(snapshot)

        self._validate_snapshot_account(
            account_id,
            snapshot,
        )

        result = await self.start_account(
            account_id,
            snapshot,
        )

        if not result.get("success"):
            raise RuntimeError(
                result.get(
                    "error",
                    "Trading engine startup failed",
                )
            )

        return result

    async def account_manager_stop_callback(
        self,
        account_id: str,
    ) -> dict[str, Any]:
        """
        AccountManager stop callback.
        """

        account_id = self._normalise_account_id(
            account_id
        )

        try:
            record = await self._get_record(account_id)

        except KeyError:
            return {
                "success": True,
                "account_id": account_id,
                "running": False,
                "engine_not_registered": True,
            }

        # Use the normal stop path so that its lock and
        # failure handling remain authoritative.
        result = await self.stop_account(
            record.account_id
        )

        if not result.get("success"):
            raise RuntimeError(
                result.get(
                    "error",
                    "Trading engine stop failed",
                )
            )

        return result

    # =========================================================
    # SHUTDOWN
    # =========================================================

    async def shutdown(self) -> dict[str, Any]:
        """
        Attempt to stop every registered engine independently.

        One account's failure does not prevent attempts to stop
        the remaining account engines.

        Failed engines remain registered so their state is not
        silently discarded.
        """

        async with self._registry_lock:

            self._shutdown = True

            account_ids = list(
                self._records.keys()
            )

        results = []

        for account_id in account_ids:

            async with self._registry_lock:

                exists = (
                    account_id in self._records
                )

            if not exists:
                continue

            try:
                result = await self.stop_account(
                    account_id
                )

                results.append(result)

            except Exception as exc:

                logger.exception(
                    "Unexpected shutdown error for account %s",
                    account_id,
                )

                results.append({
                    "success": False,
                    "account_id": account_id,
                    "running": True,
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
