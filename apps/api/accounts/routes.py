
"""
Gold Scalper AI — Trading Account Commands

Customer commands are stored in the database and consumed by the
authenticated execution worker.

Supported commands:
    START
    STOP
    CLOSE_ALL
    SETTINGS

Licence checks apply to new trading entries. They must not prevent
management or closure of positions that are already open.
"""

from flask import Blueprint, jsonify, request, current_app
from flask_jwt_extended import jwt_required

from ..extensions import db
from ..models import AccountCredential, Command
from ..security import owner_account, current_user
from ..security.audit_service import record_audit
from ..licences.service import can_start_new_entries


bp = Blueprint(
    "accounts",
    __name__,
    url_prefix="/api/accounts",
)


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


def _json_object():
    """Return a JSON object or None."""
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else None


def _account_is_deleted(account):
    return bool(getattr(account, "is_deleted", False))


def _active_credential_exists(account_id):
    return AccountCredential.query.filter_by(
        account_id=account_id,
        revoked=False,
    ).first() is not None


def _validate_settings(account, payload):
    """Validate and merge the supported account settings."""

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
        except (TypeError, ValueError, OverflowError):
            return None, (
                jsonify(
                    error="invalid_setting_value",
                    key="max_positions",
                ),
                400,
            )

        if (
            not number.is_integer()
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


@bp.post("/<int:account_id>/commands")
@jwt_required()
@owner_account
def command(account):
    """Queue a customer command for the assigned execution worker."""

    data = _json_object()

    if data is None:
        return jsonify(error="invalid_request_body"), 400

    name = data.get("command")

    if not isinstance(name, str):
        return jsonify(error="invalid_command"), 400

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

    # --------------------------------------------------------
    # START: require an active direct licence and credentials.
    # Both DEMO and REAL account modes are supported.
    # --------------------------------------------------------

    if name == "START":

        mode = str(account.mode or "").strip().lower()

        if mode not in {"demo", "live"}:
            return jsonify(
                error="invalid_account_mode"
            ), 409

        if not can_start_new_entries(account.owner_id):
            return jsonify(
                error="active_licence_required"
            ), 403

        if not _active_credential_exists(account.id):
            return jsonify(
                error="active_account_credentials_required"
            ), 409

        # A worker must be assigned before trading can start.
        if not account.agent_id:
            return jsonify(
                error="execution_worker_not_assigned"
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
    # Desired state
    # --------------------------------------------------------

    if name == "START":
        account.desired_state = "RUNNING"

    elif name in {"STOP", "CLOSE_ALL"}:
        account.desired_state = "STOPPED"

    # --------------------------------------------------------
    # Queue command
    # --------------------------------------------------------

    row = Command(
        account_id=account.id,
        command=name,
        payload=payload,
        status="PENDING",
    )

    db.session.add(row)

    user = current_user()

    record_audit(
        action="account.command.queued",
        actor_user_id=user.id if user else None,
        target_type="trading_account",
        target_id=account.id,
        details={
            "command": name,
        },
        remote_addr=request.remote_addr,
    )

    try:
        db.session.commit()

    except Exception:
        db.session.rollback()

        current_app.logger.exception(
            "Could not queue account command"
        )

        return jsonify(
            error="command_queue_failed"
        ), 500

    return jsonify(
        command_id=row.id,
        status=row.status,
        desired_state=account.desired_state,
    ), 202
