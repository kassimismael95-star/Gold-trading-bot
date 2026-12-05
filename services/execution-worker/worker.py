
"""
GOLD SCALPER AI
File: services/execution-worker/worker.py

DISTRIBUTED WINDOWS EXECUTION WORKER

Architecture:

    Render API
       |
       +---- Windows Computer 1 / Worker A
       |          |
       |          +---- Assigned MT5 accounts
       |
       +---- Windows Computer 2 / Worker B
       |          |
       |          +---- Assigned MT5 accounts
       |
       +---- Windows Computer 3 / Worker C
                  |
                  +---- Assigned MT5 accounts

Responsibilities:
    - Register this computer with Render.
    - Authenticate using its individual worker secret.
    - Send regular heartbeats.
    - Report hardware and process metrics.
    - Calculate a conservative recommended capacity.
    - Retrieve accounts assigned to this worker.
    - Detect account assignment changes.
    - Operate independently on multiple computers.
    - Recover automatically from temporary network failures.

IMPORTANT:
    This file is the distributed worker control plane.

    It does NOT yet:
    - Retrieve broker passwords.
    - Log into MT5.
    - Install or attach the Gold Scalper EA.
    - Execute trading commands.
    - Move accounts between workers.
    - Close or modify customer positions.

    Those functions belong to the isolated MT5 runtime
    and the central account-recovery system.

Dependencies:
    pip install requests psutil

Required environment:
    GOLD_SCALPER_API_URL
    AGENT_SHARED_SECRET       (enrollment only)
    GOLD_SCALPER_WORKER_SECRET (normal operation)

Optional environment:
    GOLD_SCALPER_WORKER_ID
    GOLD_SCALPER_MAX_CAPACITY
    GOLD_SCALPER_HEARTBEAT_SECONDS
    GOLD_SCALPER_POLL_SECONDS
    GOLD_SCALPER_REQUEST_TIMEOUT
    GOLD_SCALPER_VERIFY_TLS
"""

from __future__ import annotations

import argparse
import hashlib
import logging
import os
import platform
import re
import signal
import socket
import sys
import threading
import time
import uuid

from dataclasses import dataclass
from typing import Any, Optional

import psutil
import requests


# ============================================================
# CONFIGURATION
# ============================================================

API_URL = os.getenv(
    "GOLD_SCALPER_API_URL",
    "",
).strip().rstrip("/")

BOOTSTRAP_SECRET = os.getenv(
    "AGENT_SHARED_SECRET",
    "",
).strip()

WORKER_SECRET = os.getenv(
    "GOLD_SCALPER_WORKER_SECRET",
    "",
).strip()

CONFIGURED_WORKER_ID = os.getenv(
    "GOLD_SCALPER_WORKER_ID",
    "",
).strip()

MAX_CAPACITY = int(
    os.getenv(
        "GOLD_SCALPER_MAX_CAPACITY",
        "20",
    )
)

HEARTBEAT_SECONDS = int(
    os.getenv(
        "GOLD_SCALPER_HEARTBEAT_SECONDS",
        "20",
    )
)

POLL_SECONDS = int(
    os.getenv(
        "GOLD_SCALPER_POLL_SECONDS",
        "15",
    )
)

REQUEST_TIMEOUT = int(
    os.getenv(
        "GOLD_SCALPER_REQUEST_TIMEOUT",
        "15",
    )
)

VERIFY_TLS = (
    os.getenv(
        "GOLD_SCALPER_VERIFY_TLS",
        "true",
    ).strip().lower() != "false"
)

MAX_WORKER_CAPACITY = 1000

WORKER_ID_PATTERN = re.compile(
    r"^[A-Za-z0-9._-]{1,80}$"
)

API_MAX_RESPONSE_BYTES = 2_000_000

USER_AGENT = "GoldScalper-DistributedWorker/1.0"


# ============================================================
# LOGGING
# ============================================================

logging.basicConfig(
    level=os.getenv(
        "LOG_LEVEL",
        "INFO",
    ).upper(),
    format=(
        "%(asctime)s %(levelname)s "
        "[GoldScalperWorker] %(message)s"
    ),
    handlers=[
        logging.StreamHandler(sys.stdout)
    ],
)

logger = logging.getLogger(
    "gold_scalper.execution_worker"
)


# ============================================================
# EXCEPTIONS
# ============================================================

class WorkerError(Exception):
    pass


class WorkerConfigurationError(WorkerError):
    pass


class WorkerAuthenticationError(WorkerError):
    pass


class WorkerAPIError(WorkerError):
    pass


class WorkerEnrollmentError(WorkerError):
    pass


# ============================================================
# WORKER IDENTITY
# ============================================================

def generate_worker_id() -> str:
    """
    Generate a stable worker identifier from the
    computer hostname and network interface identifier.

    Operators can override it using:
        GOLD_SCALPER_WORKER_ID
    """

    hostname = socket.gethostname().strip()

    safe_hostname = re.sub(
        r"[^A-Za-z0-9_-]",
        "-",
        hostname,
    )

    safe_hostname = safe_hostname[:45].strip("-")

    if not safe_hostname:
        safe_hostname = "windows-worker"

    node_identity = str(uuid.getnode())

    digest = hashlib.sha256(
        node_identity.encode("utf-8")
    ).hexdigest()[:10]

    return (
        f"gsw-{safe_hostname}-{digest}"
    )


def get_worker_id() -> str:

    worker_id = (
        CONFIGURED_WORKER_ID
        or generate_worker_id()
    )

    if not WORKER_ID_PATTERN.fullmatch(worker_id):
        raise WorkerConfigurationError(
            "Invalid GOLD_SCALPER_WORKER_ID."
        )

    return worker_id


# ============================================================
# CONFIGURATION MODEL
# ============================================================

@dataclass(frozen=True)
class WorkerConfig:

    api_url: str

    worker_id: str

    worker_secret: str = ""

    bootstrap_secret: str = ""

    max_capacity: int = MAX_CAPACITY

    heartbeat_seconds: int = HEARTBEAT_SECONDS

    poll_seconds: int = POLL_SECONDS

    request_timeout: int = REQUEST_TIMEOUT

    verify_tls: bool = VERIFY_TLS

    def __post_init__(self) -> None:

        api_url = str(
            self.api_url
        ).strip().rstrip("/")

        worker_id = str(
            self.worker_id
        ).strip()

        if not api_url:
            raise ValueError(
                "GOLD_SCALPER_API_URL is required."
            )

        if not (
            api_url.startswith("https://")
            or api_url.startswith("http://127.0.0.1")
            or api_url.startswith("http://localhost")
        ):
            raise ValueError(
                "API URL must use HTTPS outside localhost."
            )

        if not WORKER_ID_PATTERN.fullmatch(worker_id):
            raise ValueError(
                "Invalid worker identifier."
            )

        if not 1 <= self.max_capacity <= MAX_WORKER_CAPACITY:
            raise ValueError(
                "Worker capacity must be between 1 and 1000."
            )

        if self.heartbeat_seconds < 5:
            raise ValueError(
                "Heartbeat interval must be at least 5 seconds."
            )

        if self.poll_seconds < 5:
            raise ValueError(
                "Account polling interval must be at least 5 seconds."
            )

        if self.request_timeout < 3:
            raise ValueError(
                "Request timeout must be at least 3 seconds."
            )

        object.__setattr__(
            self,
            "api_url",
            api_url,
        )

        object.__setattr__(
            self,
            "worker_id",
            worker_id,
        )


# ============================================================
# CONFIGURATION VALIDATION
# ============================================================

def validate_environment(
    enrollment: bool = False,
) -> WorkerConfig:

    if not API_URL:
        raise WorkerConfigurationError(
            "GOLD_SCALPER_API_URL is required."
        )

    if enrollment:

        if not BOOTSTRAP_SECRET:
            raise WorkerConfigurationError(
                "AGENT_SHARED_SECRET is required for enrollment."
            )

    else:

        if not WORKER_SECRET:
            raise WorkerConfigurationError(
                "GOLD_SCALPER_WORKER_SECRET is required."
            )

    return WorkerConfig(
        api_url=API_URL,
        worker_id=get_worker_id(),
        worker_secret=WORKER_SECRET,
        bootstrap_secret=BOOTSTRAP_SECRET,
    )


# ============================================================
# API CLIENT
# ============================================================

class BackendClient:

    def __init__(
        self,
        config: WorkerConfig,
    ):

        self.config = config

        self.session = requests.Session()

        self.session.headers.update({
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        })

        if config.worker_secret:

            self.session.headers.update({
                "X-Worker-ID": config.worker_id,
                "X-Worker-Secret": config.worker_secret,
            })

    # --------------------------------------------------------
    # REQUEST
    # --------------------------------------------------------

    def request(
        self,
        method: str,
        path: str,
        *,
        payload: Optional[dict] = None,
        enrollment: bool = False,
    ) -> dict[str, Any]:

        url = (
            self.config.api_url
            + path
        )

        headers = {}

        if enrollment:

            headers["X-Worker-Enrollment-Secret"] = (
                self.config.bootstrap_secret
            )

        try:

            response = self.session.request(
                method=method,
                url=url,
                json=payload,
                headers=headers,
                timeout=self.config.request_timeout,
                verify=self.config.verify_tls,
                allow_redirects=False,
                stream=True,
            )

        except requests.RequestException as exc:

            raise WorkerAPIError(
                "Could not communicate with the backend."
            ) from exc

        try:

            if response.status_code in (401, 403):

                raise WorkerAuthenticationError(
                    "Worker authentication failed. "
                    "Check the worker identity and secret."
                )

            if response.status_code >= 300:

                raise WorkerAPIError(
                    f"Backend request failed with HTTP "
                    f"{response.status_code}."
                )

            content_length = response.headers.get(
                "Content-Length"
            )

            if content_length:

                try:
                    declared_size = int(content_length)
                except ValueError:
                    raise WorkerAPIError(
                        "Invalid backend response size."
                    )

                if declared_size > API_MAX_RESPONSE_BYTES:
                    raise WorkerAPIError(
                        "Backend response is too large."
                    )

            chunks = []
            received = 0

            for chunk in response.iter_content(
                chunk_size=65536
            ):

                if not chunk:
                    continue

                received += len(chunk)

                if received > API_MAX_RESPONSE_BYTES:
                    raise WorkerAPIError(
                        "Backend response exceeded size limit."
                    )

                chunks.append(chunk)

            raw = b"".join(chunks)

            if not raw:
                return {}

            try:

                result = requests.models.complexjson.loads(
                    raw.decode("utf-8")
                )

            except Exception as exc:

                raise WorkerAPIError(
                    "Backend returned invalid JSON."
                ) from exc

            if not isinstance(result, dict):
                raise WorkerAPIError(
                    "Backend response must be a JSON object."
                )

            return result

        finally:

            response.close()

    # --------------------------------------------------------
    # ENROLLMENT
    # --------------------------------------------------------

    def enroll(self) -> str:

        result = self.request(
            "POST",
            "/api/agent/register",
            payload={
                "worker_id": self.config.worker_id,
                "hostname": socket.gethostname(),
            },
            enrollment=True,
        )

        worker_id = result.get("worker_id")
        worker_secret = result.get("worker_secret")

        if worker_id != self.config.worker_id:
            raise WorkerEnrollmentError(
                "Backend returned an unexpected worker identity."
            )

        if not isinstance(worker_secret, str) or len(worker_secret) < 32:
            raise WorkerEnrollmentError(
                "Backend did not return a valid worker secret."
            )

        return worker_secret

    # --------------------------------------------------------
    # HEARTBEAT
    # --------------------------------------------------------

    def heartbeat(
        self,
        metrics: dict[str, Any],
    ) -> dict[str, Any]:

        return self.request(
            "POST",
            "/api/agent/heartbeat",
            payload={
                "worker_id": self.config.worker_id,
                "hostname": socket.gethostname(),
                "metrics": metrics,
            },
        )

    # --------------------------------------------------------
    # ASSIGNED ACCOUNTS
    # --------------------------------------------------------

    def get_assigned_accounts(self) -> list[dict[str, Any]]:

        result = self.request(
            "GET",
            "/api/agent/accounts",
        )

        accounts = result.get("accounts", [])

        if not isinstance(accounts, list):
            raise WorkerAPIError(
                "Backend returned an invalid account list."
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
                continue

            if str(account.get("platform", "")).upper() != "MT5":
                continue

            validated.append(account)

        return validated

    def close(self) -> None:
        self.session.close()


# ============================================================
# HARDWARE METRICS
# ============================================================

class HardwareMonitor:

    def __init__(self):

        self.hostname = socket.gethostname()

        self.cpu_count = max(
            1,
            psutil.cpu_count(logical=True) or 1,
        )

        self.total_memory = (
            psutil.virtual_memory().total
        )

        self.total_disk = self._disk_total()

    @staticmethod
    def _disk_total() -> int:

        try:

            usage = psutil.disk_usage(
                os.getenv("SystemDrive", "C:") + "\\"
            )

            return usage.total

        except Exception:

            return 0

    # --------------------------------------------------------
    # PROCESS COUNT
    # --------------------------------------------------------

    @staticmethod
    def process_counts() -> tuple[int, int]:

        process_count = 0
        mt5_count = 0

        for process in psutil.process_iter(
            attrs=["name"]
        ):

            try:

                name = (
                    process.info.get("name")
                    or ""
                ).lower()

                process_count += 1

                if name in {
                    "terminal64.exe",
                    "terminal.exe",
                }:
                    mt5_count += 1

            except (
                psutil.NoSuchProcess,
                psutil.AccessDenied,
            ):
                continue

        return process_count, mt5_count

    # --------------------------------------------------------
    # RECOMMENDED CAPACITY
    # --------------------------------------------------------

    def recommended_capacity(
        self,
        maximum: int,
    ) -> int:

        memory = psutil.virtual_memory()

        available_gb = (
            memory.available
            / (1024 ** 3)
        )

        # Conservative initial estimates.
        # Actual limits must be measured in DEMO testing.
        cpu_capacity = max(
            1,
            self.cpu_count * 2,
        )

        memory_capacity = max(
            1,
            int(available_gb / 1.0),
        )

        return max(
            1,
            min(
                maximum,
                cpu_capacity,
                memory_capacity,
            ),
        )

    # --------------------------------------------------------
    # COMPLETE METRICS
    # --------------------------------------------------------

    def collect(
        self,
        maximum_capacity: int,
        active_accounts: int = 0,
    ) -> dict[str, Any]:

        memory = psutil.virtual_memory()

        disk_free = 0

        try:

            disk_free = psutil.disk_usage(
                os.getenv("SystemDrive", "C:") + "\\"
            ).free

        except Exception:
            pass

        process_count, mt5_count = (
            self.process_counts()
        )

        return {
            "cpu_count": self.cpu_count,
            "cpu_percent": round(
                psutil.cpu_percent(interval=0.2),
                2,
            ),
            "memory_total_bytes": int(
                memory.total
            ),
            "memory_available_bytes": int(
                memory.available
            ),
            "memory_percent": round(
                memory.percent,
                2,
            ),
            "process_count": process_count,
            "disk_free_bytes": int(
                disk_free
            ),
            "recommended_capacity": (
                self.recommended_capacity(
                    maximum_capacity
                )
            ),
            "mt5_terminal_processes": mt5_count,
            "active_account_count": int(
                active_accounts
            ),
            "connected_account_count": 0,
        }


# ============================================================
# ACCOUNT ASSIGNMENT TRACKER
# ============================================================

class AssignmentTracker:

    def __init__(self):

        self._lock = threading.RLock()

        self._accounts: dict[int, dict] = {}

    def update(
        self,
        accounts: list[dict],
    ) -> dict[str, list[int]]:

        new_accounts = {
            account["id"]: account
            for account in accounts
        }

        with self._lock:

            previous_ids = set(
                self._accounts
            )

            current_ids = set(
                new_accounts
            )

            added = sorted(
                current_ids - previous_ids
            )

            removed = sorted(
                previous_ids - current_ids
            )

            updated = []

            for account_id in (
                previous_ids & current_ids
            ):

                old = self._accounts[account_id]
                new = new_accounts[account_id]

                if (
                    old.get("desired_state")
                    != new.get("desired_state")
                    or old.get("credential_version")
                    != new.get("credential_version")
                    or old.get("ea_token_version")
                    != new.get("ea_token_version")
                ):

                    updated.append(account_id)

            self._accounts = new_accounts

            return {
                "added": added,
                "removed": removed,
                "updated": sorted(updated),
            }

    def count(self) -> int:

        with self._lock:
            return len(self._accounts)

    def snapshot(self) -> list[dict]:

        with self._lock:
            return list(
                self._accounts.values()
            )

    def clear(self) -> None:

        with self._lock:
            self._accounts.clear()


# ============================================================
# DISTRIBUTED WORKER
# ============================================================

class DistributedWorker:

    def __init__(
        self,
        config: WorkerConfig,
    ):

        self.config = config

        self.backend = BackendClient(
            config
        )

        self.hardware = HardwareMonitor()

        self.assignments = AssignmentTracker()

        self.stop_event = threading.Event()

        self.last_heartbeat = 0.0
        self.last_account_poll = 0.0

        self.consecutive_failures = 0

        logger.info(
            "Worker initialized."
        )

        logger.info(
            "Worker ID: %s",
            config.worker_id,
        )

        logger.info(
            "Computer: %s",
            socket.gethostname(),
        )

        logger.info(
            "CPU cores: %s",
            self.hardware.cpu_count,
        )

        logger.info(
            "Memory GB: %.2f",
            self.hardware.total_memory
            / (1024 ** 3),
        )

    # --------------------------------------------------------
    # HEARTBEAT
    # --------------------------------------------------------

    def send_heartbeat(self) -> bool:

        metrics = self.hardware.collect(
            maximum_capacity=self.config.max_capacity,
            active_accounts=self.assignments.count(),
        )

        try:

            self.backend.heartbeat(
                metrics
            )

            self.last_heartbeat = time.monotonic()

            logger.debug(
                "Heartbeat accepted. Recommended capacity: %s",
                metrics["recommended_capacity"],
            )

            return True

        except WorkerAuthenticationError:
            raise

        except WorkerError:

            logger.exception(
                "Heartbeat failed."
            )

            return False

    # --------------------------------------------------------
    # ACCOUNT ASSIGNMENTS
    # --------------------------------------------------------

    def poll_accounts(self) -> bool:

        try:

            accounts = (
                self.backend.get_assigned_accounts()
            )

            changes = self.assignments.update(
                accounts
            )

            self.last_account_poll = time.monotonic()

            if changes["added"]:

                logger.info(
                    "New account assignments received: %s",
                    changes["added"],
                )

            if changes["removed"]:

                logger.warning(
                    "Account assignments removed: %s",
                    changes["removed"],
                )

            if changes["updated"]:

                logger.info(
                    "Account assignment settings changed: %s",
                    changes["updated"],
                )

            logger.debug(
                "Current assigned accounts: %s",
                self.assignments.count(),
            )

            return True

        except WorkerAuthenticationError:
            raise

        except WorkerError:

            logger.exception(
                "Could not retrieve account assignments."
            )

            return False

    # --------------------------------------------------------
    # ONE WORKER CYCLE
    # --------------------------------------------------------

    def run_once(self) -> bool:

        success = True

        now = time.monotonic()

        if (
            now - self.last_heartbeat
            >= self.config.heartbeat_seconds
        ):

            if not self.send_heartbeat():
                success = False

        if (
            now - self.last_account_poll
            >= self.config.poll_seconds
        ):

            if not self.poll_accounts():
                success = False

        if success:

            self.consecutive_failures = 0

        else:

            self.consecutive_failures += 1

        return success

    # --------------------------------------------------------
    # MAIN LOOP
    # --------------------------------------------------------

    def run(self) -> None:

        logger.info(
            "Distributed worker starting."
        )

        logger.info(
            "Worker is ready to communicate with Render."
        )

        while not self.stop_event.is_set():

            try:

                self.run_once()

            except WorkerAuthenticationError:

                logger.critical(
                    "Worker authentication failed. "
                    "Stopping until credentials are corrected."
                )

                break

            except Exception:

                self.consecutive_failures += 1

                logger.exception(
                    "Unexpected worker cycle failure."
                )

            if self.consecutive_failures >= 10:

                logger.error(
                    "Repeated communication failures. "
                    "Worker will continue retrying."
                )

            self.stop_event.wait(2)

        logger.info(
            "Distributed worker stopped."
        )

        self.backend.close()

    # --------------------------------------------------------
    # STOP
    # --------------------------------------------------------

    def stop(self) -> None:

        self.stop_event.set()


# ============================================================
# SIGNAL HANDLING
# ============================================================

ACTIVE_WORKER: Optional[DistributedWorker] = None


def handle_shutdown(
    signum,
    frame,
) -> None:

    logger.info(
        "Shutdown signal received."
    )

    if ACTIVE_WORKER is not None:

        ACTIVE_WORKER.stop()


# ============================================================
# COMMAND LINE
# ============================================================

def main() -> int:

    global ACTIVE_WORKER

    parser = argparse.ArgumentParser(
        description=(
            "Gold Scalper AI Distributed Windows Worker"
        )
    )

    parser.add_argument(
        "--enroll",
        action="store_true",
        help="Register this computer with the Render backend.",
    )

    parser.add_argument(
        "--run-once",
        action="store_true",
        help="Send one heartbeat and retrieve assignments once.",
    )

    parser.add_argument(
        "--check-config",
        action="store_true",
        help="Validate worker configuration without connecting.",
    )

    args = parser.parse_args()

    try:

        if args.enroll:

            config = validate_environment(
                enrollment=True
            )

            backend = BackendClient(
                config
            )

            try:

                worker_secret = backend.enroll()

            finally:

                backend.close()

            print("")
            print("=" * 60)
            print("WORKER ENROLLMENT SUCCESSFUL")
            print("=" * 60)
            print(
                f"Worker ID: {config.worker_id}"
            )
            print("")
            print(
                "Save this secret as the environment variable:"
            )
            print("")
            print(
                "GOLD_SCALPER_WORKER_SECRET"
            )
            print("")
            print(
                "Worker secret (shown once):"
            )
            print(worker_secret)
            print("")
            print(
                "Do not share this secret or place it in source code."
            )
            print("=" * 60)

            return 0

        config = validate_environment()

        if args.check_config:

            print(
                "Worker configuration is valid."
            )

            print(
                f"Worker ID: {config.worker_id}"
            )

            print(
                f"Backend: {config.api_url}"
            )

            print(
                f"Maximum configured capacity: "
                f"{config.max_capacity}"
            )

            return 0

        worker = DistributedWorker(
            config
        )

        ACTIVE_WORKER = worker

        if args.run_once:

            success = worker.run_once()

            worker.backend.close()

            return 0 if success else 1

        signal.signal(
            signal.SIGINT,
            handle_shutdown,
        )

        if hasattr(signal, "SIGTERM"):

            signal.signal(
                signal.SIGTERM,
                handle_shutdown,
            )

        worker.run()

        return 0

    except (
        WorkerConfigurationError,
        WorkerAuthenticationError,
        WorkerEnrollmentError,
        WorkerAPIError,
    ) as exc:

        logger.error(
            "Worker startup failed: %s",
            str(exc),
        )

        return 1

    except KeyboardInterrupt:

        logger.info(
            "Worker interrupted."
        )

        if ACTIVE_WORKER is not None:
            ACTIVE_WORKER.stop()

        return 0

    except Exception:

        logger.exception(
            "Unexpected worker failure."
        )

        return 1


if __name__ == "__main__":

    raise SystemExit(
        main()
    )
