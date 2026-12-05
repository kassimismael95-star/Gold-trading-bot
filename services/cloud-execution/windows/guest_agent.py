
"""
GOLD SCALPER AI
File: services/cloud_execution/windows/guest_agent.py

WINDOWS EXECUTION WORKER - BACKEND COMMUNICATION

Responsibilities:
- Enroll this Windows worker with the backend.
- Authenticate using its individual worker identity and secret.
- Send periodic heartbeats.
- Retrieve assigned MT5 accounts.
- Detect assignment and configuration changes.
- Prepare secure credential retrieval for the future MT5 runtime.
- Never log or persist broker passwords.
- Shut down cleanly.

IMPORTANT:
This is the worker communication layer.
It does not yet execute trades or run the original MQL5 strategy.
Execution remains disabled until the isolated MT5 runtime is integrated.
"""

from __future__ import annotations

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

BACKEND_URL = os.getenv(
    "GOLD_SCALPER_BACKEND_URL",
    "",
).strip().rstrip("/")

WORKER_ID = os.getenv(
    "GOLD_SCALPER_WORKER_ID",
    "",
).strip()

WORKER_SECRET = os.getenv(
    "GOLD_SCALPER_WORKER_SECRET",
    "",
).strip()

ENROLLMENT_SECRET = os.getenv(
    "GOLD_SCALPER_ENROLLMENT_SECRET",
    "",
).strip()

WORKER_CAPACITY = int(
    os.getenv("GOLD_SCALPER_WORKER_CAPACITY", "5")
)

POLL_SECONDS = max(
    5,
    int(os.getenv("GOLD_SCALPER_POLL_SECONDS", "15")),
)

HEARTBEAT_INTERVAL = max(
    10,
    int(os.getenv("GOLD_SCALPER_HEARTBEAT_SECONDS", "20")),
)

ASSIGNMENT_INTERVAL = max(
    10,
    int(os.getenv("GOLD_SCALPER_ASSIGNMENT_SECONDS", "15")),
)

REQUEST_TIMEOUT = (
    5,
    20,
)

AGENT_VERSION = "2.1.0"

MAX_RESPONSE_BYTES = 2_000_000

# Deliberately false until the isolated MT5 runtime
# and strategy execution have been integrated and tested.
EXECUTION_RUNTIME_READY = False

USER_AGENT = f"GoldScalperWorker/{AGENT_VERSION}"


# ============================================================
# LOGGING
# ============================================================

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format=(
        "%(asctime)s %(levelname)s "
        "[GoldScalperWorker] %(message)s"
    ),
    handlers=[logging.StreamHandler(sys.stdout)],
)

logger = logging.getLogger("gold_scalper.worker")


# ============================================================
# EXCEPTIONS
# ============================================================

class WorkerError(Exception):
    """Base worker exception."""


class ConfigurationError(WorkerError):
    """Invalid worker configuration."""


class BackendError(WorkerError):
    """Backend communication failed."""


class AuthenticationError(BackendError):
    """Worker authentication failed."""


class RuntimeNotReadyError(WorkerError):
    """Execution runtime is not ready."""


# ============================================================
# CONFIGURATION VALIDATION
# ============================================================

def validate_configuration() -> None:
    if not BACKEND_URL:
        raise ConfigurationError(
            "GOLD_SCALPER_BACKEND_URL is required"
        )

    parsed = urlparse(BACKEND_URL)

    if parsed.scheme != "https":
        raise ConfigurationError(
            "Backend URL must use HTTPS"
        )

    if not parsed.netloc:
        raise ConfigurationError(
            "Backend URL is invalid"
        )

    if parsed.username or parsed.password:
        raise ConfigurationError(
            "Backend URL must not contain embedded credentials"
        )

    if not re.fullmatch(
        r"[A-Za-z0-9._-]{1,80}",
        WORKER_ID,
    ):
        raise ConfigurationError(
            "Invalid GOLD_SCALPER_WORKER_ID"
        )

    if not WORKER_SECRET:
        raise ConfigurationError(
            "GOLD_SCALPER_WORKER_SECRET is required"
        )

    if not 1 <= WORKER_CAPACITY <= 100:
        raise ConfigurationError(
            "Worker capacity must be between 1 and 100"
        )


# ============================================================
# BACKEND CLIENT
# ============================================================

class BackendClient:
    """
    Authenticated HTTP client for the Gold Scalper backend.

    Broker credentials are never written to disk.
    The client never logs request or response bodies.
    """

    def __init__(self):
        self.session = requests.Session()

        self.session.headers.update({
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        })

        self.worker_secret = WORKER_SECRET

    @staticmethod
    def _url(path: str) -> str:
        if not path.startswith("/"):
            raise ValueError("API path must begin with '/'")

        return BACKEND_URL + path

    def _authenticated_headers(self) -> dict[str, str]:
        if not self.worker_secret:
            raise AuthenticationError(
                "Worker secret is not configured"
            )

        return {
            "X-Worker-ID": WORKER_ID,
            "X-Worker-Secret": self.worker_secret,
        }

    def _check_response(
        self,
        response: requests.Response,
    ) -> dict[str, Any]:

        if len(response.content) > MAX_RESPONSE_BYTES:
            raise BackendError(
                "Backend response exceeded the size limit"
            )

        if response.status_code in (401, 403):
            raise AuthenticationError(
                "Worker authentication was rejected"
            )

        if response.status_code >= 400:
            error_code = "backend_error"

            try:
                body = response.json()

                if isinstance(body, dict):
                    candidate = body.get("error")

                    if isinstance(candidate, str):
                        error_code = candidate[:100]

            except (ValueError, requests.RequestException):
                pass

            raise BackendError(
                f"Backend returned HTTP "
                f"{response.status_code}: {error_code}"
            )

        try:
            result = response.json()

        except ValueError as exc:
            raise BackendError(
                "Backend returned invalid JSON"
            ) from exc

        if not isinstance(result, dict):
            raise BackendError(
                "Backend response must be a JSON object"
            )

        return result

    def _request(
        self,
        method: str,
        path: str,
        *,
        authenticated: bool = True,
        **kwargs,
    ) -> dict[str, Any]:

        headers = dict(kwargs.pop("headers", {}) or {})

        if authenticated:
            headers.update(
                self._authenticated_headers()
            )

        try:
            response = self.session.request(
                method=method,
                url=self._url(path),
                headers=headers,
                timeout=REQUEST_TIMEOUT,
                **kwargs,
            )

        except requests.RequestException as exc:
            # Do not include request objects, headers,
            # response bodies, or credentials in the log.
            raise BackendError(
                "Could not communicate with backend"
            ) from exc

        try:
            return self._check_response(response)

        finally:
            response.close()

    # --------------------------------------------------------
    # INITIAL ENROLLMENT
    # --------------------------------------------------------

    def enroll(self) -> None:
        """
        Enroll this worker once.

        The backend must return a worker secret.
        The secret is displayed once for secure installation.
        """

        if not ENROLLMENT_SECRET:
            raise ConfigurationError(
                "Set GOLD_SCALPER_ENROLLMENT_SECRET "
                "for initial enrollment"
            )

        result = self._request(
            "POST",
            "/api/agent/register",
            authenticated=False,
            json={
                "worker_id": WORKER_ID,
                "hostname": platform.node(),
                "capacity": WORKER_CAPACITY,
                "agent_version": AGENT_VERSION,
            },
            headers={
                "X-Worker-Enrollment-Secret":
                    ENROLLMENT_SECRET,
            },
        )

        secret = result.get("worker_secret")

        if (
            not isinstance(secret, str)
            or len(secret) < 30
        ):
            raise BackendError(
                "Backend did not return a valid worker secret"
            )

        print()
        print("=" * 65)
        print("GOLD SCALPER WORKER ENROLLMENT SUCCESSFUL")
        print("Save this secret securely. It will not be shown again.")
        print("=" * 65)
        print(secret)
        print("=" * 65)
        print()

        raise ConfigurationError(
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
                "agent_version": AGENT_VERSION,
                "metrics": collect_metrics(),
            },
        )

    # --------------------------------------------------------
    # ACCOUNT ASSIGNMENTS
    # --------------------------------------------------------

    def assigned_accounts(self) -> list[dict[str, Any]]:
        result = self._request(
            "GET",
            "/api/agent/accounts",
            params={
                "worker_id": WORKER_ID,
            },
        )

        accounts = result.get("accounts")

        if not isinstance(accounts, list):
            raise BackendError(
                "Invalid assigned accounts response"
            )

        if len(accounts) > WORKER_CAPACITY:
            raise BackendError(
                "Backend assigned more accounts than "
                "the configured worker capacity"
            )

        validated = []

        for account in accounts:
            if not isinstance(account, dict):
                continue

            account_id = account.get("id")

            if (
                isinstance(account_id, bool)
                or not isinstance(account_id, int)
                or account_id <= 0
            ):
                logger.warning(
                    "Ignoring assignment with invalid account ID"
                )
                continue

            platform_name = str(
                account.get("platform", "")
            ).upper()

            if platform_name != "MT5":
                logger.warning(
                    "Ignoring unsupported platform for account %s",
                    account_id,
                )
                continue

            if account.get("is_deleted"):
                continue

            validated.append(account)

        return validated

    # --------------------------------------------------------
    # ACCOUNT CREDENTIALS
    # --------------------------------------------------------

    def account_credentials(
        self,
        account_id: int,
        *,
        runtime_ready: bool = False,
    ) -> dict[str, Any]:
        """
        Retrieve credentials only when the isolated execution
        runtime is actually ready.

        This method deliberately refuses access by default.
        The current worker does not yet have that runtime.
        """

        if not EXECUTION_RUNTIME_READY or not runtime_ready:
            raise RuntimeNotReadyError(
                "Credential retrieval is disabled until "
                "the isolated MT5 runtime is integrated"
            )

        if (
            isinstance(account_id, bool)
            or not isinstance(account_id, int)
            or account_id <= 0
        ):
            raise ValueError("Invalid account ID")

        result = self._request(
            "GET",
            f"/api/agent/accounts/{account_id}/credentials",
            params={
                "worker_id": WORKER_ID,
            },
        )

        required = (
            "account_id",
            "platform",
            "login",
            "server",
            "password",
        )

        for key in required:
            if result.get(key) in (None, ""):
                raise BackendError(
                    f"Credential response missing {key}"
                )

        if result["account_id"] != account_id:
            raise BackendError(
                "Credential account identity mismatch"
            )

        if str(result["platform"]).upper() != "MT5":
            raise BackendError(
                "Only MT5 credentials are supported"
            )

        return result

    def close(self) -> None:
        self.session.close()


# ============================================================
# SYSTEM METRICS
# ============================================================

def collect_metrics() -> dict[str, Any]:
    metrics: dict[str, Any] = {
        "cpu_count": os.cpu_count() or 1,
        "process_count": 0,
        "mt5_terminal_processes": 0,
        "active_account_count": 0,
        "connected_account_count": 0,
        "execution_runtime_ready": EXECUTION_RUNTIME_READY,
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
            "SystemDrive",
            "C:",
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

        metrics["mt5_terminal_processes"] = terminal_count

    except Exception:
        logger.warning(
            "Some system metrics could not be collected"
        )

    return metrics


# ============================================================
# ACCOUNT ASSIGNMENT TRACKER
# ============================================================

class AccountAssignmentTracker:
    """
    Tracks account assignments in memory.

    No account passwords or credential responses are stored here.
    """

    def __init__(self):
        self.accounts: dict[int, dict[str, Any]] = {}
        self.fingerprints: dict[int, str] = {}

    @staticmethod
    def _fingerprint(account: dict[str, Any]) -> str:
        """
        Fingerprint only non-secret assignment information.
        """

        safe_fields = {
            "id": account.get("id"),
            "platform": account.get("platform"),
            "mode": account.get("mode"),
            "broker": account.get("broker"),
            "server": account.get("server"),
            "is_deleted": account.get("is_deleted"),
            "settings": account.get("settings"),
        }

        try:
            encoded = json.dumps(
                safe_fields,
                sort_keys=True,
                separators=(",", ":"),
                default=str,
            ).encode("utf-8")

        except (TypeError, ValueError):
            encoded = repr(safe_fields).encode("utf-8")

        return hashlib.sha256(encoded).hexdigest()

    def update(
        self,
        accounts: list[dict[str, Any]],
    ) -> None:

        new_accounts: dict[int, dict[str, Any]] = {}
        new_fingerprints: dict[int, str] = {}

        for account in accounts:
            account_id = account.get("id")

            if (
                isinstance(account_id, bool)
                or not isinstance(account_id, int)
            ):
                continue

            platform_name = str(
                account.get("platform", "")
            ).upper()

            if platform_name != "MT5":
                continue

            if account.get("is_deleted"):
                continue

            new_accounts[account_id] = account

            new_fingerprints[account_id] = (
                self._fingerprint(account)
            )

        previous_ids = set(self.accounts)
        current_ids = set(new_accounts)

        for account_id in sorted(
            current_ids - previous_ids
        ):
            account = new_accounts[account_id]

            logger.info(
                "Account assigned: ID=%s, mode=%s, broker=%s",
                account_id,
                account.get("mode"),
                account.get("broker"),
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
        return list(self.accounts.values())

    def account_ids(self) -> list[int]:
        return sorted(self.accounts.keys())

    def count(self) -> int:
        return len(self.accounts)


# ============================================================
# WORKER SERVICE
# ============================================================

class GoldScalperWorker:

    def __init__(self):
        self.backend = BackendClient()

        self.assignments = AccountAssignmentTracker()

        # Event is set while the worker is running.
        # Clearing it requests shutdown.
        self.stop_event = threading.Event()

        self.last_heartbeat = 0.0
        self.last_assignment_poll = 0.0

    # --------------------------------------------------------
    # STARTUP
    # --------------------------------------------------------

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

        logger.info(
            "Execution runtime ready: %s",
            EXECUTION_RUNTIME_READY,
        )

        # Initial authentication and heartbeat.
        self.backend.heartbeat()

        self.last_heartbeat = time.monotonic()

        logger.info(
            "Backend authentication successful"
        )

        # Initial account assignment retrieval.
        self.refresh_assignments()

    # --------------------------------------------------------
    # HEARTBEAT CYCLE
    # --------------------------------------------------------

    def heartbeat_cycle(self) -> None:
        now = time.monotonic()

        if (
            now - self.last_heartbeat
            < HEARTBEAT_INTERVAL
        ):
            return

        self.backend.heartbeat()

        self.last_heartbeat = now

        logger.info(
            "Worker heartbeat accepted"
        )

    # --------------------------------------------------------
    # ASSIGNMENT CYCLE
    # --------------------------------------------------------

    def refresh_assignments(self) -> None:
        accounts = self.backend.assigned_accounts()

        self.assignments.update(accounts)

        self.last_assignment_poll = time.monotonic()

        logger.info(
            "Assigned MT5 accounts: %s",
            self.assignments.count(),
        )

        # Credentials are deliberately not retrieved here.
        # The isolated MT5 runtime must request them only
        # after it is initialized and ready.

    def assignment_cycle(self) -> None:
        now = time.monotonic()

        if (
            now - self.last_assignment_poll
            < ASSIGNMENT_INTERVAL
        ):
            return

        self.refresh_assignments()

    # --------------------------------------------------------
    # MAIN LOOP
    # --------------------------------------------------------

    def run(self) -> None:
        self.startup()

        logger.info(
            "Worker service is running"
        )

        while not self.stop_event.is_set():
            try:
                self.heartbeat_cycle()
                self.assignment_cycle()

            except AuthenticationError:
                logger.critical(
                    "Worker authentication failed. "
                    "Stopping worker."
                )

                self.stop_event.set()

            except BackendError as exc:
                logger.error(
                    "Backend communication failed: %s",
                    str(exc),
                )

            except requests.RequestException:
                logger.exception(
                    "Backend network request failed"
                )

            except Exception:
                logger.exception(
                    "Unexpected worker cycle failure"
                )

            # Correctly wait between cycles.
            # A shutdown signal interrupts this wait.
            self.stop_event.wait(POLL_SECONDS)

        self.shutdown()

    # --------------------------------------------------------
    # SHUTDOWN REQUEST
    # --------------------------------------------------------

    def stop(self, *_args) -> None:
        logger.info(
            "Worker shutdown requested"
        )

        self.stop_event.set()

    # --------------------------------------------------------
    # SHUTDOWN
    # --------------------------------------------------------

    def shutdown(self) -> None:
        logger.info(
            "Stopping Gold Scalper worker"
        )

        try:
            self.backend.close()

        except Exception:
            logger.exception(
                "Error closing backend connection"
            )

        logger.info(
            "Worker service stopped"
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

    if psutil is None:
        print(
            "Install psutil before starting the worker.",
            file=sys.stderr,
        )
        return 2

    try:
        validate_configuration()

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

    except AuthenticationError as exc:
        logger.error(
            "Worker authentication failed: %s",
            str(exc),
        )
        return 1

    except Exception:
        logger.exception(
            "Worker startup failed"
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
