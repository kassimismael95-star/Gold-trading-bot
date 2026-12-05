
"""
GOLD SCALPER AI
File: services/cloud_execution/windows/guest_agent.py

Windows execution-worker control service.

Responsibilities:
- Enroll this Windows PC with the Gold Scalper backend.
- Authenticate using its individual worker identity and secret.
- Send worker heartbeats.
- Retrieve accounts assigned to this worker.
- Detect account assignment and configuration changes.
- Retrieve credentials only when the execution runtime is ready.
- Never save customer broker passwords to disk or logs.

IMPORTANT:
This version implements worker-to-backend communication.
It does not place trades or claim to run the original strategy.
Trading remains disabled until the isolated MT5 execution runtime
and verified strategy implementation are integrated.
"""

from __future__ import annotations

import hashlib
import logging
import os
import platform
import re
import signal
import sys
import threading
import time
from typing import Any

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

REQUEST_TIMEOUT = 20

AGENT_VERSION = "2.0.0"

# Trading is intentionally disabled in this stage.
EXECUTION_RUNTIME_READY = False

MAX_RESPONSE_BYTES = 2_000_000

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
    pass


class ConfigurationError(WorkerError):
    pass


class BackendError(WorkerError):
    pass


class AuthenticationError(BackendError):
    pass


# ============================================================
# VALIDATION
# ============================================================

def validate_configuration() -> None:
    if not BACKEND_URL:
        raise ConfigurationError(
            "GOLD_SCALPER_BACKEND_URL is required"
        )

    if not BACKEND_URL.startswith("https://"):
        raise ConfigurationError(
            "Backend URL must use HTTPS"
        )

    if not re.fullmatch(
        r"[A-Za-z0-9._-]{1,80}",
        WORKER_ID,
    ):
        raise ConfigurationError(
            "Invalid GOLD_SCALPER_WORKER_ID"
        )

    if WORKER_CAPACITY < 1 or WORKER_CAPACITY > 100:
        raise ConfigurationError(
            "Worker capacity must be between 1 and 100"
        )


# ============================================================
# BACKEND CLIENT
# ============================================================

class BackendClient:

    def __init__(self):
        self.session = requests.Session()

        self.session.headers.update({
            "User-Agent": (
                f"GoldScalperWorker/{AGENT_VERSION}"
            ),
            "Accept": "application/json",
        })

        self.worker_secret = WORKER_SECRET

    def _url(self, path: str) -> str:
        return BACKEND_URL + path

    def _check_response(self, response):
        if len(response.content) > MAX_RESPONSE_BYTES:
            raise BackendError(
                "Backend response exceeded size limit"
            )

        if response.status_code == 401:
            raise AuthenticationError(
                "Worker authentication failed"
            )

        if response.status_code >= 400:
            try:
                body = response.json()
                error = body.get("error", "backend_error")
            except Exception:
                error = "backend_error"

            raise BackendError(
                f"Backend returned HTTP "
                f"{response.status_code}: {error}"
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

    def _authenticated_headers(self) -> dict:
        if not self.worker_secret:
            raise AuthenticationError(
                "Worker secret is not configured"
            )

        return {
            "X-Worker-ID": WORKER_ID,
            "X-Worker-Secret": self.worker_secret,
        }

    def enroll(self) -> None:
        """
        Register this worker once.

        The backend returns the worker secret only once.
        The secret is displayed once for secure installation.
        """

        if not ENROLLMENT_SECRET:
            raise ConfigurationError(
                "Worker is not enrolled. "
                "Set GOLD_SCALPER_ENROLLMENT_SECRET "
                "for initial enrollment."
            )

        response = self.session.post(
            self._url("/api/agent/register"),
            json={
                "worker_id": WORKER_ID,
                "hostname": platform.node(),
                "capacity": WORKER_CAPACITY,
                "agent_version": AGENT_VERSION,
            },
            headers={
                "X-Worker-Enrollment-Secret": (
                    ENROLLMENT_SECRET
                ),
            },
            timeout=REQUEST_TIMEOUT,
        )

        result = self._check_response(response)

        secret = result.get("worker_secret")

        if not isinstance(secret, str) or len(secret) < 30:
            raise BackendError(
                "Backend did not return a valid worker secret"
            )

        logger.critical(
            "WORKER ENROLMENT SUCCESSFUL. "
            "Copy the worker secret below into "
            "GOLD_SCALPER_WORKER_SECRET. "
            "It will not be displayed again."
        )

        print()
        print("=" * 65)
        print("GOLD SCALPER WORKER SECRET - SAVE SECURELY")
        print(secret)
        print("=" * 65)
        print()

        raise ConfigurationError(
            "Enrollment complete. Set "
            "GOLD_SCALPER_WORKER_SECRET and restart."
        )

    def heartbeat(self) -> dict:
        metrics = collect_metrics()

        response = self.session.post(
            self._url("/api/agent/heartbeat"),
            json={
                "worker_id": WORKER_ID,
                "hostname": platform.node(),
                "metrics": metrics,
            },
            headers=self._authenticated_headers(),
            timeout=REQUEST_TIMEOUT,
        )

        return self._check_response(response)

    def assigned_accounts(self) -> list[dict]:
        response = self.session.get(
            self._url("/api/agent/accounts"),
            params={
                "worker_id": WORKER_ID,
            },
            headers=self._authenticated_headers(),
            timeout=REQUEST_TIMEOUT,
        )

        result = self._check_response(response)

        accounts = result.get("accounts")

        if not isinstance(accounts, list):
            raise BackendError(
                "Invalid assigned accounts response"
            )

        return [
            item for item in accounts
            if isinstance(item, dict)
        ]

    def account_credentials(
        self,
        account_id: int,
    ) -> dict:
        """
        Retrieve credentials for an assigned account.

        Never log the returned object.
        Never write the password to a local file.
        """

        if isinstance(account_id, bool) or not isinstance(
            account_id, int
        ):
            raise ValueError("Invalid account ID")

        response = self.session.get(
            self._url(
                f"/api/agent/accounts/{account_id}/credentials"
            ),
            params={
                "worker_id": WORKER_ID,
            },
            headers=self._authenticated_headers(),
            timeout=REQUEST_TIMEOUT,
        )

        result = self._check_response(response)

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

    def close(self):
        self.session.close()


# ============================================================
# SYSTEM METRICS
# ============================================================

def collect_metrics() -> dict:
    metrics = {
        "cpu_count": os.cpu_count() or 1,
        "process_count": 0,
        "mt5_terminal_processes": 0,
        "active_account_count": 0,
        "connected_account_count": 0,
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

        disk = psutil.disk_usage(
            os.environ.get("SystemDrive", "C:") + "\\"
        )

        metrics["disk_free_bytes"] = int(
            disk.free
        )

        terminal_count = 0

        for process in psutil.process_iter(
            ["name"]
        ):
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
            "Some system metrics could not be collected"
        )

    return metrics


# ============================================================
# ACCOUNT ASSIGNMENT TRACKER
# ============================================================

class AccountAssignmentTracker:

    def __init__(self):
        self.accounts: dict[int, dict] = {}

    def update(
        self,
        accounts: list[dict],
    ) -> None:

        new_accounts = {}

        for account in accounts:
            account_id = account.get("id")

            if isinstance(account_id, bool) or not isinstance(
                account_id, int
            ):
                continue

            platform_name = str(
                account.get("platform", "")
            ).upper()

            if platform_name != "MT5":
                logger.error(
                    "Ignoring unsupported platform "
                    "for account %s",
                    account_id,
                )
                continue

            if account.get("is_deleted"):
                continue

            new_accounts[account_id] = account

        previous_ids = set(self.accounts)
        current_ids = set(new_accounts)

        for account_id in sorted(
            current_ids - previous_ids
        ):
            account = new_accounts[account_id]

            logger.info(
                "Account assigned: ID=%s, mode=%s, "
                "broker=%s",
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

        self.accounts = new_accounts

    def snapshot(self) -> list[dict]:
        return list(self.accounts.values())


# ============================================================
# WORKER SERVICE
# ============================================================

class GoldScalperWorker:

    def __init__(self):
        self.backend = BackendClient()

        self.assignments = (
            AccountAssignmentTracker()
        )

        self.running = threading.Event()
        self.running.set()

        self.last_heartbeat = 0.0
        self.last_assignment_poll = 0.0

        self.heartbeat_interval = 20
        self.assignment_interval = 15

    def startup(self):
        logger.info(
            "Starting Gold Scalper worker %s",
            WORKER_ID,
        )

        logger.info(
            "Machine: %s",
            platform.node(),
        )

        logger.info(
            "Execution runtime ready: %s",
            EXECUTION_RUNTIME_READY,
        )

        self.backend.heartbeat()

        logger.info(
            "Backend authentication successful"
        )

    def heartbeat_cycle(self):
        now = time.monotonic()

        if (
            now - self.last_heartbeat
            < self.heartbeat_interval
        ):
            return

        self.backend.heartbeat()

        self.last_heartbeat = now

        logger.info(
            "Worker heartbeat accepted"
        )

    def assignment_cycle(self):
        now = time.monotonic()

        if (
            now - self.last_assignment_poll
            < self.assignment_interval
        ):
            return

        accounts = self.backend.assigned_accounts()

        self.assignments.update(accounts)

        self.last_assignment_poll = now

        logger.info(
            "Assigned MT5 accounts: %s",
            len(self.assignments.snapshot()),
        )

        # Important:
        # Account credentials are NOT retrieved here.
        # They will be retrieved by the isolated MT5
        # account runtime after that runtime is integrated.
        #
        # This prevents customer passwords being fetched
        # into a worker that cannot yet use them safely.

    def run(self):
        self.startup()

        while self.running.is_set():
            try:
                self.heartbeat_cycle()
                self.assignment_cycle()

            except AuthenticationError:
                logger.critical(
                    "Worker authentication failed. "
                    "Check the worker ID and secret."
                )
                self.running.clear()

            except BackendError as exc:
                logger.error(
                    "Backend communication error: %s",
                    str(exc),
                )

            except requests.RequestException:
                logger.exception(
                    "Network connection to backend failed"
                )

            except Exception:
                logger.exception(
                    "Unexpected worker cycle failure"
                )

            self.running.wait(POLL_SECONDS)

        self.shutdown()

    def stop(self, *_args):
        logger.info(
            "Worker shutdown requested"
        )
        self.running.clear()

    def shutdown(self):
        logger.info(
            "Stopping worker service"
        )

        self.backend.close()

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

    except Exception:
        logger.exception(
            "Worker startup failed"
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
