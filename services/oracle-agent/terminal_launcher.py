
"""
GOLD SCALPER AI
File: services/oracle-agent/terminal_launcher.py

Create and launch an isolated portable MT5 terminal for each
customer account.

Responsibilities:
    - Validate the MT5 installation.
    - Prepare a private terminal copy for each account.
    - Build safe command arguments without shell interpolation.
    - Launch MT5 in a dedicated process session.
    - Verify MT5 startup, including Wine child processes.
"""

from __future__ import annotations

import logging
import math
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time

from pathlib import Path


log = logging.getLogger("gold-agent.terminal-launcher")


class TerminalLauncher:

    def __init__(self, install_root, command_prefix=""):
        if not install_root:
            raise ValueError("MT5_INSTALL_DIR is required")

        self.install_root = (
            Path(install_root)
            .expanduser()
            .resolve()
        )

        if not self.install_root.is_dir():
            raise FileNotFoundError(
                "MT5_INSTALL_DIR_must_be_an_existing_directory"
            )

        binary = self.install_root / "terminal64.exe"

        if not binary.is_file():
            raise FileNotFoundError(
                "MT5_INSTALL_DIR_must_contain_verified_terminal64.exe"
            )

        if isinstance(command_prefix, str):
            try:
                self.command_prefix = shlex.split(command_prefix)
            except ValueError as exc:
                raise ValueError(
                    "invalid_MT5_LAUNCH_COMMAND"
                ) from exc

        elif command_prefix is None:
            self.command_prefix = []

        elif isinstance(command_prefix, (list, tuple)):
            self.command_prefix = list(command_prefix)

        else:
            raise ValueError("invalid_MT5_LAUNCH_COMMAND")

        if any(
            not isinstance(part, str) or not part.strip()
            for part in self.command_prefix
        ):
            raise ValueError("invalid_MT5_LAUNCH_COMMAND")

        if sys.platform.startswith("linux"):
            if not self.command_prefix:
                raise RuntimeError(
                    "MT5_LAUNCH_COMMAND_required_on_Linux"
                )

        if self.command_prefix:
            executable = self.command_prefix[0]

            if (
                shutil.which(executable) is None
                and not Path(executable).expanduser().is_file()
            ):
                raise FileNotFoundError(
                    "MT5_LAUNCH_COMMAND_wrapper_not_found"
                )

    # --------------------------------------------------------
    # PATH VALIDATION
    # --------------------------------------------------------

    @staticmethod
    def _inside(parent, child):
        try:
            Path(child).resolve().relative_to(
                Path(parent).resolve()
            )
            return True

        except (ValueError, OSError, RuntimeError):
            return False

    # --------------------------------------------------------
    # PROCESS INSPECTION
    # --------------------------------------------------------

    @staticmethod
    def _terminal_in_process_group(process_group):
        """
        Detect an MT5 terminal process inside a Linux process group.

        This supports Wine configurations where the Wine launcher
        exits while terminal64.exe continues running.
        """

        if process_group <= 1:
            return False

        if not Path("/proc").is_dir():
            return False

        try:
            entries = os.listdir("/proc")
        except OSError:
            return False

        for entry in entries:
            if not entry.isdigit():
                continue

            pid = int(entry)

            try:
                stat_text = Path(
                    f"/proc/{pid}/stat"
                ).read_text()

                closing = stat_text.rfind(")")

                if closing < 0:
                    continue

                fields = stat_text[closing + 1:].split()

                if len(fields) < 3:
                    continue

                group_id = int(fields[2])

                if group_id != process_group:
                    continue

                command = Path(
                    f"/proc/{pid}/cmdline"
                ).read_bytes().replace(
                    b"\x00",
                    b" ",
                ).lower()

                if (
                    b"terminal64.exe" in command
                    or b"terminal.exe" in command
                ):
                    return True

            except (
                OSError,
                ValueError,
                IndexError,
                PermissionError,
            ):
                continue

        return False

    # --------------------------------------------------------
    # PREPARE ISOLATED TERMINAL
    # --------------------------------------------------------

    def prepare(self, account_workspace):
        """
        Create one private portable MT5 installation per account.

        Existing installations are reused. Incomplete copies are
        not automatically deleted because they may belong to
        running terminal processes.
        """

        if not account_workspace:
            raise ValueError("account_workspace is required")

        workspace = (
            Path(account_workspace)
            .expanduser()
            .resolve()
        )

        workspace.mkdir(
            parents=True,
            exist_ok=True,
            mode=0o700,
        )

        try:
            os.chmod(workspace, 0o700)
        except OSError:
            log.warning(
                "Could not restrict workspace permissions: %s",
                workspace,
            )

        instance = workspace / "terminal"

        if not self._inside(workspace, instance):
            raise ValueError("terminal_instance_path_escape")

        if instance.exists():
            if not instance.is_dir():
                raise RuntimeError(
                    "account_terminal_path_exists_and_is_not_a_directory"
                )

            existing_binary = instance / "terminal64.exe"

            if not existing_binary.is_file():
                raise RuntimeError(
                    "incomplete_account_terminal_copy_requires_manual_repair"
                )

            return instance

        staging = Path(
            tempfile.mkdtemp(
                prefix=".terminal-install-",
                dir=str(workspace),
            )
        )

        try:
            staged_instance = staging / "terminal"

            shutil.copytree(
                self.install_root,
                staged_instance,
                symlinks=False,
            )

            staged_binary = staged_instance / "terminal64.exe"

            if not staged_binary.is_file():
                raise RuntimeError(
                    "account_terminal_copy_failed"
                )

            if instance.exists():
                raise RuntimeError(
                    "account_terminal_directory_created_concurrently"
                )

            os.replace(
                staged_instance,
                instance,
            )

            try:
                os.chmod(instance, 0o700)
            except OSError:
                log.warning(
                    "Could not restrict terminal directory permissions"
                )

            return instance

        finally:
            shutil.rmtree(
                staging,
                ignore_errors=True,
            )

    # --------------------------------------------------------
    # BUILD START COMMAND
    # --------------------------------------------------------

    def build_command(self, profile_dir, config_path):
        """
        Build a command argument list without shell interpolation.
        """

        if not profile_dir or not config_path:
            raise ValueError(
                "profile_dir_and_config_path_are_required"
            )

        root = (
            Path(profile_dir)
            .expanduser()
            .resolve()
        )

        binary = root / "terminal64.exe"

        config = (
            Path(config_path)
            .expanduser()
            .resolve()
        )

        if not root.is_dir():
            raise FileNotFoundError(
                "isolated_terminal_directory_missing"
            )

        if not binary.is_file():
            raise FileNotFoundError(
                "isolated_terminal_binary_missing"
            )

        if not self._inside(root, config):
            raise ValueError(
                "terminal_config_must_be_inside_account_instance"
            )

        if not config.is_file():
            raise FileNotFoundError(
                "terminal_startup_config_missing"
            )

        return self.command_prefix + [
            str(binary),
            "/portable",
            f"/config:{config}",
        ]

    # --------------------------------------------------------
    # STARTUP VERIFICATION
    # --------------------------------------------------------

    def _startup_grace(self):
        raw = os.environ.get(
            "MT5_STARTUP_GRACE_SECONDS",
            "4",
        )

        try:
            seconds = float(raw)
        except (TypeError, ValueError, OverflowError):
            seconds = 4.0

        if not math.isfinite(seconds):
            seconds = 4.0

        return min(max(seconds, 0.5), 30.0)

    def _startup_confirmed(self, process):
        """
        Confirm the terminal is running.

        On Linux, the Wine wrapper may exit while its MT5 child
        remains in the same process group.
        """

        if process.poll() is None:
            return True

        if sys.platform.startswith("linux"):
            return self._terminal_in_process_group(
                process.pid
            )

        return False

    # --------------------------------------------------------
    # PROCESS CLEANUP
    # --------------------------------------------------------

    @staticmethod
    def _terminate_process_group(process):
        """
        Attempt to clean up the process group after failed startup.
        """

        pid = getattr(process, "pid", None)

        if not isinstance(pid, int) or pid <= 1:
            return

        if os.name == "posix":
            try:
                os.killpg(pid, subprocess.signal.SIGTERM)
            except (ProcessLookupError, PermissionError, OSError):
                pass

            deadline = time.monotonic() + 3

            while time.monotonic() < deadline:
                if not TerminalLauncher._terminal_in_process_group(pid):
                    break
                time.sleep(0.2)

            if TerminalLauncher._terminal_in_process_group(pid):
                try:
                    os.killpg(pid, subprocess.signal.SIGKILL)
                except (ProcessLookupError, PermissionError, OSError):
                    pass

        else:
            try:
                process.terminate()
            except OSError:
                pass

        try:
            process.wait(timeout=2)
        except Exception:
            pass

    # --------------------------------------------------------
    # LAUNCH
    # --------------------------------------------------------

    def launch(self, profile_dir, config_path):
        """
        Start MT5 in its own process session.

        The startup configuration may contain broker credentials.
        The caller must protect and remove that configuration file
        after MT5 has consumed it.
        """

        root = (
            Path(profile_dir)
            .expanduser()
            .resolve()
        )

        command = self.build_command(
            root,
            config_path,
        )

        try:
            process = subprocess.Popen(
                command,
                cwd=str(root),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                start_new_session=True,
            )

        except OSError as exc:
            raise RuntimeError(
                "MT5_terminal_process_start_failed"
            ) from exc

        startup_grace = self._startup_grace()

        deadline = (
            time.monotonic() + startup_grace
        )

        while time.monotonic() < deadline:
            if self._startup_confirmed(process):
                time.sleep(0.2)

                if self._startup_confirmed(process):
                    log.info(
                        "MT5 terminal startup confirmed (PID %s)",
                        process.pid,
                    )
                    return process

            time.sleep(0.2)

        if self._startup_confirmed(process):
            return process

        self._terminate_process_group(process)

        raise RuntimeError(
            "MT5_terminal_exited_during_startup_check_private_logs"
        )
