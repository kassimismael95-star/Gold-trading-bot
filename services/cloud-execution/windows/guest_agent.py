
"""
GOLD SCALPER AI
File: services/cloud-execution/windows/guest_agent.py

Windows guest agent for Google Cloud MT4 / MT5 machines.

Responsibilities:
    - Validate the assigned account configuration.
    - Monitor the assigned MetaTrader terminal.
    - Start the terminal when required.
    - Install a supplied, compiled EA into the terminal's Experts folder.
    - Deliver validated commands through terminal Common Files.
    - Collect EA outbox messages.
    - Publish local machine and terminal health information.

Security:
    - Never logs broker passwords.
    - Never stores broker passwords in configuration.
    - Never exposes an RDP port.
    - Never executes arbitrary shell commands from the API.
    - Rejects commands for another account or platform.

IMPORTANT:
    This is the Windows-side terminal supervisor.
    It does not implement broker authentication or trading logic.
    The EA must implement the matching file protocol.
    Backend guest enrollment and command acknowledgement
    endpoints must also be implemented separately.
"""

from __future__ import annotations

import json
import logging
import os
import platform
import shutil
import signal
import subprocess
import sys
import time
import uuid

from pathlib import Path
from typing import Any, Optional

try:
    import psutil
except ImportError:
    psutil = None


# ============================================================
# CONFIGURATION
# ============================================================

CONFIG_PATH = Path(
    os.getenv(
        "GOLD_SCALPER_GUEST_CONFIG",
        r"C:\ProgramData\GoldScalper\account.json",
    )
)

POLL_SECONDS = max(
    1.0,
    float(os.getenv("GUEST_POLL_SECONDS", "2")),
)

HEALTH_INTERVAL = max(
    5.0,
    float(os.getenv("GUEST_HEALTH_INTERVAL", "15")),
)

RESTART_DELAY = max(
    5.0,
    float(os.getenv("GUEST_RESTART_DELAY", "10")),
)

MAX_COMMAND_BYTES = 256_000
MAX_OUTBOX_BYTES = 256_000

AGENT_VERSION = "1.0.0"


# ============================================================
# LOGGING
# ============================================================

LOG_DIRECTORY = Path(
    os.getenv(
        "GOLD_SCALPER_LOG_DIR",
        r"C:\ProgramData\GoldScalper\logs",
    )
)

LOG_DIRECTORY.mkdir(
    parents=True,
    exist_ok=True,
)

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format=(
        "%(asctime)s %(levelname)s "
        "[GoldScalperGuest] %(message)s"
    ),
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler(
            LOG_DIRECTORY / "guest-agent.log",
            encoding="utf-8",
        ),
    ],
)

logger = logging.getLogger("gold_scalper.guest")


# ============================================================
# ERRORS
# ============================================================

class GuestAgentError(Exception):
    pass


class ConfigurationError(GuestAgentError):
    pass


class TerminalError(GuestAgentError):
    pass


class CommandError(GuestAgentError):
    pass


# ============================================================
# JSON HELPERS
# ============================================================

def read_json(
    path: Path,
    maximum_bytes: int = MAX_COMMAND_BYTES,
) -> dict:

    if not path.is_file():
        raise FileNotFoundError(str(path))

    if path.stat().st_size > maximum_bytes:
        raise ValueError("JSON file exceeds size limit")

    with path.open(
        "r",
        encoding="utf-8",
    ) as file:
        result = json.load(file)

    if not isinstance(result, dict):
        raise ValueError("JSON root must be an object")

    return result


def atomic_write_json(
    path: Path,
    data: dict,
) -> None:

    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    temporary = path.with_name(
        path.name + "." + uuid.uuid4().hex + ".tmp"
    )

    encoded = json.dumps(
        data,
        ensure_ascii=True,
        separators=(",", ":"),
        allow_nan=False,
    )

    with temporary.open(
        "x",
        encoding="utf-8",
    ) as file:
        file.write(encoded)
        file.flush()
        os.fsync(file.fileno())

    os.replace(
        temporary,
        path,
    )


def safe_identifier(value: Any, field: str) -> str:
    value = str(value or "").strip()

    if not value:
        raise ConfigurationError(
            f"{field} is required"
        )

    allowed = (
        "abcdefghijklmnopqrstuvwxyz"
        "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
        "0123456789_-"
    )

    if len(value) > 100 or any(
        character not in allowed
        for character in value
    ):
        raise ConfigurationError(
            f"{field} contains invalid characters"
        )

    return value


# ============================================================
# ACCOUNT CONFIGURATION
# ============================================================

class GuestConfig:

    def __init__(self, data: dict):

        self.account_id = safe_identifier(
            data.get("account_id"),
            "account_id",
        )

        self.platform = str(
            data.get("platform", "")
        ).strip().upper()

        if self.platform not in ("MT4", "MT5"):
            raise ConfigurationError(
                "platform must be MT4 or MT5"
            )

        terminal_value = data.get("terminal_exe")

        if not isinstance(terminal_value, str):
            raise ConfigurationError(
                "terminal_exe is required"
            )

        self.terminal_exe = (
            Path(terminal_value)
            .expanduser()
            .resolve()
        )

        if not self.terminal_exe.is_file():
            raise ConfigurationError(
                "MetaTrader terminal executable not found"
            )

        expected_name = (
            "terminal.exe"
            if self.platform == "MT5"
            else "terminal.exe"
        )

        if self.terminal_exe.name.lower() != expected_name:
            raise ConfigurationError(
                "Unexpected MetaTrader executable name"
            )

        self.terminal_directory = (
            self.terminal_exe.parent
        )

        self.ea_source = None

        ea_source = data.get("ea_source")

        if ea_source:
            if not isinstance(ea_source, str):
                raise ConfigurationError(
                    "ea_source must be a file path"
                )

            self.ea_source = (
                Path(ea_source).expanduser().resolve()
            )

        self.ea_name = str(
            data.get(
                "ea_name",
                "GoldScalperEA",
            )
        ).strip()

        if not self.ea_name.replace("_", "").isalnum():
            raise ConfigurationError(
                "Invalid EA name"
            )

        self.account_directory = Path(
            data.get(
                "account_directory",
                str(
                    Path(
                        r"C:\ProgramData\GoldScalper"
                    ) / self.account_id
                ),
            )
        ).resolve()

        # Commands are staged here by the provisioning/control
        # component. They are not downloaded directly from
        # an unimplemented backend endpoint.
        self.command_inbox = (
            self.account_directory / "inbox"
        )

        self.command_archive = (
            self.account_directory / "processed"
        )

        self.outbox = (
            self.account_directory / "outbox"
        )

        self.status_file = (
            self.account_directory / "status.json"
        )

        # The terminal uses this directory to communicate
        # with the guest agent.
        self.common_files = (
            self.terminal_directory
            / "Common"
            / "Files"
            / "GoldScalperAI"
            / self.account_id
        )

        self.terminal_command_directory = (
            self.common_files / "commands"
        )

        self.terminal_outbox_directory = (
            self.common_files / "outbox"
        )

        self.account_directory.mkdir(
            parents=True,
            exist_ok=True,
        )

        self.command_inbox.mkdir(
            parents=True,
            exist_ok=True,
        )

        self.command_archive.mkdir(
            parents=True,
            exist_ok=True,
        )

        self.outbox.mkdir(
            parents=True,
            exist_ok=True,
        )

        self.terminal_command_directory.mkdir(
            parents=True,
            exist_ok=True,
        )

        self.terminal_outbox_directory.mkdir(
            parents=True,
            exist_ok=True,
        )


# ============================================================
# TERMINAL SUPERVISOR
# ============================================================

class TerminalSupervisor:

    def __init__(self, config: GuestConfig):

        self.config = config
        self.process: Optional[subprocess.Popen] = None

        self.last_start_attempt = 0.0
        self.restart_count = 0

        self.terminal_name = (
            self.config.terminal_exe.name.lower()
        )

    def is_running(self) -> bool:

        if psutil is None:
            if self.process is None:
                return False

            return (
                self.process.poll() is None
            )

        expected_path = str(
            self.config.terminal_exe
        ).lower()

        for process in psutil.process_iter(
            ["name", "exe"]
        ):
            try:
                executable = process.info.get("exe")

                if not executable:
                    continue

                if str(executable).lower() == expected_path:
                    return True

            except (
                psutil.NoSuchProcess,
                psutil.AccessDenied,
            ):
                continue

        return False

    def start(self) -> bool:

        if self.is_running():
            return True

        now = time.time()

        if (
            now - self.last_start_attempt
            < RESTART_DELAY
        ):
            return False

        self.last_start_attempt = now

        logger.info(
            "Starting %s terminal for account %s",
            self.config.platform,
            self.config.account_id,
        )

        try:
            self.process = subprocess.Popen(
                [
                    str(self.config.terminal_exe),
                    "/portable",
                ],
                cwd=str(
                    self.config.terminal_directory
                ),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                creationflags=(
                    subprocess.CREATE_NEW_PROCESS_GROUP
                    if os.name == "nt"
                    else 0
                ),
            )

            self.restart_count += 1

            return True

        except OSError:
            logger.exception(
                "Terminal launch failed"
            )

            return False

    def stop(self) -> None:

        # Do not force-close a terminal during normal operation.
        # The guest agent must not close customer positions
        # merely because its own process is shutting down.

        logger.info(
            "Terminal supervisor stopping"
        )

    def health(self) -> dict:

        running = self.is_running()

        return {
            "platform": self.config.platform,
            "terminal_running": running,
            "restart_count": self.restart_count,
            "terminal_path": str(
                self.config.terminal_exe
            ),
        }


# ============================================================
# EA INSTALLATION
# ============================================================

class EAInstaller:

    def __init__(self, config: GuestConfig):
        self.config = config

    def install(self) -> dict:

        source = self.config.ea_source

        if source is None:
            return {
                "installed": False,
                "reason": "EA source was not configured",
            }

        if not source.is_file():
            raise TerminalError(
                "Compiled EA artifact was not found"
            )

        if self.config.platform == "MT5":
            expected_suffix = ".ex5"
            destination_folder = (
                self.config.terminal_directory
                / "MQL5"
                / "Experts"
            )

        else:
            expected_suffix = ".ex4"
            destination_folder = (
                self.config.terminal_directory
                / "MQL4"
                / "Experts"
            )

        if source.suffix.lower() != expected_suffix:
            raise TerminalError(
                f"{self.config.platform} requires "
                f"a compiled {expected_suffix} EA"
            )

        destination_folder.mkdir(
            parents=True,
            exist_ok=True,
        )

        destination = (
            destination_folder
            / f"{self.config.ea_name}{expected_suffix}"
        )

        if source.resolve() != destination.resolve():
            shutil.copy2(
                source,
                destination,
            )

        logger.info(
            "EA artifact installed for account %s",
            self.config.account_id,
        )

        return {
            "installed": True,
            "filename": destination.name,
            "platform": self.config.platform,
        }


# ============================================================
# COMMAND VALIDATION AND DELIVERY
# ============================================================

ALLOWED_COMMANDS = {
    "START",
    "STOP",
    "CLOSE_ALL",
    "EMERGENCY_STOP",
    "EMERGENCY_RESET",
    "RISK_RESET",
    "SETTINGS",
}


class CommandRouter:

    def __init__(self, config: GuestConfig):
        self.config = config

    def validate(self, data: dict) -> dict:

        command_id = data.get("command_id")
        account_id = data.get("account_id")
        platform_name = data.get("platform")
        command_name = data.get("command")
        payload = data.get("payload", {})

        if command_id is None:
            raise CommandError(
                "command_id is required"
            )

        if str(account_id) != self.config.account_id:
            raise CommandError(
                "Command belongs to another account"
            )

        if str(platform_name).upper() != (
            self.config.platform
        ):
            raise CommandError(
                "Command platform mismatch"
            )

        if not isinstance(command_name, str):
            raise CommandError(
                "Command name is invalid"
            )

        command_name = command_name.upper()

        if command_name not in ALLOWED_COMMANDS:
            raise CommandError(
                "Unsupported command"
            )

        if not isinstance(payload, dict):
            raise CommandError(
                "Command payload must be an object"
            )

        if len(
            json.dumps(payload)
        ) > 100_000:
            raise CommandError(
                "Command payload is too large"
            )

        return {
            "command_id": str(command_id),
            "account_id": self.config.account_id,
            "platform": self.config.platform,
            "command": command_name,
            "payload": payload,
            "received_at": time.time(),
        }

    def deliver(self, command: dict) -> Path:

        command_id = command["command_id"]

        filename = (
            f"command_{command_id}.json"
        )

        destination = (
            self.config.terminal_command_directory
            / filename
        )

        if destination.exists():
            raise CommandError(
                "Command already exists in terminal inbox"
            )

        atomic_write_json(
            destination,
            command,
        )

        return destination

    def process_inbox(self) -> int:

        processed = 0

        for path in sorted(
            self.config.command_inbox.glob("*.json")
        ):

            try:
                command_data = read_json(path)

                command = self.validate(
                    command_data
                )

                destination = self.deliver(
                    command
                )

                archive_name = (
                    path.stem
                    + "_"
                    + uuid.uuid4().hex
                    + path.suffix
                )

                archive_path = (
                    self.config.command_archive
                    / archive_name
                )

                os.replace(
                    path,
                    archive_path,
                )

                self.write_local_event(
                    "command_delivered_to_terminal",
                    {
                        "command_id": command["command_id"],
                        "command": command["command"],
                        "delivery_file": destination.name,
                    },
                )

                processed += 1

            except Exception as exc:
                logger.error(
                    "Command rejected: %s",
                    type(exc).__name__,
                )

                self.write_local_event(
                    "command_delivery_error",
                    {
                        "filename": path.name,
                        "error": type(exc).__name__,
                    },
                )

                # Invalid messages are moved out of the inbox.
                # They are never executed.
                rejected = (
                    self.config.command_archive
                    / (
                        path.stem
                        + "_rejected_"
                        + uuid.uuid4().hex
                        + path.suffix
                    )
                )

                try:
                    os.replace(path, rejected)
                except OSError:
                    logger.exception(
                        "Could not archive rejected command"
                    )

        return processed

    def write_local_event(
        self,
        event_type: str,
        payload: dict,
    ) -> None:

        event = {
            "event_id": str(uuid.uuid4()),
            "event_type": event_type,
            "event_key": str(uuid.uuid4()),
            "payload": payload,
            "created_at": time.time(),
        }

        filename = (
            f"event_{event['event_id']}.json"
        )

        atomic_write_json(
            self.config.outbox / filename,
            event,
        )


# ============================================================
# EA OUTBOX COLLECTOR
# ============================================================

class EAOutboxCollector:

    def __init__(self, config: GuestConfig):
        self.config = config

    def collect(self) -> int:

        count = 0

        for path in sorted(
            self.config.terminal_outbox_directory.glob(
                "*.json"
            )
        ):

            try:
                event = read_json(
                    path,
                    MAX_OUTBOX_BYTES,
                )

                event_type = event.get("event_type")
                payload = event.get("payload")

                if not isinstance(event_type, str):
                    raise ValueError(
                        "Invalid event type"
                    )

                if not isinstance(payload, dict):
                    raise ValueError(
                        "Invalid event payload"
                    )

                event_id = str(
                    event.get(
                        "event_id",
                        uuid.uuid4(),
                    )
                )

                destination = (
                    self.config.outbox
                    / f"ea_{event_id}.json"
                )

                if destination.exists():
                    # Preserve the existing message rather than
                    # overwrite a message awaiting delivery.
                    path.unlink(missing_ok=True)
                    continue

                atomic_write_json(
                    destination,
                    {
                        "event_id": event_id,
                        "event_type": event_type,
                        "event_key": event.get(
                            "event_key",
                            event_id,
                        ),
                        "payload": payload,
                        "created_at": event.get(
                            "created_at",
                            time.time(),
                        ),
                    },
                )

                path.unlink(missing_ok=True)

                count += 1

            except Exception:
                logger.exception(
                    "Could not collect EA outbox message"
                )

        return count


# ============================================================
# GUEST AGENT
# ============================================================

class GoldScalperGuestAgent:

    def __init__(self, config: GuestConfig):

        self.config = config

        self.terminal = TerminalSupervisor(
            config
        )

        self.installer = EAInstaller(
            config
        )

        self.commands = CommandRouter(
            config
        )

        self.outbox = EAOutboxCollector(
            config
        )

        self.running = True
        self.last_health = 0.0

        self.installation_status = {
            "installed": False,
            "reason": "Not checked",
        }

    def write_status(self) -> None:

        status = {
            "agent_version": AGENT_VERSION,
            "account_id": self.config.account_id,
            "platform": self.config.platform,
            "machine": platform.node(),
            "operating_system": platform.platform(),
            "terminal": self.terminal.health(),
            "ea_installation": self.installation_status,
            "timestamp": time.time(),
        }

        atomic_write_json(
            self.config.status_file,
            status,
        )

    def startup(self) -> None:

        logger.info(
            "Starting guest agent for account %s (%s)",
            self.config.account_id,
            self.config.platform,
        )

        self.installation_status = (
            self.installer.install()
        )

        self.terminal.start()

        self.write_status()

    def run(self) -> None:

        self.startup()

        while self.running:

            try:
                if not self.terminal.is_running():
                    logger.warning(
                        "Terminal stopped; attempting restart"
                    )

                    self.terminal.start()

                self.commands.process_inbox()

                self.outbox.collect()

                now = time.time()

                if (
                    now - self.last_health
                    >= HEALTH_INTERVAL
                ):
                    self.write_status()
                    self.last_health = now

            except Exception:
                logger.exception(
                    "Guest agent processing error"
                )

            time.sleep(POLL_SECONDS)

        self.shutdown()

    def stop(self, *_args) -> None:

        logger.info(
            "Guest agent shutdown requested"
        )

        self.running = False

    def shutdown(self) -> None:

        self.terminal.stop()

        self.write_status()

        logger.info(
            "Guest agent stopped"
        )


# ============================================================
# ENTRY POINT
# ============================================================

def main() -> int:

    if os.name != "nt":
        logger.critical(
            "This guest agent must run on Windows"
        )
        return 2

    if psutil is None:
        logger.critical(
            "Missing dependency: install psutil"
        )
        return 2

    try:
        data = read_json(
            CONFIG_PATH,
            64_000,
        )

        config = GuestConfig(data)

        agent = GoldScalperGuestAgent(
            config
        )

        signal.signal(
            signal.SIGINT,
            agent.stop,
        )

        if hasattr(signal, "SIGTERM"):
            signal.signal(
                signal.SIGTERM,
                agent.stop,
            )

        agent.run()

        return 0

    except (
        ConfigurationError,
        TerminalError,
        OSError,
        ValueError,
    ) as exc:

        logger.critical(
            "Guest agent startup failed: %s",
            str(exc),
        )

        return 1

    except KeyboardInterrupt:
        return 0

    except Exception:
        logger.exception(
            "Unexpected guest agent failure"
        )

        return 1


if __name__ == "__main__":
    raise SystemExit(main())
