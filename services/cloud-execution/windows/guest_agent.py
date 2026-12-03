
"""
GOLD SCALPER AI
File: services/cloud_execution/windows/guest_agent.py

Windows guest supervisor for dedicated Exness MT4 / MT5 machines.

Responsibilities:
- Validate account-specific configuration.
- Start and monitor the correct MetaTrader terminal.
- Install the correct compiled EA artifact.
- Deliver validated commands through terminal Common Files.
- Collect EA outbox messages.
- Publish local health status.

IMPORTANT:
This is a local Windows supervisor, not a complete cloud connector.

Backend enrollment, authenticated command retrieval, secure credential
delivery, broker login, EA chart attachment and command acknowledgement
must be integrated and tested separately.

Never put broker passwords in account.json or VM metadata.
"""

from __future__ import annotations

import json
import logging
import os
import platform
import re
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

CONFIG_PATH = Path(os.getenv(
    "GOLD_SCALPER_GUEST_CONFIG",
    r"C:\ProgramData\GoldScalper\account.json",
))

ROOT_DIRECTORY = Path(os.getenv(
    "GOLD_SCALPER_ROOT",
    r"C:\ProgramData\GoldScalper",
))

LOG_DIRECTORY = Path(os.getenv(
    "GOLD_SCALPER_LOG_DIR",
    str(ROOT_DIRECTORY / "logs"),
))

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

MAX_JSON_BYTES = 256_000
AGENT_VERSION = "1.1.0"

ALLOWED_COMMANDS = {
    "START",
    "STOP",
    "CLOSE_ALL",
    "EMERGENCY_STOP",
    "EMERGENCY_RESET",
    "RISK_RESET",
    "SETTINGS",
}

LOG_DIRECTORY.mkdir(
    parents=True,
    exist_ok=True,
)


# ============================================================
# LOGGING
# ============================================================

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
# EXCEPTIONS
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
    maximum_bytes: int = MAX_JSON_BYTES,
) -> dict:

    if not path.is_file():
        raise FileNotFoundError(str(path))

    if path.stat().st_size > maximum_bytes:
        raise ValueError("JSON file exceeds size limit")

    with path.open("r", encoding="utf-8") as file:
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

    try:
        with temporary.open("x", encoding="utf-8") as file:
            file.write(encoded)
            file.flush()
            os.fsync(file.fileno())

        os.replace(temporary, path)

    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


def safe_identifier(
    value: Any,
    field: str,
) -> str:

    value = str(value or "").strip()

    if not re.fullmatch(
        r"[A-Za-z0-9_-]{1,100}",
        value,
    ):
        raise ConfigurationError(
            f"{field} is missing or invalid"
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

        if self.platform not in {"MT4", "MT5"}:
            raise ConfigurationError(
                "Platform must be MT4 or MT5"
            )

        terminal_value = data.get("terminal_exe")

        if not isinstance(terminal_value, str):
            raise ConfigurationError(
                "terminal_exe must be configured"
            )

        self.terminal_exe = Path(
            terminal_value
        ).expanduser().resolve()

        if not self.terminal_exe.is_file():
            raise ConfigurationError(
                "MetaTrader executable does not exist"
            )

        executable_name = (
            self.terminal_exe.name.lower()
        )

        if self.platform == "MT4":
            valid_names = {"terminal.exe"}
        else:
            valid_names = {
                "terminal64.exe",
                "terminal.exe",
            }

        if executable_name not in valid_names:
            raise ConfigurationError(
                f"Incorrect executable for {self.platform}"
            )

        self.terminal_directory = (
            self.terminal_exe.parent
        )

        self.portable_mode = bool(
            data.get("portable_mode", True)
        )

        # The EA must use the same Common Files directory.
        # Obtain the correct path for this terminal installation
        # and configure it explicitly.
        common_files_value = data.get(
            "common_files_dir"
        )

        if not isinstance(common_files_value, str):
            raise ConfigurationError(
                "common_files_dir must be configured"
            )

        self.common_files_root = Path(
            common_files_value
        ).expanduser().resolve()

        self.ea_source = None

        ea_source = data.get("ea_source")

        if ea_source:
            if not isinstance(ea_source, str):
                raise ConfigurationError(
                    "ea_source must be a file path"
                )

            self.ea_source = Path(
                ea_source
            ).expanduser().resolve()

        self.ea_name = str(
            data.get(
                "ea_name",
                "GoldScalperEA",
            )
        ).strip()

        if not re.fullmatch(
            r"[A-Za-z0-9_-]{1,80}",
            self.ea_name,
        ):
            raise ConfigurationError(
                "Invalid EA name"
            )

        self.account_directory = (
            ROOT_DIRECTORY / self.account_id
        ).resolve()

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

        self.terminal_account_directory = (
            self.common_files_root
            / "GoldScalperAI"
            / self.account_id
        )

        self.terminal_command_directory = (
            self.terminal_account_directory / "commands"
        )

        self.terminal_outbox_directory = (
            self.terminal_account_directory / "outbox"
        )

        for directory in (
            self.account_directory,
            self.command_inbox,
            self.command_archive,
            self.outbox,
            self.terminal_command_directory,
            self.terminal_outbox_directory,
        ):
            directory.mkdir(
                parents=True,
                exist_ok=True,
            )


# ============================================================
# TERMINAL SUPERVISOR
# ============================================================

class TerminalSupervisor:

    def __init__(
        self,
        config: GuestConfig,
    ):

        self.config = config
        self.process: Optional[subprocess.Popen] = None

        self.last_start_attempt = 0.0
        self.restart_count = 0

    def is_running(self) -> bool:

        if psutil is None:
            return (
                self.process is not None
                and self.process.poll() is None
            )

        expected_path = str(
            self.config.terminal_exe
        ).lower()

        for process in psutil.process_iter(
            ["name", "exe"]
        ):
            try:
                executable = process.info.get("exe")

                if executable and (
                    os.path.normcase(
                        str(executable)
                    )
                    == os.path.normcase(
                        expected_path
                    )
                ):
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

        now = time.monotonic()

        if (
            now - self.last_start_attempt
            < RESTART_DELAY
        ):
            return False

        self.last_start_attempt = now

        arguments = [
            str(self.config.terminal_exe)
        ]

        if self.config.portable_mode:
            arguments.append("/portable")

        logger.info(
            "Starting %s terminal for account %s",
            self.config.platform,
            self.config.account_id,
        )

        try:
            self.process = subprocess.Popen(
                arguments,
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
                "Could not start MetaTrader"
            )

            return False

    def health(self) -> dict:

        return {
            "platform": self.config.platform,
            "terminal_running": self.is_running(),
            "terminal_executable": (
                self.config.terminal_exe.name
            ),
            "restart_count": self.restart_count,
        }

    def stop(self) -> None:

        # Deliberately do not terminate MetaTrader here.
        # An agent restart must not unexpectedly close a
        # customer's trading terminal or positions.

        logger.info(
            "Terminal supervisor stopped"
        )


# ============================================================
# EA INSTALLER
# ============================================================

class EAInstaller:

    def __init__(
        self,
        config: GuestConfig,
    ):
        self.config = config

    def install(self) -> dict:

        source = self.config.ea_source

        if source is None:
            return {
                "installed": False,
                "reason": "EA source not configured",
            }

        if not source.is_file():
            raise TerminalError(
                "Compiled EA file was not found"
            )

        if self.config.platform == "MT4":

            required_extension = ".ex4"

            experts_directory = (
                self.config.terminal_directory
                / "MQL4"
                / "Experts"
            )

        else:

            required_extension = ".ex5"

            experts_directory = (
                self.config.terminal_directory
                / "MQL5"
                / "Experts"
            )

        if source.suffix.lower() != required_extension:
            raise TerminalError(
                f"{self.config.platform} requires "
                f"a compiled {required_extension} EA"
            )

        experts_directory.mkdir(
            parents=True,
            exist_ok=True,
        )

        destination = (
            experts_directory
            / f"{self.config.ea_name}{required_extension}"
        )

        if source.resolve() != destination.resolve():
            shutil.copy2(
                source,
                destination,
            )

        logger.info(
            "Compiled EA copied into %s Experts directory",
            self.config.platform,
        )

        return {
            "installed": True,
            "filename": destination.name,
            "platform": self.config.platform,
            "attached_to_chart": False,
        }


# ============================================================
# COMMAND ROUTER
# ============================================================

class CommandRouter:

    def __init__(
        self,
        config: GuestConfig,
    ):

        self.config = config

    def validate(
        self,
        data: dict,
    ) -> dict:

        command_id = safe_identifier(
            data.get("command_id"),
            "command_id",
        )

        account_id = str(
            data.get("account_id", "")
        )

        platform_name = str(
            data.get("platform", "")
        ).upper()

        command_name = data.get("command")

        payload = data.get("payload", {})

        if account_id != self.config.account_id:
            raise CommandError(
                "Command account mismatch"
            )

        if platform_name != self.config.platform:
            raise CommandError(
                "Command platform mismatch"
            )

        if not isinstance(command_name, str):
            raise CommandError(
                "Invalid command name"
            )

        command_name = command_name.upper()

        if command_name not in ALLOWED_COMMANDS:
            raise CommandError(
                "Unsupported command"
            )

        if not isinstance(payload, dict):
            raise CommandError(
                "Payload must be a JSON object"
            )

        encoded_payload = json.dumps(
            payload,
            allow_nan=False,
        )

        if len(encoded_payload) > 100_000:
            raise CommandError(
                "Command payload is too large"
            )

        return {
            "command_id": command_id,
            "account_id": self.config.account_id,
            "platform": self.config.platform,
            "command": command_name,
            "payload": payload,
            "received_at": time.time(),
        }

    def deliver(
        self,
        command: dict,
    ) -> Path:

        filename = (
            f"command_{command['command_id']}.json"
        )

        destination = (
            self.config.terminal_command_directory
            / filename
        )

        if destination.exists():
            raise CommandError(
                "Duplicate command delivery"
            )

        atomic_write_json(
            destination,
            command,
        )

        return destination

    def write_event(
        self,
        event_type: str,
        payload: dict,
    ) -> None:

        event_id = str(uuid.uuid4())

        event = {
            "event_id": event_id,
            "event_type": event_type,
            "event_key": event_id,
            "account_id": self.config.account_id,
            "platform": self.config.platform,
            "payload": payload,
            "created_at": time.time(),
        }

        atomic_write_json(
            self.config.outbox
            / f"event_{event_id}.json",
            event,
        )

    def process_inbox(self) -> int:

        processed = 0

        for path in sorted(
            self.config.command_inbox.glob("*.json")
        ):

            try:
                raw_command = read_json(path)

                command = self.validate(
                    raw_command
                )

                destination = self.deliver(
                    command
                )

                archive_path = (
                    self.config.command_archive
                    / (
                        path.stem
                        + "_"
                        + uuid.uuid4().hex
                        + ".json"
                    )
                )

                os.replace(
                    path,
                    archive_path,
                )

                self.write_event(
                    "command_delivered_to_terminal",
                    {
                        "command_id": command["command_id"],
                        "command": command["command"],
                        "filename": destination.name,
                    },
                )

                processed += 1

            except Exception as exc:

                logger.error(
                    "Command rejected (%s)",
                    type(exc).__name__,
                )

                self.write_event(
                    "command_delivery_error",
                    {
                        "filename": path.name,
                        "error": type(exc).__name__,
                    },
                )

                rejected_path = (
                    self.config.command_archive
                    / (
                        path.stem
                        + "_rejected_"
                        + uuid.uuid4().hex
                        + ".json"
                    )
                )

                try:
                    os.replace(
                        path,
                        rejected_path,
                    )
                except OSError:
                    logger.exception(
                        "Could not archive rejected command"
                    )

        return processed


# ============================================================
# EA OUTBOX COLLECTOR
# ============================================================

class EAOutboxCollector:

    def __init__(
        self,
        config: GuestConfig,
    ):
        self.config = config

    def collect(self) -> int:

        count = 0

        for path in sorted(
            self.config.terminal_outbox_directory.glob("*.json")
        ):

            try:
                event = read_json(
                    path,
                    MAX_JSON_BYTES,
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

                event_id = safe_identifier(
                    event.get("event_id", uuid.uuid4().hex),
                    "event_id",
                )

                destination = (
                    self.config.outbox
                    / f"ea_{event_id}.json"
                )

                if destination.exists():
                    # Preserve the existing queued event.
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
                        "account_id": self.config.account_id,
                        "platform": self.config.platform,
                        "payload": payload,
                        "created_at": event.get(
                            "created_at",
                            time.time(),
                        ),
                    },
                )

                path.unlink(missing_ok=True)

                count += 1

            except Exception as exc:
                logger.error(
                    "EA outbox collection failed (%s)",
                    type(exc).__name__,
                )

        return count


# ============================================================
# MAIN GUEST AGENT
# ============================================================

class GoldScalperGuestAgent:

    def __init__(
        self,
        config: GuestConfig,
    ):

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
            "backend_connected": False,
            "timestamp": time.time(),
        }

        atomic_write_json(
            self.config.status_file,
            status,
        )

    def startup(self) -> None:

        logger.info(
            "Starting guest supervisor for account %s (%s)",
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
                        "MetaTrader is not running"
                    )

                    self.terminal.start()

                self.commands.process_inbox()

                self.outbox.collect()

                now = time.monotonic()

                if (
                    now - self.last_health
                    >= HEALTH_INTERVAL
                ):
                    self.write_status()
                    self.last_health = now

            except Exception:
                logger.exception(
                    "Guest agent cycle failed"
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
            "This agent must run on Windows"
        )
        return 2

    if psutil is None:
        logger.critical(
            "Install the psutil dependency"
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
