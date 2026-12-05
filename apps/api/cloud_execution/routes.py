
"""
Gold Scalper AI — Central Windows Execution Worker API
File: apps/api/cloud_execution/routes.py

Architecture:
- Render hosts the central backend.
- The owner's Windows PC runs the execution worker.
- The worker manages isolated MT5 terminal sessions.
- Customer accounts are assigned to registered workers.
- Customers control their accounts through the website.
- Customers do not install or attach an EA.

Security:
- Broker passwords are never returned by these routes.
- Encrypted credentials are only checked for availability here.
- EA tokens are not used by this execution architecture.
- Account access is enforced by owner_account.
- Worker status is read from the Agent database model.

Important:
- This module does not itself execute trades.
- The worker and strategy engine must implement MT5 execution.
- A fresh worker heartbeat does not prove that every MT5
  terminal or broker connection is healthy.
"""

from __future__ import annotations

from datetime import datetime, timezone
import logging

from flask import Blueprint, jsonify
from flask_jwt_extended import jwt_required

from ..models import (
    TradingAccount,
    AccountCredential,
    AccountTelemetry,
    Agent,
)
from ..security import owner_account


logger = logging.getLogger(__name__)

bp = Blueprint(
    "cloud_execution",
    __name__,
    url_prefix="/api/cloud-execution",
)

SUPPORTED_PLATFORM = "MT5"
WORKER_HEARTBEAT_TIMEOUT_SECONDS = 90
ACCOUNT_TELEMETRY_TIMEOUT_SECONDS = 90


# ============================================================
# GENERAL HELPERS
# ============================================================

def utc_now():
    return datetime.now(timezone.utc)


def error_response(message, status_code):
    return jsonify({
        "ok": False,
        "error": message,
    }), status_code


def normalize_datetime(value):
    if value is None:
        return None

    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)

    return value.astimezone(timezone.utc)


def is_recent(timestamp, timeout_seconds):
    timestamp = normalize_datetime(timestamp)

    if timestamp is None:
        return False

    age = (utc_now() - timestamp).total_seconds()

    return 0 <= age <= timeout_seconds


def validate_mt5_account(account):
    """
    Validate the account for the central MT5 worker architecture.

    Broker names are not restricted to Exness. The broker must
    still be an MT5-supported broker in the actual worker.
    """

    if account.is_deleted:
        raise ValueError("account_is_deleted")

    platform = str(
        account.platform or ""
    ).strip().upper()

    if platform != SUPPORTED_PLATFORM:
        raise ValueError("mt5_accounts_only")

    broker = str(
        account.broker or ""
    ).strip()

    if not broker:
        raise ValueError("broker_required")

    login = str(
        account.login or ""
    ).strip()

    if not login or not login.isdigit():
        raise ValueError("valid_mt5_login_required")

    server = str(
        account.server or ""
    ).strip()

    if not server:
        raise ValueError("exact_mt5_server_required")

    mode = str(
        account.mode or ""
    ).strip().lower()

    if mode not in {"demo", "live"}:
        raise ValueError("account_mode_must_be_demo_or_live")

    return {
        "platform": SUPPORTED_PLATFORM,
        "broker": broker,
        "login": login,
        "server": server,
        "mode": mode,
    }


def get_active_credential(account_id):
    """
    Check whether a usable encrypted MT5 password exists.

    This function never decrypts or returns the password.
    """

    credential = AccountCredential.query.filter_by(
        account_id=account_id,
        revoked=False,
    ).first()

    if credential is None:
        return None

    credential_type = str(
        getattr(
            credential,
            "credential_type",
            "PASSWORD",
        ) or "PASSWORD"
    ).strip().upper()

    if credential_type != "PASSWORD":
        return None

    if not credential.password_ciphertext:
        return None

    return credential


def get_account_telemetry(account_id):
    return AccountTelemetry.query.filter_by(
        account_id=account_id
    ).first()


def get_assigned_worker(account):
    if not account.agent_id:
        return None

    return Agent.query.filter_by(
        agent_id=account.agent_id
    ).first()


def worker_connection_status(worker):
    if worker is None:
        return {
            "assigned": False,
            "worker_id": None,
            "worker_status": "NOT_ASSIGNED",
            "heartbeat_online": False,
            "last_heartbeat": None,
            "hostname": None,
            "capacity": None,
            "metrics": {},
        }

    heartbeat_online = is_recent(
        worker.last_seen,
        WORKER_HEARTBEAT_TIMEOUT_SECONDS,
    )

    stored_status = str(
        worker.status or "OFFLINE"
    ).upper()

    online = (
        stored_status == "ONLINE"
        and heartbeat_online
    )

    return {
        "assigned": True,
        "worker_id": worker.agent_id,
        "worker_status": "ONLINE" if online else "OFFLINE",
        "heartbeat_online": heartbeat_online,
        "last_heartbeat": (
            worker.last_seen.isoformat()
            if worker.last_seen else None
        ),
        "hostname": worker.hostname,
        "capacity": worker.capacity,
        "metrics": worker.metrics or {},
    }


def account_connection_status(account):
    """
    Report worker and account telemetry separately.

    A worker heartbeat alone does not mean the customer's MT5
    terminal is connected to its broker.
    """

    worker = get_assigned_worker(account)
    worker_status = worker_connection_status(worker)

    telemetry = get_account_telemetry(account.id)

    telemetry_recent = bool(
        telemetry is not None
        and is_recent(
            telemetry.updated_at,
            ACCOUNT_TELEMETRY_TIMEOUT_SECONDS,
        )
    )

    broker_connected = bool(
        telemetry is not None
        and telemetry_recent
        and telemetry.connected_to_broker
    )

    if account.is_deleted:
        state = "ACCOUNT_REMOVED"

    elif worker is None:
        state = "WORKER_NOT_ASSIGNED"

    elif not worker_status["heartbeat_online"]:
        state = "WORKER_OFFLINE"

    elif not telemetry_recent:
        state = "ACCOUNT_TELEMETRY_STALE"

    elif not broker_connected:
        state = "BROKER_DISCONNECTED"

    else:
        state = "CONNECTED"

    return {
        "execution_platform": "MT5",
        "execution_type": "CENTRAL_WINDOWS_WORKER",
        "worker": worker_status,
        "account_telemetry_recent": telemetry_recent,
        "broker_connected": broker_connected,
        "connection_state": state,
    }


def public_account_status(account):
    telemetry = get_account_telemetry(account.id)

    result = {
        "account_id": account.id,
        "broker": account.broker,
        "platform": account.platform,
        "login": account.login,
        "server": account.server,
        "mode": account.mode,
        "symbol": account.symbol,
        "desired_state": account.desired_state,
        "actual_state": account.actual_state,
        "is_deleted": bool(account.is_deleted),
        "connection": account_connection_status(account),
        "telemetry": None,
    }

    if telemetry is not None:
        result["telemetry"] = {
            "balance": str(telemetry.balance),
            "equity": str(telemetry.equity),
            "free_margin": str(telemetry.free_margin),
            "floating_pnl": str(telemetry.floating_pnl),
            "open_positions_count": (
                telemetry.open_positions_count
            ),
            "active_symbol": telemetry.active_symbol,
            "entries_enabled": bool(
                telemetry.entries_enabled
            ),
            "connected_to_broker": bool(
                telemetry.connected_to_broker
            ),
            "updated_at": (
                telemetry.updated_at.isoformat()
                if telemetry.updated_at else None
            ),
        }

    return result


# ============================================================
# PREPARE CENTRAL WORKER EXECUTION
# ============================================================

@bp.post("/accounts/<int:account_id>/provision")
@jwt_required()
@owner_account
def provision_account(account):
    """
    Prepare an MT5 account for the central Windows worker.

    This endpoint does not install an EA, create a VPS, or
    start trading. It verifies that the account has the
    prerequisites for worker assignment.
    """

    try:
        account_info = validate_mt5_account(account)

    except ValueError as exc:
        return error_response(str(exc), 400)

    credential = get_active_credential(account.id)

    if credential is None:
        return error_response(
            "active_encrypted_mt5_password_required",
            409,
        )

    worker = get_assigned_worker(account)

    if worker is None:
        return jsonify({
            "ok": False,
            "error": "execution_worker_not_assigned",
            "message": (
                "The account is registered, but no Windows "
                "execution worker has been assigned yet."
            ),
            "account_id": account.id,
            "account": account_info,
            "worker": None,
        }), 409

    worker_status = worker_connection_status(worker)

    if not worker_status["heartbeat_online"]:
        return jsonify({
            "ok": False,
            "error": "execution_worker_offline",
            "account_id": account.id,
            "worker": worker_status,
        }), 409

    return jsonify({
        "ok": True,
        "message": "central_mt5_worker_setup_ready",
        "architecture": "CENTRAL_WINDOWS_WORKER",
        "account": {
            "account_id": account.id,
            "broker": account_info["broker"],
            "platform": account_info["platform"],
            "login": account_info["login"],
            "server": account_info["server"],
            "mode": account_info["mode"],
            "symbol": account.symbol,
        },
        "worker": worker_status,
        "credential": {
            "configured": True,
            "version": credential.version,
            "password_returned": False,
        },
        "execution": {
            "desired_state": account.desired_state,
            "started_by_this_request": False,
            "ea_installation_required": False,
            "customer_vps_required": False,
        },
        "setup_requirements": [
            "The owner must run the registered Windows worker.",
            "The worker must have access to the MT5 terminal software.",
            "The worker must establish an isolated terminal session "
            "for this trading account.",
            "The worker must retrieve credentials through its "
            "authenticated worker API.",
            "The worker must verify the broker login, server, "
            "and demo or real account mode.",
            "The worker must reconcile existing broker positions "
            "before starting the trading engine.",
        ],
        "connection": account_connection_status(account),
    }), 200


# ============================================================
# ACCOUNT / WORKER STATUS
# ============================================================

@bp.get("/accounts/<int:account_id>/status")
@jwt_required()
@owner_account
def account_machine_status(account):
    """
    Report the account's central worker and broker status.

    No claim is made that the MT5 terminal is healthy merely
    because the Windows worker itself is online.
    """

    try:
        validate_mt5_account(account)

    except ValueError as exc:
        return error_response(str(exc), 400)

    return jsonify({
        "ok": True,
        "architecture": "CENTRAL_WINDOWS_WORKER",
        "account": public_account_status(account),
    }), 200


# ============================================================
# REFRESH STATUS
# ============================================================

@bp.post("/accounts/<int:account_id>/refresh-status")
@jwt_required()
@owner_account
def refresh_machine_status(account):
    """
    Return the latest worker heartbeat and account telemetry.

    This endpoint does not contact the customer's broker directly.
    The worker is responsible for updating the database.
    """

    try:
        validate_mt5_account(account)

        return jsonify({
            "ok": True,
            "message": "worker_status_refreshed",
            "account": public_account_status(account),
        }), 200

    except ValueError as exc:
        return error_response(str(exc), 400)

    except Exception:
        logger.exception(
            "Could not refresh worker status for account %s",
            account.id,
        )

        return error_response(
            "worker_status_refresh_failed",
            500,
        )


# ============================================================
# SHARED WORKER PROTECTION
# ============================================================

@bp.delete("/accounts/<int:account_id>/machine")
@jwt_required()
@owner_account
def delete_account_machine(account):
    """
    Workers are shared execution machines, not individual
    customer machines.

    Removing a customer account must not delete the owner's
    shared Windows worker or affect other assigned accounts.
    """

    try:
        validate_mt5_account(account)

    except ValueError as exc:
        return error_response(str(exc), 400)

    return error_response(
        "shared_execution_worker_cannot_be_deleted_from_account",
        409,
    )


# ============================================================
# HEALTH
# ============================================================

@bp.get("/health")
def cloud_execution_health():
    return jsonify({
        "service": "gold-scalper-central-execution",
        "status": "online",
        "architecture": "CENTRAL_WINDOWS_WORKER",
        "backend": "RENDER",
        "execution_platform": "MT5",
        "supported_account_modes": [
            "demo",
            "live",
        ],
        "customer_ea_installation_required": False,
        "customer_vps_required": False,
        "automatic_worker_provisioning": False,
        "worker_health_verified_by": "AUTHENTICATED_HEARTBEAT",
        "trading_execution": (
            "PERFORMED_BY_REGISTERED_WINDOWS_WORKER"
        ),
    }), 200
