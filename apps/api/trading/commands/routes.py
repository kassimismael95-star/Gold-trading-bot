
from datetime import datetime, timezone

from flask import Blueprint, request, jsonify, g

from ...extensions import db
from ...models import TradingAccount, Command, AccountEvent
from ...security import worker_required


bp = Blueprint("agent", __name__, url_prefix="/api/agent")


def utcnow():
    return datetime.now(timezone.utc)


def get_worker():
    return getattr(g, "execution_worker", None)


def validate_account_id(value):
    try:
        account_id = int(value)
        if account_id <= 0:
            return None
        return account_id
    except (TypeError, ValueError):
        return None


def validate_payload(value):
    return isinstance(value, dict)


@bp.post("/commands/next")
@worker_required
def next_command():
    data = request.get_json(silent=True) or {}

    if not isinstance(data, dict):
        return jsonify(error="invalid_request"), 400

    worker = get_worker()

    if worker is None:
        return jsonify(error="worker_not_authenticated"), 401

    worker_id = str(worker.agent_id)

    # Optional account restriction.
    account_id = data.get("account_id")

    query = (
        Command.query
        .join(TradingAccount, Command.account_id == TradingAccount.id)
        .filter(
            TradingAccount.agent_id == worker_id,
            TradingAccount.is_deleted.is_(False),
        )
    )

    if account_id is not None:
        account_id = validate_account_id(account_id)

        if account_id is None:
            return jsonify(error="invalid_account_id"), 400

        query = query.filter(
            Command.account_id == account_id
        )

    # Do not automatically requeue expired claims.
    # A worker may have already executed the trading action.
    # Reconciliation must happen before any retry to prevent
    # duplicate orders or repeated close-all operations.

    try:
        command = (
            query
            .filter(Command.status == "PENDING")
            .order_by(Command.id.asc())
            .with_for_update(skip_locked=True)
            .first()
        )

        if command is None:
            db.session.commit()
            return jsonify(command=None), 200

        command.status = "CLAIMED"
        command.claimed_at = utcnow()

        db.session.commit()

        return jsonify(
            command={
                "id": command.id,
                "account_id": command.account_id,
                "command": command.command,
                "payload": command.payload or {},
            }
        ), 200

    except Exception:
        db.session.rollback()
        return jsonify(error="command_queue_error"), 500


@bp.post("/events")
@worker_required
def events():
    data = request.get_json(silent=True) or {}

    if not isinstance(data, dict):
        return jsonify(error="invalid_request"), 400

    worker = get_worker()

    if worker is None:
        return jsonify(error="worker_not_authenticated"), 401

    worker_id = str(worker.agent_id)

    account_id = validate_account_id(data.get("account_id"))

    if account_id is None:
        return jsonify(error="invalid_account_id"), 400

    account = db.session.get(TradingAccount, account_id)

    if account is None or account.is_deleted:
        return jsonify(error="account_not_found"), 404

    if account.agent_id != worker_id:
        return jsonify(error="account_worker_mismatch"), 403

    event_type = str(
        data.get("event_type", "telemetry")
    ).strip()[:40]

    if not event_type:
        return jsonify(error="invalid_event_type"), 400

    payload = data.get("payload", {})

    if not validate_payload(payload):
        return jsonify(error="invalid_payload"), 400

    event_key = data.get("event_key")

    if event_key is not None:
        event_key = str(event_key).strip()

        if not event_key or len(event_key) > 120:
            return jsonify(error="invalid_event_key"), 400

        existing = AccountEvent.query.filter_by(
            event_key=event_key
        ).first()

        if existing is not None:
            if existing.account_id != account.id:
                return jsonify(error="event_key_conflict"), 409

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
            state = str(
                payload.get("state", "UNKNOWN")
            ).upper()[:20]

            allowed_states = {
                "UNKNOWN",
                "STOPPED",
                "STARTING",
                "RUNNING",
                "STOPPING",
                "ERROR",
                "DISCONNECTED",
            }

            if state not in allowed_states:
                return jsonify(error="invalid_account_state"), 400

            account.actual_state = state
            account.last_seen = utcnow()

        elif event_type == "telemetry":
            account.last_seen = utcnow()

        db.session.commit()

        return jsonify(
            ok=True,
            event_id=row.id,
        ), 201

    except Exception:
        db.session.rollback()
        return jsonify(error="event_processing_failed"), 500
