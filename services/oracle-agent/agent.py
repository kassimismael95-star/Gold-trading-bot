
"""
GOLD SCALPER AI
File: services/oracle-agent/agent.py

Oracle agent supervisor.

Responsibilities:
    - Validate agent configuration.
    - Register and authenticate the Oracle agent.
    - Report agent heartbeat and health metrics.
    - Reconcile assigned MT5 accounts.
    - Supervise account recovery.
    - Shut down cleanly when requested.

This module does not:
    - Generate trading signals.
    - Decide whether entries are allowed.
    - Place trading orders directly.
    - Manage individual trading positions.
    - Depend on MetaApi.
"""

from __future__ import annotations

import logging
import os
import signal
import socket
import threading
import time

from pathlib import Path

from config import Config
from api_client import APIClient
from terminal_launcher import TerminalLauncher
from terminal_manager import TerminalManager
from account_scheduler import AccountScheduler
from health_monitor import HealthMonitor
from recovery_manager import RecoveryManager


# ============================================================
# LOGGING
# ============================================================

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format=(
        "%(asctime)s "
        "%(levelname)s "
        "[%(name)s] "
        "%(message)s"
    ),
)

log = logging.getLogger("gold-agent")


# ============================================================
# SUPERVISOR SETTINGS
# ============================================================

DEFAULT_RETRY_SECONDS = 5.0
MAX_RETRY_SECONDS = 60.0

MIN_POLL_SECONDS = 1.0
MAX_POLL_SECONDS = 300.0


# ============================================================
# SHUTDOWN CONTROL
# ============================================================

stop_event = threading.Event()


def request_shutdown(signum=None, frame=None):
    """
    Request a graceful agent shutdown.

    Signal handlers do not perform cleanup directly.
    The main loop performs shutdown safely.
    """

    if not stop_event.is_set():
        log.info(
            "Shutdown requested"
            + (
                f" by signal {signum}"
                if signum is not None
                else ""
            )
        )

    stop_event.set()


def install_signal_handlers():
    """
    Install signal handlers when running in the main thread.
    """

    try:
        signal.signal(
            signal.SIGINT,
            request_shutdown,
        )

        signal.signal(
            signal.SIGTERM,
            request_shutdown,
        )

    except (ValueError, OSError):
        log.warning(
            "Could not install process signal handlers"
        )


# ============================================================
# ENVIRONMENT VALIDATION
# ============================================================

def required_directory(variable_name):
    """
    Read and validate a required directory environment variable.
    """

    value = os.getenv(variable_name, "").strip()

    if not value:
        raise RuntimeError(
            f"{variable_name} must be configured"
        )

    path = Path(value).expanduser()

    if not path.exists():
        raise RuntimeError(
            f"{variable_name} does not exist: {path}"
        )

    if not path.is_dir():
        raise RuntimeError(
            f"{variable_name} must point to a directory"
        )

    return str(path.resolve())


def required_command(variable_name):
    """
    Validate a required command configuration.

    The command is passed unchanged to the existing launcher.
    """

    value = os.getenv(variable_name, "").strip()

    if not value:
        raise RuntimeError(
            f"{variable_name} must be configured"
        )

    return value


def validate_poll_interval(value):
    try:
        interval = float(value)
    except (TypeError, ValueError, OverflowError):
        raise RuntimeError(
            "Configured poll interval must be numeric"
        )

    if not MIN_POLL_SECONDS <= interval <= MAX_POLL_SECONDS:
        raise RuntimeError(
            "Configured poll interval must be between "
            f"{MIN_POLL_SECONDS} and {MAX_POLL_SECONDS} seconds"
        )

    return interval


# ============================================================
# BACKOFF
# ============================================================

def next_retry_delay(current_delay):
    """
    Calculate bounded exponential retry delay.
    """

    try:
        delay = float(current_delay)
    except (TypeError, ValueError, OverflowError):
        delay = DEFAULT_RETRY_SECONDS

    if delay <= 0:
        delay = DEFAULT_RETRY_SECONDS

    return min(
        MAX_RETRY_SECONDS,
        delay * 2.0,
    )


# ============================================================
# AGENT INITIALIZATION
# ============================================================

def initialize_agent():
    """
    Validate configuration and construct Oracle components.

    Existing component APIs are preserved.
    """

    cfg = Config.validate()

    agent_id = (
        str(cfg.agent_id).strip()
        if cfg.agent_id
        else socket.gethostname()
    )

    if not agent_id:
        raise RuntimeError(
            "Oracle agent ID could not be determined"
        )

    workspace = str(cfg.workspace).strip()

    if not workspace:
        raise RuntimeError(
            "Oracle agent workspace is required"
        )

    if not cfg.secret:
        raise RuntimeError(
            "Oracle API secret is required"
        )

    api_base_url = str(cfg.api_base_url).strip()

    if not api_base_url.startswith(
        ("http://", "https://")
    ):
        raise RuntimeError(
            "Oracle API base URL must use HTTP or HTTPS"
        )

    poll_interval = validate_poll_interval(
        cfg.poll_seconds
    )

    install_root = required_directory(
        "MT5_INSTALL_DIR"
    )

    ea_source = required_directory(
        "EA_SOURCE_DIR"
    )

    metaeditor_command = required_command(
        "METAEDITOR_COMMAND"
    )

    launch_command = os.getenv(
        "MT5_LAUNCH_COMMAND",
        "",
    ).strip()

    # --------------------------------------------------------
    # API CLIENT
    # --------------------------------------------------------

    api = APIClient(
        api_base_url,
        cfg.secret,
    )

    # Register or verify the agent's assigned secret.
    api.ensure_agent_secret(
        agent_id,
        workspace,
        cfg.secret,
        cfg.agent_secret,
    )

    # --------------------------------------------------------
    # TERMINAL MANAGEMENT
    # --------------------------------------------------------

    launcher = TerminalLauncher(
        install_root,
        launch_command,
    )

    terminals = TerminalManager(
        launcher
    )

    # --------------------------------------------------------
    # ACCOUNT SCHEDULER
    # --------------------------------------------------------

    scheduler = AccountScheduler(
        api,
        agent_id,
        workspace,
        terminals,
        install_root,
        ea_source,
    )

    # --------------------------------------------------------
    # HEALTH AND RECOVERY
    # --------------------------------------------------------

    health = HealthMonitor()
    recovery = RecoveryManager()

    return {
        "config": cfg,
        "agent_id": agent_id,
        "api": api,
        "scheduler": scheduler,
        "health": health,
        "recovery": recovery,
        "poll_interval": poll_interval,
        "metaeditor_command": metaeditor_command,
    }


# ============================================================
# HEARTBEAT
# ============================================================

def report_heartbeat(api, health, agent_id):
    """
    Collect and report health metrics.

    A heartbeat failure does not prevent account recovery
    from being attempted during the same supervisor cycle.
    """

    metrics = health.check()

    if not isinstance(metrics, dict):
        raise RuntimeError(
            "Health monitor returned invalid metrics"
        )

    api.heartbeat(
        agent_id,
        socket.gethostname(),
        metrics,
    )

    return metrics


# ============================================================
# ACCOUNT RECOVERY
# ============================================================

def reconcile_accounts(recovery, scheduler):
    """
    Reconcile account assignments and terminal state.

    RecoveryManager remains responsible for its existing
    reconciliation behavior.
    """

    return recovery.reconcile(
        scheduler
    )


# ============================================================
# MAIN SUPERVISOR LOOP
# ============================================================

def run_supervisor(components):
    """
    Run the Oracle heartbeat and account recovery loop.

    Heartbeat and recovery are isolated so that failure in
    either operation does not skip the other operation.
    """

    api = components["api"]
    agent_id = components["agent_id"]
    health = components["health"]
    scheduler = components["scheduler"]
    recovery = components["recovery"]

    poll_interval = components["poll_interval"]

    heartbeat_delay = DEFAULT_RETRY_SECONDS
    recovery_delay = DEFAULT_RETRY_SECONDS

    while not stop_event.is_set():

        heartbeat_failed = False
        recovery_failed = False

        # ----------------------------------------------------
        # HEARTBEAT
        # ----------------------------------------------------

        try:
            report_heartbeat(
                api,
                health,
                agent_id,
            )

            heartbeat_delay = DEFAULT_RETRY_SECONDS

        except Exception:
            heartbeat_failed = True

            log.exception(
                "Oracle heartbeat failed; retry scheduled"
            )

        # ----------------------------------------------------
        # ACCOUNT RECOVERY
        # ----------------------------------------------------

        try:
            reconcile_accounts(
                recovery,
                scheduler,
            )

            recovery_delay = DEFAULT_RETRY_SECONDS

        except Exception:
            recovery_failed = True

            log.exception(
                "Account reconciliation failed; retry scheduled"
            )

        # ----------------------------------------------------
        # RETRY INTERVAL
        # ----------------------------------------------------

        delays = [poll_interval]

        if heartbeat_failed:
            heartbeat_delay = next_retry_delay(
                heartbeat_delay
            )

            delays.append(
                heartbeat_delay
            )

        if recovery_failed:
            recovery_delay = next_retry_delay(
                recovery_delay
            )

            delays.append(
                recovery_delay
            )

        wait_seconds = max(delays)

        # Interruptible wait allows SIGINT/SIGTERM shutdown.
        stop_event.wait(wait_seconds)


# ============================================================
# MAIN
# ============================================================

def main():
    install_signal_handlers()

    log.info(
        "Starting Gold Scalper AI Oracle agent"
    )

    components = None

    try:
        components = initialize_agent()

        log.info(
            "Oracle agent initialized: %s",
            components["agent_id"],
        )

        log.info(
            "Oracle agent workspace: %s",
            components["config"].workspace,
        )

        run_supervisor(
            components
        )

    except KeyboardInterrupt:
        request_shutdown()

    except Exception:
        log.exception(
            "Oracle agent startup or supervisor failure"
        )

        raise

    finally:
        stop_event.set()

        log.info(
            "Gold Scalper AI Oracle agent stopped"
        )


if __name__ == "__main__":
    main()
