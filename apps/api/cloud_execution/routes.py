
"""
Gold Scalper AI - Exness MT5 VPS Integration
File: apps/api/cloud_execution/routes.py

Architecture:
- Render hosts the Gold Scalper AI backend.
- Exness VPS hosts the Exness MT5 terminal and Gold Scalper EA.
- The EA communicates directly with Render through the existing
  /api/ea endpoints using its account-specific token.
- This API reports EA connection and broker status.
- Exness VPS provisioning and terminal installation are managed
  through Exness, not through this application.

Security:
- Never return broker passwords or encrypted credentials.
- Never return EA tokens through these endpoints.
- Each customer can access only their own account, unless admin.
- MT5 only. MT4 and other execution platforms are rejected.

Important:
- A heartbeat confirms EA communication, not the identity of the
  VPS provider. Exness VPS status itself cannot be verified by Render.
- Existing EA entry strategy and signal calculations are untouched.
"""

from __future__ import annotations

from datetime import datetime, timezone
import logging

from flask import Blueprint, current_app, jsonify, request
from flask_jwt_extended import jwt_required

from ..models import (
    TradingAccount,
    AccountCredential,
    AccountTelemetry,
)
from ..security import owner_account


logger = logging.getLogger(__name__)

bp = Blueprint(
    "cloud_execution",
    __name__,
    url_prefix="/api/cloud-execution",
)

SUPPORTED_BROKERS = {
    "EXNESS",
    "EXNESS.COM",
}

HEARTBEAT_TIMEOUT_SECONDS = 90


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


def is_recent(timestamp):
    timestamp = normalize_datetime(timestamp)

    if timestamp is None:
        return False

    age = (utc_now() - timestamp).total_seconds()

    return 0 <= age <= HEARTBEAT_TIMEOUT_SECONDS


def validate_exness_mt5_account(account):
    """
    Only Exness MT5 accounts are supported by this integration.
    """

    platform = str(
        account.platform or ""
    ).strip().upper()

    broker = str(
        account.broker or ""
    ).strip().upper()

    if platform != "MT5":
        raise ValueError("exness_mt5_only")

    if broker not in SUPPORTED_BROKERS:
        raise ValueError("only_exness_accounts_are_supported")

    if account.is_deleted:
        raise ValueError("account_is_deleted")

    login = str(account.login or "").strip()

    if not login.isdigit():
        raise ValueError("valid_exness_mt5_login_required")

    server = str(account.server or "").strip()

    if not server:
        raise ValueError("exact_exness_mt5_server_required")

    return {
        "platform": "MT5",
        "broker": "Exness",
        "login": login,
        "server": server,
    }


def get_active_credential(account_id):
    """
    Check that encrypted credentials exist.

    The password is never decrypted or returned by this module.
    """

    credential = AccountCredential.query.filter_by(
        account_id=account_id
    ).first()

    if credential is None:
        return None

    if getattr(credential, "revoked", False):
        return None

    if not getattr(
        credential,
        "password_ciphertext",
        None,
    ):
        return None

    return credential


def get_account_telemetry(account_id):
    return AccountTelemetry.query.filter_by(
        account_id=account_id
    ).first()


def get_public_api_url():
    """
    Use an explicitly configured public URL when available.
    Otherwise use the URL through which this request arrived.
    """

    configured = current_app.config.get(
        "PUBLIC_API_BASE_URL"
    )

    if configured:
        return str(configured).strip().rstrip("/")

    return request.url_root.rstrip("/")


def account_connection_status(account):
    """
    Determine whether the EA is currently communicating with Render.

    A fresh heartbeat and broker-connected telemetry are required
    before reporting the account as connected.
    """

    telemetry = get_account_telemetry(account.id)

    heartbeat_time = (
        telemetry.updated_at
        if telemetry is not None
        else account.last_seen
    )

    heartbeat_online = is_recent(heartbeat_time)

    broker_connected = bool(
        telemetry is not None
        and telemetry.connected_to_broker
    )

    ea_connected = (
        heartbeat_online
        and broker_connected
        and not account.is_deleted
    )

    if account.is_deleted:
        connection_state = "ACCOUNT_REMOVED"
    elif not heartbeat_online:
        connection_state = "EA_OFFLINE"
    elif not broker_connected:
        connection_state = "BROKER_DISCONNECTED"
    else:
        connection_state = "CONNECTED"

    return {
        "provider": "EXNESS",
        "execution_platform": "MT5",
        "vps_type": "EXNESS_VPS",
        "vps_provisioning_managed_by": "EXNESS",
        "vps_identity_verified": False,
        "ea_connected": ea_connected,
        "broker_connected": broker_connected,
        "heartbeat_online": heartbeat_online,
        "connection_state": connection_state,
        "last_heartbeat": (
            heartbeat_time.isoformat()
            if heartbeat_time else None
        ),
        "terminal_status": (
            "RUNNING" if heartbeat_online else "UNKNOWN"
        ),
        "broker_status": (
            "CONNECTED"
            if broker_connected and heartbeat_online
            else "NOT_CONNECTED"
        ),
    }


def public_account_status(account):
    telemetry = get_account_telemetry(account.id)

    result = {
        "account_id": account.id,
        "broker": "Exness",
        "platform": "MT5",
        "login": account.login,
        "server": account.server,
        "mode": account.mode,
        "desired_state": account.desired_state,
        "actual_state": account.actual_state,
        "is_deleted": account.is_deleted,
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
            "entries_enabled": telemetry.entries_enabled,
            "connected_to_broker": (
                telemetry.connected_to_broker
            ),
            "updated_at": (
                telemetry.updated_at.isoformat()
                if telemetry.updated_at else None
            ),
        }

    return result


# ============================================================
# PREPARE EXNESS VPS CONNECTION
# ============================================================

@bp.post("/accounts/<int:account_id>/provision")
@jwt_required()
@owner_account
def provision_account(account):
    """
    Prepare an account for use on Exness VPS.

    This does NOT create a VPS. Exness provides and manages
    the VPS. The customer must activate it through Exness.

    The existing EA connects directly to the Render API.
    """

    try:
        validate_exness_mt5_account(account)

    except ValueError as exc:
        return error_response(str(exc), 400)

    credential = get_active_credential(account.id)

    if credential is None:
        return error_response(
            "active_encrypted_exness_mt5_credential_required",
            400,
        )

    if not account.ea_token_hash:
        return error_response(
            "ea_account_token_not_configured",
            409,
        )

    if not account.ea_token_ciphertext:
        return error_response(
            "ea_account_token_not_configured",
            409,
        )

    mode = str(account.mode or "").strip().lower()

    if mode not in {"demo", "live"}:
        return error_response(
            "account_mode_must_be_demo_or_live",
            400,
        )

    api_url = get_public_api_url()

    return jsonify({
        "ok": True,
        "message": "exness_mt5_vps_setup_ready",
        "notice": (
            "No VPS was created by this application. "
            "Activate and access your Exness VPS through Exness. "
            "Run the Gold Scalper EA in its MT5 terminal and "
            "configure it to communicate with this Render API."
        ),
        "provider": "EXNESS",
        "platform": "MT5",
        "account_id": account.id,
        "ea_settings": {
            "InpApiBaseUrl": api_url,
            "InpAgentId": f"exness-vps-{account.id}",
            "InpAccountId": account.id,
            "InpRequiredAccountMode": (
                "ACCOUNT_TRADE_MODE_REAL"
                if mode == "live"
                else "ACCOUNT_TRADE_MODE_DEMO"
            ),
            "InpStartEnabled": False,
        },
        "ea_token_configured": True,
        "ea_token_notice": (
            "Use the account-specific EA token previously issued "
            "when the trading account was registered. This endpoint "
            "never reveals or regenerates that token."
        ),
        "setup_requirements": [
            "Activate the Exness VPS through Exness.",
            "Open the Exness MT5 terminal on that VPS.",
            "Log in to the matching Exness MT5 trading account.",
            "Install and attach the compiled Gold Scalper EA.",
            "Allow the Render API URL in MT5 WebRequest settings.",
            "Enter the matching account ID and EA token in the EA.",
            "Wait for a successful heartbeat before starting trading.",
        ],
        "connection": account_connection_status(account),
    }), 200


# ============================================================
# ACCOUNT / EXNESS VPS STATUS
# ============================================================

@bp.get("/accounts/<int:account_id>/status")
@jwt_required()
@owner_account
def account_machine_status(account):
    """
    Report the account's EA and broker connection status.

    Does not claim to inspect or control the Exness VPS itself.
    """

    try:
        validate_exness_mt5_account(account)

    except ValueError as exc:
        return error_response(str(exc), 400)

    return jsonify({
        "ok": True,
        "provider": "EXNESS",
        "platform": "MT5",
        "vps_type": "EXNESS_VPS",
        "vps_provisioned_by_application": False,
        "account": public_account_status(account),
    }), 200


# ============================================================
# REFRESH CONNECTION STATUS
# ============================================================

@bp.post("/accounts/<int:account_id>/refresh-status")
@jwt_required()
@owner_account
def refresh_machine_status(account):
    """
    Refresh status using the latest EA heartbeat already stored
    in the database. The EA itself reports to /api/ea/events.
    """

    try:
        validate_exness_mt5_account(account)

    except ValueError as exc:
        return error_response(str(exc), 400)

    try:
        db_status = public_account_status(account)

        return jsonify({
            "ok": True,
            "message": "connection_status_refreshed",
            "account": db_status,
        }), 200

    except Exception:
        logger.exception(
            "Could not refresh Exness MT5 status for account %s",
            account.id,
        )

        return error_response(
            "exness_mt5_status_refresh_failed",
            500,
        )


# ============================================================
# VPS DELETION PROTECTION
# ============================================================

@bp.delete("/accounts/<int:account_id>/machine")
@jwt_required()
@owner_account
def delete_account_machine(account):
    """
    The application must never pretend to delete an Exness VPS.

    VPS subscriptions and VPS deletion are managed through Exness.
    This endpoint is retained for compatibility with the old route.
    """

    try:
        validate_exness_mt5_account(account)

    except ValueError as exc:
        return error_response(str(exc), 400)

    return error_response(
        "exness_vps_is_managed_directly_through_exness",
        409,
    )


# ============================================================
# HEALTH
# ============================================================

@bp.get("/health")
def cloud_execution_health():
    """
    Public health endpoint. Contains no credentials or secrets.
    """

    return jsonify({
        "service": "gold-scalper-exness-mt5-integration",
        "status": "online",
        "provider": "EXNESS",
        "platform": "MT5",
        "vps_management": "EXNESS_MANAGED",
        "backend": "RENDER",
        "ea_communication": "DIRECT_TO_RENDER_API",
        "automatic_vps_provisioning": False,
        "supported_platforms": ["MT5"],
    }), 200
