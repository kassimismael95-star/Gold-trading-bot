
"""
GOLD SCALPER AI
File: services/oracle-agent/worker_manager.py

One supervised terminal process handle per account.

Responsibilities:
    - Start one terminal process per account.
    - Prevent duplicate terminal processes.
    - Stop account terminal processes safely.
    - Report process status.
    - Provide thread-safe process snapshots.

This module does not execute trading orders.
"""

from __future__ import annotations

import logging
import math
import subprocess
import threading
import time

from typing import Optional


log = logging.getLogger("gold-agent.worker-manager")


class WorkerManager:
    def __init__(self, launcher):
        if launcher is None:
            raise ValueError("launcher is required")

        self.launcher = launcher

        self._lock = threading.RLock()

        # Account IDs are strings to preserve exact identity.
        self._processes: dict[str, subprocess.Popen] = {}

    # --------------------------------------------------------
    # VALIDATION
    # --------------------------------------------------------

    @staticmethod
    def _account_key(account_id):
        if account_id is None:
            raise ValueError("account_id is required")

        key = str(account_id).strip()

        if not key:
            raise ValueError("account_id cannot be blank")

        return key

    @staticmethod
    def _validate_timeout(timeout, name="timeout"):
        try:
            timeout = float(timeout)
        except (TypeError, ValueError, OverflowError):
            raise ValueError(f"{name} must be numeric")

        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError(
                f"{name} must be finite and positive"
            )

        return timeout

    @staticmethod
    def _is_running(process):
        return (
            process is not None
            and process.poll() is None
        )

    # --------------------------------------------------------
    # START WORKER
    # --------------------------------------------------------

    def start(
        self,
        account_id,
        profile_dir,
        config_path,
    ):
        key = self._account_key(account_id)

        if not profile_dir:
            raise ValueError("profile_dir is required")

        if not config_path:
            raise ValueError("config_path is required")

        with self._lock:
            existing = self._processes.get(key)

            if self._is_running(existing):
                return existing

            # Remove an exited process before replacing it.
            if existing is not None:
                self._processes.pop(key, None)

            process = self.launcher.launch(
                profile_dir,
                config_path,
            )

            if process is None:
                raise RuntimeError(
                    f"Launcher returned no process for account {key}"
                )

            if not callable(getattr(process, "poll", None)):
                raise RuntimeError(
                    "Launcher returned an invalid process handle"
                )

            if not callable(getattr(process, "terminate", None)):
                raise RuntimeError(
                    "Process handle does not support terminate()"
                )

            if not callable(getattr(process, "wait", None)):
                raise RuntimeError(
                    "Process handle does not support wait()"
                )

            # A process that exited immediately is not registered
            # as a healthy running worker.
            exit_code = process.poll()

            if exit_code is not None:
                raise RuntimeError(
                    f"Terminal process exited during startup "
                    f"for account {key}, exit code {exit_code}"
                )

            self._processes[key] = process

            log.info(
                "Terminal worker started for account %s (PID %s)",
                key,
                getattr(process, "pid", None),
            )

            return process

    # --------------------------------------------------------
    # STOP WORKER
    # --------------------------------------------------------

    def stop(
        self,
        account_id,
        timeout=20,
    ):
        key = self._account_key(account_id)

        timeout = self._validate_timeout(
            timeout,
            "timeout",
        )

        with self._lock:
            process = self._processes.get(key)

            if process is None:
                return {
                    "success": True,
                    "account_id": key,
                    "status": "NOT_RUNNING",
                }

            if not self._is_running(process):
                self._processes.pop(key, None)

                return {
                    "success": True,
                    "account_id": key,
                    "status": "ALREADY_EXITED",
                    "exit_code": process.poll(),
                }

            try:
                process.terminate()

            except ProcessLookupError:
                log.info(
                    "Terminal process already exited for account %s",
                    key,
                )

            except Exception:
                log.exception(
                    "Could not terminate terminal process for account %s",
                    key,
                )
                raise

        # Wait outside the registry lock so other accounts
        # can continue to be supervised.
        try:
            process.wait(timeout=timeout)

        except subprocess.TimeoutExpired:
            log.warning(
                "Terminal process did not stop in time; killing account %s",
                key,
            )

            process.kill()

            try:
                process.wait(timeout=5)

            except subprocess.TimeoutExpired as exc:
                raise RuntimeError(
                    f"Terminal process for account {key} "
                    "did not exit after kill"
                ) from exc

        except Exception:
            log.exception(
                "Error waiting for terminal process for account %s",
                key,
            )
            raise

        with self._lock:
            if self._processes.get(key) is process:
                self._processes.pop(key, None)

        exit_code = process.poll()

        log.info(
            "Terminal worker stopped for account %s (exit code %s)",
            key,
            exit_code,
        )

        return {
            "success": True,
            "account_id": key,
            "status": "STOPPED",
            "exit_code": exit_code,
        }

    # --------------------------------------------------------
    # WORKER STATUS
    # --------------------------------------------------------

    def status(self, account_id):
        key = self._account_key(account_id)

        with self._lock:
            process = self._processes.get(key)

            if process is None:
                return "STOPPED"

            if self._is_running(process):
                return "RUNNING"

            return "EXITED"

    # --------------------------------------------------------
    # PROCESS SNAPSHOT
    # --------------------------------------------------------

    def snapshot(self):
        with self._lock:
            result = {}

            for account_id, process in self._processes.items():
                result[account_id] = {
                    "pid": getattr(process, "pid", None),
                    "exit_code": process.poll(),
                    "status": (
                        "RUNNING"
                        if self._is_running(process)
                        else "EXITED"
                    ),
                }

            return result

    # --------------------------------------------------------
    # STOP ALL WORKERS
    # --------------------------------------------------------

    def stop_all(self, timeout=20):
        timeout = self._validate_timeout(timeout)

        with self._lock:
            account_ids = list(self._processes.keys())

        results = {}
        errors = {}

        for account_id in account_ids:
            try:
                results[account_id] = self.stop(
                    account_id,
                    timeout=timeout,
                )

            except Exception as exc:
                errors[account_id] = str(exc)

                log.exception(
                    "Failed to stop worker for account %s",
                    account_id,
                )

        return {
            "success": not errors,
            "results": results,
            "errors": errors,
        }
