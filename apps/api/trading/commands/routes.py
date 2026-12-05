
"""
Gold Scalper AI — Execution Worker Command Queue and Events

Responsibilities:
- Deliver pending commands to the assigned Windows worker.
- Claim commands transactionally.
- Never automatically requeue claimed commands.
- Receive account status and telemetry events.
- Reject events from workers not assigned to the account.
- Prevent duplicate event processing.

This API does not process market ticks, calculate signals,
make entry decisions, or execute trades.

IMPORTANT:
A claimed command must be reconciled before it is retried.
A worker may have executed an action before losing connection.
"""

import json

from datetime import datetime, timezone

from flask import (
    Blueprint,
    current_app,
    request,
    jsonify,
    g,
)

from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from ...extensions import db
from ...models import (
    TradingAccount,
    Command,
    AccountEvent,
)

from ...security import worker_required


bp = Blueprint(
    "agent",
    __name__,
    url_prefix="/api/agent",
)


# ============================================================
# LIMITS AND ALLOWED VALUES
# ============================================================

MAX_EVENT_TYPE_LENGTH = 40
MAX_EVENT_KEY_LENGTH = 120
MAX_ACCOUNT_STATE_LENGTH = 20

MAX_EVENT_PAYLOAD_BYTES = 65536

WORKER_HEARTBEAT_TIMEOUT_SECONDS = 90

ALLOWED_ACCOUNT_STATES = {
    "UNKNOWN",
    "STOPPED",
    "STARTING",
    "RUNNING",
    "STOPPING",
    "ERROR",
    "DISCONNECTED",
}

ALLOWED_EVENT_TYPES = {
    "status",
    "telemetry",
    "position",
    "execution",
    "error",
}


# ============================================================
# TIME HELPERS
# ============================================================

def utcnow():
    return datetime.now(timezone.utc)


def normalize_datetime(value):
    if value is None:
        return None

    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)

    return value.astimezone(timezone.utc)


def worker_is_online(worker):
    if worker is None:
        return False

    if str(worker.status or "").upper() != "ONLINE":
        return False

    last_seen = normalize_datetime(
        worker.last_seen
    )

    if last_seen is None:
        return False

    age = (
        utcnow() - last_seen
    ).total_seconds()

    return (
        0 <= age <= WORKER_HEARTBEAT_TIMEOUT_SECONDS
    )


# ============================================================
# REQUEST HELPERS
# ============================================================

def get_worker():
    return getattr(
        g,
        "execution_worker",
        None,
    )


def get_json_object():
    data = request.get_json(silent=True)

    if not isinstance(data, dict):
        return None

    return data


def validate_account_id(value):
    if isinstance(value, bool):
        return None

    try:
        account_id = int(value)

    except (TypeError, ValueError, OverflowError):
        return None

    if account_id <= 0:
        return None

    return account_id


def validate_payload(value):
    if not isinstance(value, dict):
        return False

    try:
        serialized = json.dumps(
            value,
            allow_nan=False,
            separators=(",", ":"),
        )

        return (
            len(serialized.encode("utf-8"))
            <= MAX_EVENT_PAYLOAD_BYTES
        )

    except (
        TypeError,
        ValueError,
        OverflowError,
    ):
        return False


def normalize_event_key(value):
    if value is None:
        return None

    if not isinstance(value, str):
        return ""

    value = value.strip()

    if (
        not value
        or len(value) > MAX_EVENT_KEY_LENGTH
    ):
        return ""

    return value


def normalize_event_type(value):
    if not isinstance(value, str):
        return ""

    value = value.strip().lower()

    if (
        not value
        or len(value) > MAX_EVENT_TYPE_LENGTH
        or value not in ALLOWED_EVENT_TYPES
    ):
        return ""

    return value


def normalize_platform(account):
    value = getattr(
        account,
        "platform",
        "MT5",
    )

    if not isinstance(value, str):
        return "MT5"

    value = value.strip().upper().replace("-", "_")

    aliases = {
        "MT_4": "MT4",
        "MT_5": "MT5",
    }

    return aliases.get(value, value)


def validate_account_state(value):
    if not isinstance(value, str):
        return None

    state = value.strip().upper()

    if len(state) > MAX_ACCOUNT_STATE_LENGTH:
        return None

    if state not in ALLOWED_ACCOUNT_STATES:
        return None

    return state


# ============================================================
# AUTHENTICATED WORKER VALIDATION
# ============================================================

def validate_authenticated_worker():
    worker = get_worker()

    if worker is None:
        return None, (
            jsonify(
                error="worker_not_authenticated"
            ),
            401,
        )

    if not worker_is_online(worker):
        return None, (
            jsonify(
                error="worker_heartbeat_required",
                message=(
                    "The worker must send a recent successful "
                    "heartbeat before using this endpoint."
                ),
            ),
            409,
        )

    return worker, None


# ============================================================
# ACCOUNT OWNERSHIP
# ============================================================

def get_assigned_account(account_id, worker_id):
    return TradingAccount.query.filter_by(
        id=account_id,
        agent_id=worker_id,
        is_deleted=False,
    ).first()


# ============================================================
# EVENT DEDUPLICATION
# ============================================================

def find_existing_event(event_key):
    if not event_key:
        return None

    return AccountEvent.query.filter_by(
        event_key=event_key
    ).first()


def duplicate_event_response(existing, account_id):
    if existing.account_id != account_id:
        return jsonify(
            error="event_key_conflict"
        ), 409

    return jsonify(
        ok=True,
        duplicate=True,
        event_id=existing.id,
    ), 200


# ============================================================
# COMMAND QUEUE
# ============================================================

@bp.post("/commands/next")
@worker_required
def next_command():
    """
    Atomically claim one pending command.

    A claimed command is never automatically requeued.
    The worker must report the result through the appropriate
    event/reconciliation process.
    """

    data = get_json_object()

    if data is None:
        return jsonify(
            error="invalid_request"
        ), 400

    worker, error_response = validate_authenticated_worker()

    if error_response:
        return error_response

    worker_id = str(worker.agent_id)

    account_id = None

    if "account_id" in data:
        account_id = validate_account_id(
            data.get("account_id")
        )

        if account_id is None:
            return jsonify(
                error="invalid_account_id"
            ), 400

    try:
        query = (
            Command.query
            .join(
                TradingAccount,
                Command.account_id == TradingAccount.id,
            )
            .filter(
                TradingAccount.agent_id == worker_id,
                TradingAccount.is_deleted.is_(False),
                Command.status == "PENDING",
            )
        )

        if account_id is not None:
            query = query.filter(
                Command.account_id == account_id
            )

        command = (
            query
            .order_by(
                Command.id.asc()
            )
            .with_for_update(
                skip_locked=True
            )
            .first()
        )

        if command is None:
            db.session.commit()

            return jsonify(
                command=None
            ), 200

        # Claim and persist before returning the command.
        command.status = "CLAIMED"
        command.claimed_at = utcnow()

        db.session.add(command)

        db.session.commit()

        # Re-read account after claim.
        account = db.session.get(
            TradingAccount,
            command.account_id,
        )

        if (
            account is None
            or account.is_deleted
            or str(account.agent_id) != worker_id
        ):
            # Do not reset to PENDING.
            # The command has already been claimed.
            current_app.logger.error(
                "Claimed command has unavailable account; "
                "command_id=%s account_id=%s",
                command.id,
                command.account_id,
            )

            return jsonify(
                error="claimed_command_account_unavailable",
                command_id=command.id,
                reconciliation_required=True,
            ), 409

        return jsonify(
            command={
                "id": command.id,
                "account_id": command.account_id,
                "platform": normalize_platform(account),
                "command": command.command,
                "payload": command.payload or {},
                "claimed_at": (
                    command.claimed_at.isoformat()
                    if command.claimed_at
                    else None
                ),
            }
        ), 200

    except SQLAlchemyError:
        db.session.rollback()

        current_app.logger.exception(
            "Execution-worker command claim failed"
        )

        return jsonify(
            error="command_queue_error"
        ), 500

    except Exception:
        db.session.rollback()

        current_app.logger.exception(
            "Unexpected command queue failure"
        )

        return jsonify(
            error="command_queue_error"
        ), 500


# ============================================================
# ACCOUNT EVENTS
# ============================================================

@bp.post("/events")
@worker_required
def events():
    """
    Receive an account event from its assigned worker.

    Events are deduplicated using event_key when supplied.
    """

    data = get_json_object()

    if data is None:
        return jsonify(
            error="invalid_request"
        ), 400

    worker, error_response = validate_authenticated_worker()

    if error_response:
        return error_response

    worker_id = str(worker.agent_id)

    account_id = validate_account_id(
        data.get("account_id")
    )

    if account_id is None:
        return jsonify(
            error="invalid_account_id"
        ), 400

    account = get_assigned_account(
        account_id,
        worker_id,
    )

    if account is None:
        return jsonify(
            error="account_not_assigned_to_worker"
        ), 403

    event_type = normalize_event_type(
        data.get(
            "event_type",
            "telemetry",
        )
    )

    if not event_type:
        return jsonify(
            error="invalid_event_type"
        ), 400

    payload = data.get(
        "payload",
        {},
    )

    if not validate_payload(payload):
        return jsonify(
            error="invalid_payload"
        ), 400

    event_key = normalize_event_key(
        data.get("event_key")
    )

    if (
        data.get("event_key") is not None
        and not event_key
    ):
        return jsonify(
            error="invalid_event_key"
        ), 400

    # Validate state before inserting anything.
    state = None

    if event_type == "status":
        state = validate_account_state(
            payload.get(
                "state",
                "UNKNOWN",
            )
        )

        if state is None:
            return jsonify(
                error="invalid_account_state"
            ), 400

    try:
        # Return an existing event rather than processing it again.
        if event_key:
            existing = find_existing_event(
                event_key
            )

            if existing is not None:
                return duplicate_event_response(
                    existing,
                    account.id,
                )

        row = AccountEvent(
            account_id=account.id,
            event_type=event_type,
            payload=payload,
            event_key=event_key,
        )

        db.session.add(row)

        if event_type == "status":
            account.actual_state = state
            account.last_seen = utcnow()

        elif event_type == "telemetry":
            account.last_seen = utcnow()

        db.session.add(account)

        db.session.commit()

        return jsonify(
            ok=True,
            duplicate=False,
            event_id=row.id,
        ), 201

    except IntegrityError:
        # Another request may have inserted this event key
        # concurrently. Roll back before checking again.
        db.session.rollback()

        if event_key:
            existing = find_existing_event(
                event_key
            )

            if existing is not None:
                return duplicate_event_response(
                    existing,
                    account.id,
                )

        return jsonify(
            error="event_processing_conflict"
        ), 409

    except SQLAlchemyError:
        db.session.rollback()

        current_app.logger.exception(
            "Execution-worker event database failure"
        )

        return jsonify(
            error="event_processing_failed"
        ), 500

    except Exception:
        db.session.rollback()

        current_app.logger.exception(
            "Unexpected execution-worker event failure"
        )

        return jsonify(
            error="event_processing_failed"
        ), 500
