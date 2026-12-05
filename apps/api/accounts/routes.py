
"""
Gold Scalper AI — Trading Account Commands

Customer commands are stored in the database and consumed by
the authenticated Windows MT5 execution worker.

Supported commands:
    START
    STOP
    CLOSE_ALL
    SETTINGS

Safety:
- START requires an active direct licence.
- REAL trading requires ALLOW_LIVE_TRADING=True.
- START requires valid MT5 credentials and an assigned online worker.
- STOP and CLOSE_ALL never require an active licence.
- Licence expiry must never prevent management of existing positions.
- This API never calculates signals or makes trading decisions.
"""

import math

from datetime import datetime, timezone

from flask import Blueprint, jsonify, request, current_app
from flask_jwt_extended import jwt_required

from sqlalchemy.exc import SQLAlchemyError

from ..extensions import db
from ..models import (
    Agent,
    AccountCredential,
    Command,
)
from ..security import owner_account, current_user
from ..security.audit_service import record_audit
from ..licences.service import can_start_new_entries


bp = Blueprint(
    "accounts",
    __name__,
    url_prefix="/api/accounts",
)


# ============================================================
# CONSTANTS
# ============================================================

SUPPORTED_COMMANDS = {
    "START",
    "STOP",
    "CLOSE_ALL",
    "SETTINGS",
}

DEFAULT_RISK_SETTINGS = {
    "max_positions": 0,
    "one_entry_per_m1_bar": False,
}

MAX_POSITIONS = 18
MAX_PAYLOAD_BYTES = 65536
WORKER_HEARTBEAT_TIMEOUT_SECONDS = 90


# ============================================================
# HELPERS
# ============================================================

def utcnow():
    return datetime.now(timezone.utc)


def normalize_datetime(value):
    if value is None:
        return None

    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)

    return value.astimezone(timezone.utc)


def _json_object():
    data = request.get_json(silent=True)

    return data if isinstance(data, dict) else None


def _account_is_deleted(account):
    return bool(
        getattr(account, "is_deleted", False)
    )


def _worker_is_online(worker):
    if worker is None:
        return False

    if str(worker.status or "").upper() != "ONLINE":
        return False

    last_seen = normalize_datetime(worker.last_seen)

    if last_seen is None:
        return False

    age = (
        utcnow() - last_seen
    ).total_seconds()

    return (
        0 <= age <= WORKER_HEARTBEAT_TIMEOUT_SECONDS
    )


def _get_assigned_worker(account):
    worker_id = str(
        getattr(account, "agent_id", "") or ""
    ).strip()

    if not worker_id:
        return None

    return Agent.query.filter_by(
        agent_id=worker_id
    ).first()


def _get_active_credential(account_id):
    return AccountCredential.query.filter_by(
        account_id=account_id,
        revoked=False,
    ).first()


def _credential_is_valid(credential):
    if credential is None:
        return False

    credential_type = str(
        getattr(
            credential,
            "credential_type",
            "PASSWORD",
        ) or "PASSWORD"
    ).strip().upper()

    return (
        credential_type == "PASSWORD"
        and isinstance(
            credential.password_ciphertext,
            str,
        )
        and bool(credential.password_ciphertext.strip())
    )


def _live_trading_allowed(account):
    """
    REAL mode requires an explicit global authorization switch.

    DEMO accounts do not require the live-trading switch.
    """

    mode = str(
        account.mode or ""
    ).strip().lower()

    if mode == "demo":
        return True

    if mode == "live":
        return bool(
            current_app.config.get(
                "ALLOW_LIVE_TRADING",
                False,
            )
        )

    return False


def _payload_is_safe(payload):
    if not isinstance(payload, dict):
        return False

    try:
        import json

        encoded = json.dumps(
            payload,
            allow_nan=False,
            separators=(",", ":"),
        )

        return (
            len(encoded.encode("utf-8"))
            <= MAX_PAYLOAD_BYTES
        )

    except (
        TypeError,
        ValueError,
        OverflowError,
    ):
        return False


# ============================================================
# SETTINGS VALIDATION
# ============================================================

def _validate_settings(account, payload):
    """Validate and merge supported account settings."""

    allowed = set(DEFAULT_RISK_SETTINGS)

    unsupported = set(payload.keys()) - allowed

    if unsupported:
        return None, (
            jsonify(
                error="unsupported_setting",
                keys=sorted(unsupported),
                supported=sorted(allowed),
            ),
            400,
        )

    current = dict(DEFAULT_RISK_SETTINGS)

    previous = account.risk_settings

    if isinstance(previous, dict):
        for key in current:
            if key in previous:
                current[key] = previous[key]

    if "max_positions" in payload:
        value = payload["max_positions"]

        if isinstance(value, bool):
            return None, (
                jsonify(
                    error="integer_setting_required",
                    key="max_positions",
                ),
                400,
            )

        try:
            number = float(value)

        except (
            TypeError,
            ValueError,
            OverflowError,
        ):
            return None, (
                jsonify(
                    error="invalid_setting_value",
                    key="max_positions",
                ),
                400,
            )

        if (
            not math.isfinite(number)
            or not number.is_integer()
            or number < 0
            or number > MAX_POSITIONS
        ):
            return None, (
                jsonify(
                    error="setting_out_of_range",
                    key="max_positions",
                    min=0,
                    max=MAX_POSITIONS,
                ),
                400,
            )

        current["max_positions"] = int(number)

    if "one_entry_per_m1_bar" in payload:
        value = payload["one_entry_per_m1_bar"]

        if not isinstance(value, bool):
            return None, (
                jsonify(
                    error="boolean_setting_required",
                    key="one_entry_per_m1_bar",
                ),
                400,
            )

        current["one_entry_per_m1_bar"] = value

    return current, None


# ============================================================
# COMMAND ENDPOINT
# ============================================================

@bp.post("/<int:account_id>/commands")
@jwt_required()
@owner_account
def command(account):
    """Queue a customer command for the assigned worker."""

    data = _json_object()

    if data is None:
        return jsonify(
            error="invalid_request_body"
        ), 400

    name = data.get("command")

    if not isinstance(name, str):
        return jsonify(
            error="invalid_command"
        ), 400

    name = name.strip().upper()

    if name not in SUPPORTED_COMMANDS:
        return jsonify(
            error="unsupported_command",
            supported=sorted(SUPPORTED_COMMANDS),
        ), 400

    if _account_is_deleted(account):
        return jsonify(
            error="account_is_being_removed"
        ), 409

    payload = data.get("payload", {})

    if not isinstance(payload, dict):
        return jsonify(
            error="command_payload_must_be_object"
        ), 400

    if not _payload_is_safe(payload):
        return jsonify(
            error="invalid_command_payload"
        ), 400

    # --------------------------------------------------------
    # START AUTHORIZATION
    # --------------------------------------------------------

    if name == "START":

        mode = str(
            account.mode or ""
        ).strip().lower()

        if mode not in {"demo", "live"}:
            return jsonify(
                error="invalid_account_mode"
            ), 409

        # Direct licence authorization.
        try:
            authorized = can_start_new_entries(
                account.owner_id
            )

        except Exception:
            db.session.rollback()

            current_app.logger.exception(
                "Licence authorization failed"
            )

            return jsonify(
                error="licence_authorization_unavailable"
            ), 503

        if not authorized:
            return jsonify(
                error="active_licence_required"
            ), 403

        # REAL trading requires the global safety switch.
        if mode == "live" and not _live_trading_allowed(account):
            return jsonify(
                error="live_trading_disabled",
                message=(
                    "REAL trading is disabled by the "
                    "backend safety configuration."
                ),
            ), 403

        # Validate account credentials.
        credential = _get_active_credential(
            account.id
        )

        if not _credential_is_valid(credential):
            return jsonify(
                error="active_account_credentials_required"
            ), 409

        # Validate worker assignment.
        worker = _get_assigned_worker(account)

        if worker is None:
            return jsonify(
                error="execution_worker_not_assigned"
            ), 409

        if not _worker_is_online(worker):
            return jsonify(
                error="execution_worker_offline"
            ), 409

    # --------------------------------------------------------
    # SETTINGS
    # --------------------------------------------------------

    if name == "SETTINGS":

        settings, error = _validate_settings(
            account,
            payload,
        )

        if error:
            return error

        account.risk_settings = settings
        payload = settings

    # --------------------------------------------------------
    # DESIRED STATE
    # --------------------------------------------------------

    if name == "START":
        account.desired_state = "RUNNING"

    elif name in {"STOP", "CLOSE_ALL"}:
        account.desired_state = "STOPPED"

    # --------------------------------------------------------
    # QUEUE COMMAND
    # --------------------------------------------------------

    row = Command(
        account_id=account.id,
        command=name,
        payload=payload,
        status="PENDING",
    )

    db.session.add(row)

    user = current_user()

    try:
        record_audit(
            action="account.command.queued",
            actor_user_id=(
                user.id if user else None
            ),
            target_type="trading_account",
            target_id=account.id,
            details={
                "command": name,
            },
            remote_addr=request.remote_addr,
        )

        db.session.commit()

    except SQLAlchemyError:
        db.session.rollback()

        current_app.logger.exception(
            "Could not queue account command"
        )

        return jsonify(
            error="command_queue_failed"
        ), 500

    except Exception:
        db.session.rollback()

        current_app.logger.exception(
            "Unexpected account command failure"
        )

        return jsonify(
            error="command_queue_failed"
        ), 500

    return jsonify(
        command_id=row.id,
        status=row.status,
        desired_state=account.desired_state,
    ), 202
