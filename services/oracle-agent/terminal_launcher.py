
"""Create and launch an isolated MT5 terminal for each customer account."""

import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path


class TerminalLauncher:
    def __init__(self, install_root, command_prefix=""):
        self.install_root = Path(install_root).expanduser().resolve()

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
            self.command_prefix = shlex.split(command_prefix)
        elif command_prefix is None:
            self.command_prefix = []
        else:
            self.command_prefix = list(command_prefix)

        if any(
            not isinstance(part, str) or not part.strip()
            for part in self.command_prefix
        ):
            raise ValueError("invalid_MT5_LAUNCH_COMMAND")

        if sys.platform.startswith("linux") and not self.command_prefix:
            raise RuntimeError(
                "MT5_LAUNCH_COMMAND_required_on_Linux_for_example_wine"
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

    @staticmethod
    def _inside(parent, child):
        """Return True only when child resolves inside parent."""
        try:
            Path(child).resolve().relative_to(Path(parent).resolve())
            return True
        except (ValueError, OSError, RuntimeError):
            return False

    def prepare(self, account_workspace):
        """Create one private portable MT5 installation per account.

        Existing installations are reused. An incomplete existing copy is
        not automatically deleted because it may belong to a running process.
        """
        workspace = Path(account_workspace).expanduser().resolve()
        workspace.mkdir(parents=True, exist_ok=True)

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

        staged_instance = staging / "terminal"

        try:
            shutil.copytree(
                self.install_root,
                staged_instance,
                symlinks=False,
            )

            staged_binary = staged_instance / "terminal64.exe"

            if not staged_binary.is_file():
                raise RuntimeError("account_terminal_copy_failed")

            if instance.exists():
                raise RuntimeError(
                    "account_terminal_directory_created_concurrently"
                )

            os.replace(staged_instance, instance)

            try:
                os.chmod(instance, 0o700)
            except OSError:
                pass

            return instance

        finally:
            shutil.rmtree(staging, ignore_errors=True)

    def build_command(self, profile_dir, config_path):
        """Build an argument list without shell interpolation."""
        root = Path(profile_dir).expanduser().resolve()
        binary = root / "terminal64.exe"
        config = Path(config_path).expanduser().resolve()

        if not root.is_dir():
            raise FileNotFoundError("isolated_terminal_directory_missing")

        if not binary.is_file():
            raise FileNotFoundError("isolated_terminal_binary_missing")

        if not self._inside(root, config):
            raise ValueError(
                "terminal_config_must_be_inside_account_instance"
            )

        if not config.is_file():
            raise FileNotFoundError("terminal_startup_config_missing")

        return (
            self.command_prefix
            + [
                str(binary),
                "/portable",
                f"/config:{config}",
            ]
        )

    def launch(self, profile_dir, config_path):
        """Start MT5 in its own process session.

        The startup configuration contains the broker password. The caller
        is responsible for deleting that file after MT5 has read it.
        """
        root = Path(profile_dir).expanduser().resolve()
        command = self.build_command(root, config_path)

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

        try:
            startup_grace = float(
                os.environ.get("MT5_STARTUP_GRACE_SECONDS", "4")
            )
        except (TypeError, ValueError):
            startup_grace = 4.0

        startup_grace = min(max(startup_grace, 0.5), 30.0)
        deadline = time.monotonic() + startup_grace

        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError(
                    "MT5_terminal_exited_during_startup_check_private_logs"
                )

            time.sleep(min(0.25, max(0, deadline - time.monotonic())))

        if process.poll() is not None:
            raise RuntimeError(
                "MT5_terminal_exited_during_startup_check_private_logs"
            )

        return process
