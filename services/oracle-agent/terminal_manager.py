
"""
GOLD SCALPER AI
File: services/oracle-agent/terminal_manager.py

Per-account MT5 terminal process tracking.

Responsibilities:
    - Track one terminal process group per account.
    - Recover process tracking after Oracle agent restarts.
    - Detect existing MT5 terminal processes.
    - Prevent duplicate launches for an account.
    - Stop terminal process groups safely.
    - Persist process identifiers using account profile PID files.

Important:
    - Durable account assignments remain in the API database.
    - PID files are runtime recovery metadata, not the source
      of truth for account ownership.
    - This module does not execute trading orders.
"""

from __future__ import annotations

import logging
import math
import os
import signal
import subprocess
import tempfile
import threading
import time

from pathlib import Path


log = logging.getLogger("gold-agent.terminal-manager")


class ExternalProcess:
    """
    Process handle reconstructed from a persisted PID.

    Used when the original Oracle agent process has restarted.
    """

    def __init__(self, pid):
        self.pid = int(pid)

    def poll(self):
        return (
            None
            if TerminalManager.pid_alive(self.pid)
            else 1
        )

    def wait(self, timeout=None):
        timeout = (
            None
            if timeout is None
            else TerminalManager._validate_timeout(timeout)
        )

        started = time.monotonic()

        while self.poll() is None:
            if (
                timeout is not None
                and time.monotonic() - started >= timeout
            ):
                raise subprocess.TimeoutExpired(
                    cmd=f"terminal-process-{self.pid}",
                    timeout=timeout,
                )

            time.sleep(0.1)

        return 1


class TerminalManager:
    def __init__(self, launcher):
        if launcher is None:
            raise ValueError("launcher is required")

        self.launcher = launcher

        self._lock = threading.RLock()

        self._processes = {}
        self._pid_paths = {}

        # Separate account locks prevent one account's terminal
        # shutdown from blocking unrelated accounts.
        self._account_locks = {}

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
    def _validate_timeout(timeout):
        try:
            timeout = float(timeout)
        except (TypeError, ValueError, OverflowError):
            raise ValueError("timeout must be numeric")

        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError(
                "timeout must be finite and positive"
            )

        return timeout

    def _account_lock(self, account_id):
        with self._lock:
            lock = self._account_locks.get(account_id)

            if lock is None:
                lock = threading.RLock()
                self._account_locks[account_id] = lock

            return lock

    # --------------------------------------------------------
    # PROCESS INSPECTION
    # --------------------------------------------------------

    @staticmethod
    def _read_process_info(pid):
        """
        Return (process_group, command_line) for a Linux process.

        /proc/<pid>/stat contains a command name in parentheses.
        Parsing from the final ')' avoids errors when that name
        contains spaces or parentheses.
        """

        if pid <= 1:
            return None

        try:
            stat_text = Path(
                f"/proc/{pid}/stat"
            ).read_text()

            closing = stat_text.rfind(")")

            if closing < 0:
                return None

            fields = stat_text[closing + 1:].split()

            # Fields after the command name:
            # 0 = state
            # 1 = parent PID
            # 2 = process group ID
            if len(fields) < 3:
                return None

            process_group = int(fields[2])

            cmdline = Path(
                f"/proc/{pid}/cmdline"
            ).read_bytes().replace(
                b"\x00",
                b" ",
            ).lower()

            return process_group, cmdline

        except (
            OSError,
            ValueError,
            IndexError,
            PermissionError,
        ):
            return None

    @classmethod
    def _group_has_terminal(cls, process_group):
        if process_group <= 1:
            return False

        if not os.path.isdir("/proc"):
            return False

        try:
            entries = os.listdir("/proc")
        except OSError:
            return False

        for entry in entries:
            if not entry.isdigit():
                continue

            info = cls._read_process_info(int(entry))

            if info is None:
                continue

            group_id, cmdline = info

            if group_id != process_group:
                continue

            if (
                b"terminal64.exe" in cmdline
                or b"terminal.exe" in cmdline
            ):
                return True

        return False

    @classmethod
    def pid_alive(cls, pid):
        try:
            pid = int(pid)
        except (TypeError, ValueError, OverflowError):
            return False

        if pid <= 1:
            return False

        # On Linux, verify that the process group still contains
        # an MT5 terminal process.
        if os.path.isdir("/proc"):
            return cls._group_has_terminal(pid)

        # Fallback for systems without /proc.
        try:
            os.kill(pid, 0)
            return True

        except ProcessLookupError:
            return False

        except PermissionError:
            # The process exists but is not accessible.
            return True

        except OSError:
            return False

    # --------------------------------------------------------
    # PID FILE MANAGEMENT
    # --------------------------------------------------------

    @staticmethod
    def _pid_path(profile_dir):
        if not profile_dir:
            raise ValueError("profile_dir is required")

        profile = Path(profile_dir).expanduser().resolve()

        return profile / ".gold-agent.pid"

    @staticmethod
    def _read_pid_file(pid_path):
        try:
            raw = pid_path.read_text().strip()

            if not raw:
                return 0

            pid = int(raw)

            return pid if pid > 1 else 0

        except (
            OSError,
            ValueError,
            OverflowError,
        ):
            return 0

    @staticmethod
    def _write_pid_file(pid_path, pid):
        """
        Write PID metadata atomically.

        The temporary file is created in the same directory so
        os.replace() remains an atomic filesystem operation.
        """

        pid_path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        fd, temporary_path = tempfile.mkstemp(
            prefix=".gold-agent-pid-",
            dir=str(pid_path.parent),
            text=True,
        )

        try:
            os.fchmod(fd, 0o600)

            with os.fdopen(fd, "w") as handle:
                handle.write(f"{int(pid)}\n")
                handle.flush()
                os.fsync(handle.fileno())

            os.replace(
                temporary_path,
                pid_path,
            )

            try:
                os.chmod(pid_path, 0o600)
            except OSError:
                log.warning(
                    "Could not set PID file permissions: %s",
                    pid_path,
                )

        except Exception:
            try:
                os.unlink(temporary_path)
            except OSError:
                pass

            raise

    @staticmethod
    def _remove_pid_file(pid_path):
        if pid_path is None:
            return

        try:
            pid_path.unlink(missing_ok=True)

        except OSError:
            log.exception(
                "Could not remove terminal PID file: %s",
                pid_path,
            )
            raise

    # --------------------------------------------------------
    # BIND ACCOUNT PROFILE
    # --------------------------------------------------------

    def bind(self, account_id, profile_dir):
        key = self._account_key(account_id)
        pid_path = self._pid_path(profile_dir)

        with self._account_lock(key):
            with self._lock:
                self._pid_paths[key] = pid_path

        return pid_path

    # --------------------------------------------------------
    # RECOVER EXISTING PROCESS
    # --------------------------------------------------------

    def _recover_process(self, pid_path):
        pid = self._read_pid_file(pid_path)

        if pid <= 1:
            return None

        if self.pid_alive(pid):
            return ExternalProcess(pid)

        # The old process group no longer contains MT5.
        self._remove_pid_file(pid_path)

        return None

    # --------------------------------------------------------
    # START TERMINAL
    # --------------------------------------------------------

    def start(
        self,
        account_id,
        profile_dir,
        config_path,
    ):
        key = self._account_key(account_id)

        if not config_path:
            raise ValueError("config_path is required")

        pid_path = self._pid_path(profile_dir)

        with self._account_lock(key):
            with self._lock:
                existing = self._processes.get(key)

            if existing is not None and existing.poll() is None:
                return existing

            # Recover a terminal that survived an agent restart.
            recovered = self._recover_process(pid_path)

            if recovered is not None:
                with self._lock:
                    self._processes[key] = recovered
                    self._pid_paths[key] = pid_path

                log.info(
                    "Recovered existing terminal for account %s (PID %s)",
                    key,
                    recovered.pid,
                )

                return recovered

            # Launch only after confirming that no existing
            # terminal process group is associated with this PID file.
            process = self.launcher.launch(
                profile_dir,
                config_path,
            )

            if process is None:
                raise RuntimeError(
                    f"Terminal launcher returned no process for account {key}"
                )

            pid = getattr(process, "pid", None)

            try:
                pid = int(pid)
            except (TypeError, ValueError, OverflowError):
                raise RuntimeError(
                    "Terminal launcher returned an invalid PID"
                )

            if pid <= 1:
                raise RuntimeError(
                    "Terminal launcher returned an unsafe PID"
                )

            if not callable(getattr(process, "poll", None)):
                raise RuntimeError(
                    "Terminal launcher returned an invalid process handle"
                )

            if process.poll() is not None:
                raise RuntimeError(
                    f"Terminal launcher exited immediately for account {key}"
                )

            # This design expects the launcher to create a dedicated
            # process group whose ID is the launcher's PID.
            if os.name == "posix":
                try:
                    process_group = os.getpgid(pid)
                except OSError as exc:
                    raise RuntimeError(
                        "Cannot inspect terminal process group"
                    ) from exc

                if process_group != pid:
                    raise RuntimeError(
                        "Terminal launcher must start the process "
                        "in a dedicated session/process group "
                        "with start_new_session=True"
                    )

            try:
                self._write_pid_file(pid_path, pid)

            except Exception:
                log.exception(
                    "Could not persist terminal PID for account %s",
                    key,
                )

                # Do not leave an untracked terminal running.
                try:
                    process.terminate()
                    process.wait(timeout=5)
                except Exception:
                    try:
                        process.kill()
                    except Exception:
                        log.exception(
                            "Could not clean up untracked terminal process"
                        )

                raise

            with self._lock:
                self._processes[key] = process
                self._pid_paths[key] = pid_path

            log.info(
                "Started terminal for account %s (PID %s)",
                key,
                pid,
            )

            return process

    # --------------------------------------------------------
    # STOP TERMINAL
    # --------------------------------------------------------

    def stop(self, account_id, timeout=15):
        key = self._account_key(account_id)

        timeout = self._validate_timeout(timeout)

        with self._account_lock(key):
            with self._lock:
                process = self._processes.get(key)
                pid_path = self._pid_paths.get(key)

            if pid_path is None:
                if process is None:
                    return {
                        "success": True,
                        "account_id": key,
                        "status": "STOPPED",
                    }

            if pid_path is None and process is not None:
                raise RuntimeError(
                    "Cannot safely stop terminal without its profile PID path"
                )

            pid = (
                int(process.pid)
                if process is not None
                else self._read_pid_file(pid_path)
            )

            if pid <= 1:
                if pid_path is not None:
                    self._remove_pid_file(pid_path)

                with self._lock:
                    self._processes.pop(key, None)

                return {
                    "success": True,
                    "account_id": key,
                    "status": "NOT_RUNNING",
                }

            if not self.pid_alive(pid):
                if pid_path is not None:
                    self._remove_pid_file(pid_path)

                with self._lock:
                    self._processes.pop(key, None)

                return {
                    "success": True,
                    "account_id": key,
                    "status": "ALREADY_EXITED",
                }

            # Only terminate a process group after verifying that
            # it still contains an MT5 terminal process.
            if os.name == "posix":
                try:
                    if os.getpgid(pid) != pid:
                        raise RuntimeError(
                            "PID is not the terminal process-group leader"
                        )
                except ProcessLookupError:
                    pass

            try:
                if os.name == "posix":
                    os.killpg(pid, signal.SIGTERM)
                else:
                    os.kill(pid, signal.SIGTERM)

            except ProcessLookupError:
                pass

            except PermissionError as exc:
                raise RuntimeError(
                    f"Permission denied stopping terminal for account {key}"
                ) from exc

            deadline = time.monotonic() + timeout

            while (
                time.monotonic() < deadline
                and self.pid_alive(pid)
            ):
                time.sleep(0.25)

            if self.pid_alive(pid):
                log.warning(
                    "Terminal did not stop gracefully; forcing shutdown "
                    "for account %s",
                    key,
                )

                try:
                    if os.name == "posix":
                        os.killpg(pid, signal.SIGKILL)
                    else:
                        os.kill(pid, signal.SIGKILL)

                except ProcessLookupError:
                    pass

                except PermissionError as exc:
                    raise RuntimeError(
                        f"Permission denied killing terminal for account {key}"
                    ) from exc

                final_deadline = time.monotonic() + 5

                while (
                    time.monotonic() < final_deadline
                    and self.pid_alive(pid)
                ):
                    time.sleep(0.25)

            if self.pid_alive(pid):
                # Preserve PID metadata when shutdown is unconfirmed.
                raise RuntimeError(
                    f"Terminal process group for account {key} "
                    "is still running"
                )

            if process is not None and callable(
                getattr(process, "wait", None)
            ):
                try:
                    process.wait(timeout=2)
                except (
                    subprocess.TimeoutExpired,
                    ChildProcessError,
                ):
                    pass

            # Only clear persisted state after shutdown is verified.
            if pid_path is not None:
                self._remove_pid_file(pid_path)

            with self._lock:
                self._processes.pop(key, None)

            log.info(
                "Terminal stopped for account %s",
                key,
            )

            return {
                "success": True,
                "account_id": key,
                "status": "STOPPED",
            }

    # --------------------------------------------------------
    # TERMINAL STATUS
    # --------------------------------------------------------

    def status(self, account_id):
        key = self._account_key(account_id)

        with self._account_lock(key):
            with self._lock:
                process = self._processes.get(key)
                pid_path = self._pid_paths.get(key)

            if process is not None and process.poll() is None:
                return "RUNNING"

            if pid_path is None:
                return "STOPPED"

            recovered = self._recover_process(pid_path)

            if recovered is None:
                return "STOPPED"

            with self._lock:
                self._processes[key] = recovered

            return "RUNNING"
