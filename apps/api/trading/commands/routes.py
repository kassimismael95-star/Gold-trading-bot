
"""Execution-worker command queue and account event endpoints.

The API distributes control commands and receives account events.
It does not process market ticks or make trading-entry decisions.

Claimed commands are never automatically requeued. A worker may
have executed a command before losing its connection. Reconciliation
must happen before any retry to prevent duplicate trading actions.
"""

from datetime import datetime, timezone

from flask import Blueprint, request, jsonify, g
from sqlalchemy.exc import IntegrityError

from ...extensions import db
from ...models import TradingAccount, Command, AccountEvent
from ...security import worker_required


bp = Blueprint(
    "agent",
    __name__,
    url_prefix="/api/agent",
)

MAX_EVENT_TYPE_LENGTH = 40
MAX_EVENT_KEY_LENGTH = 120
MAX_ACCOUNT_STATE_LENGTH = 20

ALLOWED_ACCOUNT_STATES = {
    "UNKNOWN",
    "STOPPED",
    "STARTING",
    "RUNNING",
    "STOPPING",
    "ERROR",
    "DISCONNECTED",
}


def utcnow():
    return datetime.now(timezone.utc)


def get_worker():
    return getattr(g, "execution_worker", None)


def validate_account_id(value):
    if isinstance(value, bool):
        return None

    try:
        account_id = int(value)

        if account_id <= 0:
            return None

        return account_id

    except (TypeError, ValueError, OverflowError):
        return None


def validate_payload(value):
    return isinstance(value, dict)


def normalize_event_key(value):
    if value is None:
        return None

    if not isinstance(value, str):
        return ""

    value = value.strip()

    if not value or len(value) > MAX_EVENT_KEY_LENGTH:
        return ""

    return value


def get_json_object():
    data = request.get_json(silent=True)

    if not isinstance(data, dict):
        return None

    return data


def normalize_platform(account):
    value = getattr(account, "platform", "MT5")

    if not isinstance(value, str):
        return "MT5"

    value = value.strip().upper().replace("-", "_")

    aliases = {
        "EXNESS": "EXNESS_API",
        "EXNESSAPI": "EXNESS_API",
        "MT_4": "MT4",
        "MT_5": "MT5",
    }

    return aliases.get(value, value)


def find_existing_event(event_key):
    if not event_key:
        return None

    return AccountEvent.query.filter_by(
        event_key=event_key
    ).first()


@bp.post("/commands/next")
@worker_required
def next_command():
    data = get_json_object()

    if data is None:
        return jsonify(
            error="invalid_request"
        ), 400

    worker = get_worker()

    if worker is None:
        return jsonify(
            error="worker_not_authenticated"
        ), 401

    worker_id = str(worker.agent_id)

    account_id = data.get("account_id")

    query = (
        Command.query
        .join(
            TradingAccount,
            Command.account_id == TradingAccount.id,
        )
        .filter(
            TradingAccount.agent_id == worker_id,
            TradingAccount.is_deleted.is_(False),
        )
    )

    if account_id is not None:
        account_id = validate_account_id(account_id)

        if account_id is None:
            return jsonify(
                error="invalid_account_id"
            ), 400

        query = query.filter(
            Command.account_id == account_id
        )

    try:
        command = (
            query
            .filter(
                Command.status == "PENDING"
            )
            .order_by(
                Command.id.asc()
            )
            .with_for_update(skip_locked=True)
            .first()
        )

        if command is None:
            db.session.commit()

            return jsonify(
                command=None
            ), 200

        # Mark the command as claimed in the same transaction
        # used to lock and retrieve it.
        command.status = "CLAIMED"
        command.claimed_at = utcnow()

        db.session.commit()

        account = db.session.get(
            TradingAccount,
            command.account_id,
        )

        if account is None or account.is_deleted:
            # Do not requeue automatically. The command has been
            # claimed, so reconciliation is required before retry.
            return jsonify(
                error="claimed_command_account_unavailable"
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

    except Exception:
        db.session.rollback()

        # Do not include credentials or command payloads in logs.
        from flask import current_app

        current_app.logger.exception(
            "Execution-worker command claim failed"
        )

        return jsonify(
            error="command_queue_error"
        ), 500


@bp.post("/events")
@worker_required
def events():
    data = get_json_object()

    if data is None:
        return jsonify(
            error="invalid_request"
        ), 400

    worker = get_worker()

    if worker is None:
        return jsonify(
            error="worker_not_authenticated"
        ), 401

    worker_id = str(worker.agent_id)

    account_id = validate_account_id(
        data.get("account_id")
    )

    if account_id is None:
        return jsonify(
            error="invalid_account_id"
        ), 400

    account = db.session.get(
        TradingAccount,
        account_id,
    )

    if account is None or account.is_deleted:
        return jsonify(
            error="account_not_found"
        ), 404

    if str(account.agent_id) != worker_id:
        return jsonify(
            error="account_worker_mismatch"
        ), 403

    raw_event_type = data.get(
        "event_type",
        "telemetry",
    )

    if not isinstance(raw_event_type, str):
        return jsonify(
            error="invalid_event_type"
        ), 400

    event_type = raw_event_type.strip()[
        :MAX_EVENT_TYPE_LENGTH
    ]

    if not event_type:
        return jsonify(
            error="invalid_event_type"
        ), 400

    payload = data.get("payload", {})

    if not validate_payload(payload):
        return jsonify(
            error="invalid_payload"
        ), 400

    event_key = normalize_event_key(
        data.get("event_key")
    )

    if data.get("event_key") is not None and not event_key:
        return jsonify(
            error="invalid_event_key"
        ), 400

    # Validate state before adding an event to the database session.
    state = None

    if event_type == "status":
        raw_state = payload.get(
            "state",
            "UNKNOWN",
        )

        if not isinstance(raw_state, str):
            return jsonify(
                error="invalid_account_state"
            ), 400

        state = raw_state.strip().upper()[
            :MAX_ACCOUNT_STATE_LENGTH
        ]

        if state not in ALLOWED_ACCOUNT_STATES:
            return jsonify(
                error="invalid_account_state"
            ), 400

    # Check whether this event was already processed.
    if event_key:
        existing = find_existing_event(event_key)

        if existing is not None:
            if existing.account_id != account.id:
                return jsonify(
                    error="event_key_conflict"
                ), 409

            return jsonify(
                ok=True,
                duplicate=True,
                event_id=existing.id,
            ), 200

    try:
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

        db.session.commit()

        return jsonify(
            ok=True,
            duplicate=False,
            event_id=row.id,
        ), 201

    except IntegrityError:
        # A concurrent request may have inserted the same event key.
        db.session.rollback()

        if event_key:
            existing = find_existing_event(event_key)

            if existing is not None:
                if existing.account_id != account.id:
                    return jsonify(
                        error="event_key_conflict"
                    ), 409

                return jsonify(
                    ok=True,
                    duplicate=True,
                    event_id=existing.id,
                ), 200

        return jsonify(
            error="event_processing_conflict"
        ), 409

    except Exception:
        db.session.rollback()

        from flask import current_app

        current_app.logger.exception(
            "Execution-worker event processing failed"
        )

        return jsonify(
            error="event_processing_failed"
        ), 500
