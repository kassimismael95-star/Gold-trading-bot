
"""Process supervision primitives.

A terminal restart must be preceded by successful broker-position
reconciliation. This module does not place or modify trades.
"""

import math
import os
import threading


class ProcessSupervisor:
    def __init__(self, terminal_manager, reconcile):
        if terminal_manager is None:
            raise ValueError("terminal_manager_required")

        if not callable(reconcile):
            raise TypeError("reconcile_callback_required")

        self.terminals = terminal_manager
        self.reconcile = reconcile
        self._locks = {}
        self._locks_guard = threading.Lock()

    @staticmethod
    def _validate_account_id(account_id):
        if isinstance(account_id, bool):
            raise ValueError("invalid_account_id")

        try:
            numeric = float(account_id)
            integer = int(numeric)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("invalid_account_id") from exc

        if (
            not math.isfinite(numeric)
            or numeric <= 0
            or numeric != integer
        ):
            raise ValueError("invalid_account_id")

        return str(integer)

    @staticmethod
    def _validate_path(value, name):
        if not isinstance(value, (str, os.PathLike)):
            raise ValueError(f"invalid_{name}")

        path = os.fspath(value)

        if not path or not path.strip():
            raise ValueError(f"invalid_{name}")

        return os.path.abspath(path)

    def _account_lock(self, account_id):
        with self._locks_guard:
            lock = self._locks.get(account_id)

            if lock is None:
                lock = threading.RLock()
                self._locks[account_id] = lock

            return lock

    @staticmethod
    def _status_value(status):
        if hasattr(status, "value"):
            status = status.value

        if isinstance(status, str):
            return status.strip().upper()

        return status

    @staticmethod
    def _reconciliation_succeeded(result):
        """Accept only an explicit successful reconciliation result."""
        if result is True:
            return True

        if isinstance(result, dict):
            success = result.get("success")
            reconciled = result.get("reconciled")

            if success is True or reconciled is True:
                return True

            status = result.get("status")

            if isinstance(status, str):
                return status.strip().upper() in {
                    "SUCCESS",
                    "SUCCEEDED",
                    "RECONCILED",
                    "COMPLETE",
                    "COMPLETED",
                }

        if isinstance(result, str):
            return result.strip().upper() in {
                "SUCCESS",
                "SUCCEEDED",
                "RECONCILED",
                "COMPLETE",
                "COMPLETED",
            }

        return False

    def ensure_running(
        self,
        account_id,
        profile_dir,
        config_path,
    ):
        account_id = self._validate_account_id(account_id)
        profile_dir = self._validate_path(
            profile_dir,
            "profile_dir",
        )
        config_path = self._validate_path(
            config_path,
            "config_path",
        )

        lock = self._account_lock(account_id)

        with lock:
            status = self._status_value(
                self.terminals.status(account_id)
            )

            if status == "RUNNING":
                return False

            if status not in {
                "STOPPED",
                "NOT_RUNNING",
                "NOT_FOUND",
                None,
            }:
                raise RuntimeError(
                    "terminal_status_not_safe_to_restart"
                )

            # Reconcile first. If reconciliation fails or returns
            # an unconfirmed result, do not start the terminal.
            result = self.reconcile(account_id)

            if not self._reconciliation_succeeded(result):
                raise RuntimeError(
                    "broker_position_reconciliation_failed"
                )

            self.terminals.start(
                account_id,
                profile_dir,
                config_path,
            )

            final_status = self._status_value(
                self.terminals.status(account_id)
            )

            if final_status != "RUNNING":
                raise RuntimeError(
                    "terminal_start_not_confirmed"
                )

            return True
