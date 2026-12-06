"""
GOLD SCALPER AI
File: services/cloud-execution/windows/guest_agent.py

WINDOWS WORKER CONNECTOR

Responsibilities:
- Enroll a Windows worker.
- Authenticate using its individual worker identity and secret.
- Send heartbeats and system capacity metrics.
- Retrieve MT5 account assignments.
- Detect assignment/configuration changes.
- Retry temporary backend failures.
- Stop safely when authentication is rejected.
- Never log broker passwords or worker secrets.
- Shut down cleanly.

This module does not launch MT5 or execute trades.
The isolated MT5 execution runtime is a separate component.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import platform
import re
import signal
import sys
import threading
import time

from typing import Any
from urllib.parse import urlparse

import requests

try:
    import psutil
except ImportError:
    psutil = None


# ============================================================
# CONFIGURATION
# ============================================================

def env_int(name: str, default: int) -> int:
    raw = os.getenv(name, str(default)).strip()

    try:
        return int(raw)
    except (TypeError, ValueError) as exc:
        raise RuntimeError(
            f"Invalid integer configuration: {name}"
        ) from exc


BACKEND_URL = os.getenv(
    "GOLD_SCALPER_BACKEND_URL", ""
).strip().rstrip("/")

WORKER_ID = os.getenv(
    "GOLD_SCALPER_WORKER_ID", ""
).strip()

WORKER_SECRET = os.getenv(
    "GOLD_SCALPER_WORKER_SECRET", ""
).strip()

ENROLLMENT_SECRET = os.getenv(
    "GOLD_SCALPER_ENROLLMENT_SECRET", ""
).strip()

WORKER_CAPACITY = env_int(
    "GOLD_SCALPER_WORKER_CAPACITY", 5
)

POLL_SECONDS = max(
    5,
    env_int("GOLD_SCALPER_POLL_SECONDS", 15)
)

HEARTBEAT_INTERVAL = max(
    10,
    env_int("GOLD_SCALPER_HEARTBEAT_SECONDS", 20)
)

ASSIGNMENT_INTERVAL = max(
    10,
    env_int("GOLD_SCALPER_ASSIGNMENT_SECONDS", 15)
)

REQUEST_TIMEOUT = (5, 20)

MAX_RESPONSE_BYTES = 2_000_000
MAX_REQUEST_BYTES = 256_000

AGENT_VERSION = "2.6.0"

USER_AGENT = f"GoldScalperWorker/{AGENT_VERSION}"

WORKER_ID_PATTERN = re.compile(
    r"^[A-Za-z0-9._-]{1,80}$"
)

SUPPORTED_PLATFORM = "MT5"
SUPPORTED_MODES = {"demo", "live"}

# Remains disabled until the isolated MT5 execution
# runtime has been integrated and tested.
EXECUTION_RUNTIME_READY = False

SENSITIVE_KEY_PARTS = (
    "password",
    "secret",
    "token",
    "private_key",
    "api_key",
    "apikey",
)

SAFE_CREDENTIAL_METADATA_SUFFIXES = (
    "_ready",
    "_version",
    "_required",
    "_authorized",
    "_allowed",
    "_status",
)


# ============================================================
# LOGGING
# ============================================================

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format=(
        "%(asctime)s %(levelname)s "
        "[GoldScalperWorker] %(message)s"
    ),
    handlers=[
        logging.StreamHandler(sys.stdout)
    ],
)

logger = logging.getLogger("gold_scalper.worker")


# ============================================================
# EXCEPTIONS
# ============================================================

class WorkerError(Exception):
    pass


class ConfigurationError(WorkerError):
    pass


class BackendError(WorkerError):
    pass


class AuthenticationError(BackendError):
    pass


class RuntimeNotReadyError(WorkerError):
    pass


# ============================================================
# CONFIGURATION VALIDATION
# ============================================================

def validate_backend_url() -> None:
    if not BACKEND_URL:
        raise ConfigurationError(
            "GOLD_SCALPER_BACKEND_URL is required."
        )

    parsed = urlparse(BACKEND_URL)

    if parsed.scheme.lower() != "https":
        raise ConfigurationError(
            "Backend URL must use HTTPS."
        )

    if not parsed.netloc:
        raise ConfigurationError(
            "Backend URL is invalid."
        )

    if parsed.username or parsed.password:
        raise ConfigurationError(
            "Backend URL must not contain credentials."
        )

    if parsed.query or parsed.fragment:
        raise ConfigurationError(
            "Backend URL must not contain query or fragment."
        )


def validate_worker_identity() -> None:
    if not WORKER_ID_PATTERN.fullmatch(WORKER_ID):
        raise ConfigurationError(
            "Invalid GOLD_SCALPER_WORKER_ID."
        )

    if not 1 <= WORKER_CAPACITY <= 1000:
        raise ConfigurationError(
            "Worker capacity must be between 1 and 1000."
        )


def validate_configuration(
    enrollment_mode: bool = False,
) -> None:
    validate_backend_url()
    validate_worker_identity()

    if enrollment_mode:
        if not ENROLLMENT_SECRET:
            raise ConfigurationError(
                "GOLD_SCALPER_ENROLLMENT_SECRET is required."
            )
        return

    if not WORKER_SECRET:
        raise ConfigurationError(
            "GOLD_SCALPER_WORKER_SECRET is required."
        )

    if len(WORKER_SECRET) < 30:
        raise ConfigurationError(
            "Worker secret must contain at least 30 characters."
        )


# ============================================================
# SAFE DATA HELPERS
# ============================================================

def is_sensitive_key(key: Any) -> bool:
    normalized = (
        str(key)
        .lower()
        .replace("-", "_")
    )

    if normalized.endswith(
        SAFE_CREDENTIAL_METADATA_SUFFIXES
    ):
        return False

    return any(
        part in normalized
        for part in SENSITIVE_KEY_PARTS
    )


def sanitize_data(value: Any) -> Any:
    if isinstance(value, dict):
        cleaned = {}

        for key, item in value.items():
            if is_sensitive_key(key):
                continue

            cleaned[str(key)] = sanitize_data(item)

        return cleaned

    if isinstance(value, (list, tuple)):
        return [
            sanitize_data(item)
            for item in value
        ]

    if (
        isinstance(value, (str, int, float, bool))
        or value is None
    ):
        return value

    return str(value)


def validate_json_size(
    value: Any,
    maximum: int,
) -> None:
    try:
        encoded = json.dumps(
            value,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")

    except (TypeError, ValueError) as exc:
        raise BackendError(
            "Payload contains unsupported JSON data."
        ) from exc

    if len(encoded) > maximum:
        raise BackendError(
            "Payload exceeds the configured size limit."
        )


def safe_integer(
    value: Any,
    minimum: int = 0,
    maximum: int = 2_147_483_647,
) -> bool:
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
        and minimum <= value <= maximum
    )


def safe_number(
    value: Any,
    minimum: float = 0.0,
    maximum: float = 1_000_000_000_000.0,
) -> bool:
    if isinstance(value, bool):
        return False

    if not isinstance(value, (int, float)):
        return False

    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return False

    return (
        number == number
        and minimum <= number <= maximum
        and abs(number) != float("inf")
    )


# ============================================================
# SYSTEM METRICS
# ============================================================

def collect_metrics() -> dict[str, Any]:
    metrics = {
        "cpu_count": os.cpu_count() or 1,
        "process_count": 0,
        "mt5_terminal_processes": 0,
        "active_account_count": 0,
        "connected_account_count": 0,

        # The backend uses this value to reduce the
        # configured database capacity when necessary.
        "recommended_capacity": WORKER_CAPACITY,
    }

    if psutil is None:
        return metrics

    try:
        metrics["cpu_percent"] = float(
            psutil.cpu_percent(interval=None)
        )

        memory = psutil.virtual_memory()

        metrics["memory_total_bytes"] = int(
            memory.total
        )

        metrics["memory_available_bytes"] = int(
            memory.available
        )

        metrics["memory_percent"] = float(
            memory.percent
        )

        metrics["process_count"] = len(
            psutil.pids()
        )

        system_drive = os.environ.get(
            "SystemDrive", "C:"
        )

        disk = psutil.disk_usage(
            system_drive + "\\"
        )

        metrics["disk_free_bytes"] = int(
            disk.free
        )

        terminal_count = 0

        for process in psutil.process_iter(["name"]):
            try:
                name = (
                    process.info.get("name") or ""
                ).lower()

                if name in {
                    "terminal.exe",
                    "terminal64.exe",
                }:
                    terminal_count += 1

            except (
                psutil.NoSuchProcess,
                psutil.AccessDenied,
            ):
                continue

        metrics["mt5_terminal_processes"] = (
            terminal_count
        )

    except Exception:
        logger.warning(
            "Some system metrics could not be collected."
        )

    return metrics


# ============================================================
# BACKEND CLIENT
# ============================================================

class BackendClient:

    def __init__(self):
        self.session = requests.Session()

        self.session.headers.update({
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        })

        self.worker_secret = WORKER_SECRET

    @staticmethod
    def _url(path: str) -> str:
        if (
            not isinstance(path, str)
            or not path.startswith("/")
            or path.startswith("//")
            or "\\" in path
            or "?" in path
            or "#" in path
        ):
            raise ValueError("Invalid API path.")

        return BACKEND_URL + path

    def _authenticated_headers(self) -> dict[str, str]:
        if not self.worker_secret:
            raise AuthenticationError(
                "Worker secret is not configured."
            )

        return {
            "X-Worker-ID": WORKER_ID,
            "X-Worker-Secret": self.worker_secret,
        }

    @staticmethod
    def _parse_json(raw: bytes) -> dict[str, Any]:
        try:
            result = json.loads(
                raw.decode("utf-8")
            )

        except (
            UnicodeDecodeError,
            json.JSONDecodeError,
        ) as exc:
            raise BackendError(
                "Backend returned invalid JSON."
            ) from exc

        if not isinstance(result, dict):
            raise BackendError(
                "Backend response must be a JSON object."
            )

        return result

    def _check_response(
        self,
        status_code: int,
        raw: bytes,
    ) -> dict[str, Any]:

        if status_code in (401, 403):
            raise AuthenticationError(
                "Worker authentication was rejected."
            )

        if status_code >= 400:
            error_code = "backend_error"

            try:
                body = self._parse_json(raw)
                candidate = body.get("error")

                if isinstance(candidate, str):
                    error_code = candidate[:100]

            except BackendError:
                pass

            raise BackendError(
                f"Backend HTTP {status_code}: {error_code}"
            )

        return self._parse_json(raw)

    def _request(
        self,
        method: str,
        path: str,
        authenticated: bool = True,
        **kwargs: Any,
    ) -> dict[str, Any]:

        headers = dict(
            kwargs.pop("headers", {}) or {}
        )

        if authenticated:
            headers.update(
                self._authenticated_headers()
            )

        if "json" in kwargs:
            validate_json_size(
                kwargs["json"],
                MAX_REQUEST_BYTES,
            )

        response = None

        try:
            response = self.session.request(
                method=method,
                url=self._url(path),
                headers=headers,
                timeout=REQUEST_TIMEOUT,
                stream=True,
                allow_redirects=False,
                **kwargs,
            )

            chunks = []
            total = 0

            for chunk in response.iter_content(
                chunk_size=16_384
            ):
                if not chunk:
                    continue

                total += len(chunk)

                if total > MAX_RESPONSE_BYTES:
                    raise BackendError(
                        "Backend response exceeded size limit."
                    )

                chunks.append(chunk)

            return self._check_response(
                response.status_code,
                b"".join(chunks),
            )

        except (
            AuthenticationError,
            BackendError,
        ):
            raise

        except requests.RequestException as exc:
            raise BackendError(
                "Could not communicate with backend."
            ) from exc

        finally:
            if response is not None:
                response.close()

    # --------------------------------------------------------
    # ENROLLMENT
    # --------------------------------------------------------

    def enroll(self) -> None:
        if not ENROLLMENT_SECRET:
            raise ConfigurationError(
                "Enrollment secret is not configured."
            )

        result = self._request(
            "POST",
            "/api/agent/register",
            authenticated=False,
            json={
                "worker_id": WORKER_ID,
                "hostname": platform.node(),
                "capacity": WORKER_CAPACITY,
            },
            headers={
                "X-Worker-Enrollment-Secret":
                    ENROLLMENT_SECRET,
            },
        )

        returned_id = (
            result.get("worker_id")
            or result.get("agent_id")
        )

        if returned_id != WORKER_ID:
            raise BackendError(
                "Backend enrollment identity mismatch."
            )

        secret = result.get("worker_secret")

        if (
            not isinstance(secret, str)
            or len(secret) < 30
        ):
            raise BackendError(
                "Backend did not return a valid worker secret."
            )

        print()
        print("=" * 65)
        print("GOLD SCALPER WORKER ENROLLMENT SUCCESSFUL")
        print("Save this secret securely. It is shown only once.")
        print("=" * 65)
        print(secret)
        print("=" * 65)
        print()

        logger.info(
            "Enrollment completed. Configure "
            "GOLD_SCALPER_WORKER_SECRET and restart."
        )

    # --------------------------------------------------------
    # HEARTBEAT
    # --------------------------------------------------------

    def heartbeat(self) -> dict[str, Any]:
        return self._request(
            "POST",
            "/api/agent/heartbeat",
            json={
                "worker_id": WORKER_ID,
                "hostname": platform.node(),
                "metrics": collect_metrics(),
            },
        )

    # --------------------------------------------------------
    # ASSIGNED ACCOUNTS
    # --------------------------------------------------------

    def assigned_accounts(
        self,
    ) -> list[dict[str, Any]]:

        result = self._request(
            "GET",
            "/api/agent/accounts",
            params={
                "worker_id": WORKER_ID
            },
        )

        accounts = result.get("accounts")

        if not isinstance(accounts, list):
            raise BackendError(
                "Invalid assigned accounts response."
            )

        server_capacity = result.get("capacity")

        if (
            server_capacity is not None
            and not safe_integer(
                server_capacity,
                minimum=1,
                maximum=1000,
            )
        ):
            raise BackendError(
                "Invalid worker capacity returned by backend."
            )

        if len(accounts) > WORKER_CAPACITY:
            raise BackendError(
                "Backend assigned more accounts than worker capacity."
            )

        if (
            server_capacity is not None
            and len(accounts) > server_capacity
        ):
            raise BackendError(
                "Backend assignment count exceeds reported capacity."
            )

        validated = []
        seen_ids = set()

        for account in accounts:
            if not isinstance(account, dict):
                continue

            account_id = account.get("id")

            if not safe_integer(
                account_id,
                minimum=1,
            ):
                continue

            if account_id in seen_ids:
                logger.warning(
                    "Duplicate account assignment ignored: ID=%s",
                    account_id,
                )
                continue

            if (
                str(account.get("platform", "")).upper()
                != SUPPORTED_PLATFORM
            ):
                continue

            mode = str(
                account.get("mode", "")
            ).strip().lower()

            if mode not in SUPPORTED_MODES:
                continue

            if not str(
                account.get("login", "")
            ).strip():
                continue

            if not str(
                account.get("server", "")
            ).strip():
                continue

            if not str(
                account.get("broker", "")
            ).strip():
                continue

            if account.get("is_deleted"):
                continue

            seen_ids.add(account_id)

            validated.append(
                sanitize_data(account)
            )

        return validated

    # --------------------------------------------------------
    # CREDENTIAL RETRIEVAL
    # --------------------------------------------------------

    def account_credentials(
        self,
        account_id: int,
    ) -> dict[str, Any]:

        if not EXECUTION_RUNTIME_READY:
            raise RuntimeNotReadyError(
                "The isolated MT5 execution runtime "
                "has not been integrated."
            )

        if not safe_integer(
            account_id,
            minimum=1,
        ):
            raise ValueError("Invalid account ID.")

        result = self._request(
            "GET",
            f"/api/agent/accounts/{account_id}/credentials",
            params={
                "worker_id": WORKER_ID
            },
        )

        # The current backend returns broker credentials
        # without requiring an EA token.
        required = (
            "account_id",
            "platform",
            "broker",
            "mode",
            "login",
            "server",
            "password",
        )

        for key in required:
            if result.get(key) in (None, ""):
                raise BackendError(
                    f"Credential response missing {key}."
                )

        if result["account_id"] != account_id:
            raise BackendError(
                "Credential account identity mismatch."
            )

        if (
            str(result["platform"]).upper()
            != SUPPORTED_PLATFORM
        ):
            raise BackendError(
                "Only MT5 credentials are supported."
            )

        mode = str(
            result.get("mode", "")
        ).strip().lower()

        if mode not in SUPPORTED_MODES:
            raise BackendError(
                "Invalid account mode."
            )

        if not isinstance(result["password"], str):
            raise BackendError(
                "Invalid broker credential response."
            )

        if not result["password"]:
            raise BackendError(
                "Broker password is empty."
            )

        # No EA token is required by the current backend.
        # Licence authorization controls new entries separately.
        if not isinstance(
            result.get("new_entries_authorized"),
            bool,
        ):
            raise BackendError(
                "Missing new-entry authorization state."
            )

        if result.get("manage_existing_positions") is not True:
            raise BackendError(
                "Existing-position management authorization missing."
            )

        # Never log, persist, or cache this response.
        return result

    def close(self) -> None:
        self.session.close()


# ============================================================
# ASSIGNMENT TRACKER
# ============================================================

class AccountAssignmentTracker:

    FINGERPRINT_FIELDS = (
        "id",
        "platform",
        "broker",
        "mode",
        "login",
        "server",
        "symbol",
        "desired_state",
        "risk_settings",
        "live_trading_allowed",
        "credential_ready",
        "credential_version",
        "telemetry_recent",
        "broker_connected",
        "entries_enabled",
    )

    def __init__(self):
        self.accounts: dict[
            int, dict[str, Any]
        ] = {}

        self.fingerprints: dict[
            int, str
        ] = {}

        self.lock = threading.RLock()

    @classmethod
    def _fingerprint(
        cls,
        account: dict[str, Any],
    ) -> str:

        safe_fields = {
            field: sanitize_data(
                account.get(field)
            )
            for field in cls.FINGERPRINT_FIELDS
        }

        encoded = json.dumps(
            safe_fields,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            default=str,
        ).encode("utf-8")

        return hashlib.sha256(
            encoded
        ).hexdigest()

    def update(
        self,
        accounts: list[dict[str, Any]],
    ) -> None:

        new_accounts = {}
        new_fingerprints = {}

        for account in accounts:
            account_id = account.get("id")

            if not safe_integer(
                account_id,
                minimum=1,
            ):
                continue

            safe_account = sanitize_data(account)

            new_accounts[account_id] = safe_account

            new_fingerprints[account_id] = (
                self._fingerprint(safe_account)
            )

        with self.lock:
            previous_ids = set(self.accounts)
            current_ids = set(new_accounts)

            for account_id in sorted(
                current_ids - previous_ids
            ):
                logger.info(
                    "Account assigned: ID=%s",
                    account_id,
                )

            for account_id in sorted(
                previous_ids - current_ids
            ):
                logger.warning(
                    "Account assignment removed: ID=%s",
                    account_id,
                )

            for account_id in sorted(
                current_ids & previous_ids
            ):
                if (
                    self.fingerprints.get(account_id)
                    != new_fingerprints.get(account_id)
                ):
                    logger.info(
                        "Account configuration changed: ID=%s",
                        account_id,
                    )

            self.accounts = new_accounts
            self.fingerprints = new_fingerprints

    def snapshot(self) -> list[dict[str, Any]]:
        with self.lock:
            return [
                dict(account)
                for account in self.accounts.values()
            ]

    def account_ids(self) -> list[int]:
        with self.lock:
            return sorted(self.accounts)

    def count(self) -> int:
        with self.lock:
            return len(self.accounts)


# ============================================================
# WORKER SERVICE
# ============================================================

class GoldScalperWorker:

    def __init__(self):
        self.backend = BackendClient()

        self.assignments = AccountAssignmentTracker()

        self.stop_event = threading.Event()

        self.last_heartbeat = 0.0
        self.last_assignment_poll = 0.0

        self.failure_count = 0

    def startup(self) -> None:
        logger.info(
            "Starting Gold Scalper worker %s",
            WORKER_ID,
        )

        logger.info(
            "Machine: %s",
            platform.node(),
        )

        logger.info(
            "Agent version: %s",
            AGENT_VERSION,
        )

        logger.info(
            "Configured capacity: %s",
            WORKER_CAPACITY,
        )

        heartbeat_result = self.backend.heartbeat()

        self.last_heartbeat = time.monotonic()

        logger.info(
            "Backend authentication successful. Capacity=%s",
            heartbeat_result.get("capacity", "unknown"),
        )

        self.refresh_assignments()

    def heartbeat_cycle(self) -> None:
        now = time.monotonic()

        if (
            now - self.last_heartbeat
            < HEARTBEAT_INTERVAL
        ):
            return

        result = self.backend.heartbeat()

        self.last_heartbeat = now

        logger.info(
            "Worker heartbeat accepted. Capacity=%s",
            result.get("capacity", "unknown"),
        )

    def refresh_assignments(self) -> None:
        accounts = self.backend.assigned_accounts()

        self.assignments.update(accounts)

        self.last_assignment_poll = time.monotonic()

        logger.info(
            "Assigned MT5 accounts: %s",
            self.assignments.count(),
        )

    def assignment_cycle(self) -> None:
        now = time.monotonic()

        if (
            now - self.last_assignment_poll
            < ASSIGNMENT_INTERVAL
        ):
            return

        self.refresh_assignments()

    def run(self) -> None:
        try:
            self.startup()

            logger.info(
                "Worker communication service is running."
            )

            while not self.stop_event.is_set():
                try:
                    self.heartbeat_cycle()
                    self.assignment_cycle()

                    self.failure_count = 0

                except AuthenticationError:
                    logger.critical(
                        "Worker authentication rejected. "
                        "Stopping worker."
                    )

                    self.stop_event.set()

                except BackendError:
                    self.failure_count += 1

                    logger.exception(
                        "Backend communication failure."
                    )

                except Exception:
                    self.failure_count += 1

                    logger.exception(
                        "Unexpected worker cycle failure."
                    )

                delay = min(
                    POLL_SECONDS * (
                        2 ** min(
                            self.failure_count,
                            4,
                        )
                    ),
                    120,
                )

                self.stop_event.wait(delay)

        finally:
            self.shutdown()

    def stop(self, *_args: Any) -> None:
        logger.info(
            "Worker shutdown requested."
        )

        self.stop_event.set()

    def shutdown(self) -> None:
        logger.info(
            "Stopping Gold Scalper worker."
        )

        try:
            self.backend.close()

        except Exception:
            logger.exception(
                "Error closing backend connection."
            )

        logger.info(
            "Worker service stopped."
        )


# ============================================================
# ENTRY POINT
# ============================================================

def main() -> int:
    if os.name != "nt":
        print(
            "This worker must run on Windows.",
            file=sys.stderr,
        )
        return 2

    parser = argparse.ArgumentParser(
        description="Gold Scalper Windows worker"
    )

    parser.add_argument(
        "--enroll",
        action="store_true",
        help="Enroll this Windows worker with Render.",
    )

    args = parser.parse_args()

    if psutil is None:
        print(
            "Install psutil before starting the worker.",
            file=sys.stderr,
        )
        return 2

    try:
        validate_configuration(
            enrollment_mode=args.enroll
        )

        if args.enroll:
            backend = BackendClient()

            try:
                backend.enroll()

            finally:
                backend.close()

            return 0

        worker = GoldScalperWorker()

        signal.signal(
            signal.SIGINT,
            worker.stop,
        )

        if hasattr(signal, "SIGTERM"):
            signal.signal(
                signal.SIGTERM,
                worker.stop,
            )

        worker.run()

        return 0

    except ConfigurationError as exc:
        logger.error(
            "Worker configuration: %s",
            str(exc),
        )
        return 1

    except AuthenticationError:
        logger.error(
            "Worker authentication failed."
        )
        return 1

    except Exception:
        logger.exception(
            "Worker startup failed."
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
