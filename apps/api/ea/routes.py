
"""Gold Scalper AI - Exness MT5 EA API.

Render backend communicates directly with the Gold Scalper EA
running inside the customer's Exness MT5 VPS.

Supports:
- Account-specific EA authentication
- START, STOP, CLOSE_ALL and SETTINGS commands
- EA heartbeat and account telemetry
- Trade deal reporting
- New-entry permission checks
- Existing-position management

The original EA trading strategy is not implemented or modified here.
"""

import hashlib
import hmac
import logging

from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from flask import Blueprint, current_app, jsonify, request

from sqlalchemy.exc import IntegrityError

from ..extensions import db
from ..models import (
    TradingAccount,
    Command,
    AccountEvent,
    AccountTelemetry,
)


logger = logging.getLogger(__name__)

bp = Blueprint(
    "ea",
    __name__,
    url_prefix="/api/ea",
)

SUPPORTED_BROKERS = {
    "EXNESS",
    "EXNESS.COM",
}

ALLOWED_COMMANDS = {
    "START",
    "STOP",
    "CLOSE_ALL",
    "SETTINGS",
}


# ============================================================
# GENERAL HELPERS
# ============================================================

def utcnow():
    return datetime.now(timezone.utc)


def _safe_int(value):
    """Convert an integer without accepting booleans or floats."""

    if isinstance(value, bool):
        raise ValueError("invalid_integer")

    if isinstance(value, int):
        return value

    if isinstance(value, str):
        value = value.strip()

        if not value or not value.lstrip("-").isdigit():
            raise ValueError("invalid_integer")

        return int(value)

    raise ValueError("invalid_integer")


def _decimal_value(value, field):
    try:
        result = Decimal(
            str(value if value is not None else 0)
        )
    except (
        InvalidOperation,
        TypeError,
        ValueError,
        OverflowError,
    ):
        raise ValueError(field)

    if not result.is_finite():
        raise ValueError(field)

    return result


def json_body():
    data = request.get_json(silent=True)

    return data if isinstance(data, dict) else {}


def error_response(message, status_code):
    return jsonify({
        "ok": False,
        "error": message,
    }), status_code


# ============================================================
# ACCOUNT VALIDATION
# ============================================================

def get_account(account_id):
    if account_id is None or isinstance(account_id, bool):
        return None

    try:
        account_id = _safe_int(account_id)
    except (TypeError, ValueError, OverflowError):
        return None

    if account_id <= 0:
        return None

    return db.session.get(
        TradingAccount,
        account_id,
    )


def is_supported_account(account):
    """Only registered Exness MT5 accounts are accepted."""

    if account is None:
        return False

    if account.is_deleted:
        return False

    platform = str(
        account.platform or ""
    ).strip().upper()

    broker = str(
        account.broker or ""
    ).strip().upper()

    return (
        platform == "MT5"
        and broker in SUPPORTED_BROKERS
    )


def authorized(account):
    """Authenticate the EA using its account-specific token hash."""

    if not is_supported_account(account):
        return False

    supplied = request.headers.get(
        "X-EA-Token",
        "",
    )

    if not isinstance(supplied, str):
        return False

    supplied = supplied.strip()

    stored_hash = account.ea_token_hash

    if not supplied or not stored_hash:
        return False

    if len(supplied) > 512:
        return False

    candidate = hashlib.sha256(
        supplied.encode("utf-8")
    ).hexdigest()

    return hmac.compare_digest(
        candidate,
        str(stored_hash),
    )


def authenticate_request(account_id):
    account = get_account(account_id)

    if not account or not authorized(account):
        return None

    return account


# ============================================================
# ENTRY PERMISSION
# ============================================================

def permission_result(account):
    """
    Determine whether this account may open NEW positions.

    This permission does not prevent the EA from managing
    positions that are already open.
    """

    mode = str(
        account.mode or ""
    ).strip().lower()

    live_enabled = bool(
        current_app.config.get(
            "ALLOW_LIVE_TRADING",
            False,
        )
    )

    if account.is_deleted:
        return False, "account_removed"

    if mode not in ("demo", "live"):
        return False, "invalid_account_mode"

    if mode == "live" and not live_enabled:
        return False, "live_trading_disabled_on_server"

    if account.desired_state != "RUNNING":
        return False, "account_not_running"

    try:
        from ..licences.service import can_start_new_entries

        entitled = can_start_new_entries(
            account.owner_id
        )

    except Exception:
        logger.exception(
            "EA licence permission check failed"
        )

        db.session.rollback()

        return False, "licence_check_failed"

    if not entitled:
        return False, "licence_required"

    return True, "authorized"


# ============================================================
# COMMAND QUEUE
# ============================================================

@bp.get("/next")
def next_command():
    account_id = request.args.get(
        "account_id",
        type=int,
    )

    account = authenticate_request(account_id)

    if account is None:
        return error_response(
            "unauthorized",
            401,
        )

    try:
        now = utcnow()

        stale_before = now - timedelta(minutes=2)

        # Return abandoned command claims to the queue.
        stale_commands = (
            Command.query
            .filter_by(
                account_id=account.id,
                status="CLAIMED",
            )
            .filter(
                Command.claimed_at < stale_before
            )
            .with_for_update()
            .all()
        )

        for item in stale_commands:
            item.status = "PENDING"
            item.claimed_at = None

        # Only supported ordinary commands can be delivered.
        row = (
            Command.query
            .filter_by(
                account_id=account.id,
                status="PENDING",
            )
            .filter(
                Command.command.in_(
                    sorted(ALLOWED_COMMANDS)
                )
            )
            .order_by(
                Command.id.asc()
            )
            .with_for_update(
                skip_locked=True
            )
            .first()
        )

        if row is None:
            db.session.commit()

            return jsonify(
                command=None
            ), 200

        row.status = "CLAIMED"
        row.claimed_at = now

        response = {
            "id": row.id,
            "command": row.command,
            "payload": row.payload or {},
        }

        db.session.commit()

        return jsonify(
            command=response
        ), 200

    except Exception:
        db.session.rollback()

        logger.exception(
            "EA command retrieval failed"
        )

        return error_response(
            "command_retrieval_failed",
            500,
        )


# ============================================================
# EA HEARTBEAT AND EVENTS
# ============================================================

@bp.post("/events")
def event():
    data = json_body()

    account = authenticate_request(
        data.get("account_id")
    )

    if account is None:
        return error_response(
            "unauthorized",
            401,
        )

    kind = str(
        data.get("event_type", "telemetry")
    ).strip()[:40]

    if not kind:
        return error_response(
            "invalid_event_type",
            400,
        )

    payload = data.get("payload")

    if payload is None:
        payload = {}

    if not isinstance(payload, dict):
        return error_response(
            "event_payload_must_be_object",
            400,
        )

    try:
        # ----------------------------------------------------
        # HEARTBEAT
        # ----------------------------------------------------

        if kind == "heartbeat":

            amounts = {}

            for field in (
                "balance",
                "equity",
                "free_margin",
                "floating_pnl",
            ):
                try:
                    amounts[field] = _decimal_value(
                        payload.get(field, 0),
                        field,
                    )
                except ValueError:
                    return jsonify(
                        error="invalid_heartbeat_telemetry",
                        field=field,
                    ), 400

            try:
                positions = _safe_int(
                    payload.get(
                        "open_positions_count",
                        0,
                    )
                )
            except (
                TypeError,
                ValueError,
                OverflowError,
            ):
                return jsonify(
                    error="invalid_heartbeat_telemetry",
                    field="open_positions_count",
                ), 400

            entries_enabled = payload.get(
                "entries_enabled",
                False,
            )

            connected = payload.get(
                "connected_to_broker",
                False,
            )

            if (
                not isinstance(entries_enabled, bool)
                or not isinstance(connected, bool)
                or positions < 0
                or positions > 1000
            ):
                return error_response(
                    "invalid_heartbeat_telemetry",
                    400,
                )

            row = (
                AccountTelemetry.query
                .filter_by(
                    account_id=account.id
                )
                .with_for_update()
                .first()
            )

            if row is None:
                row = AccountTelemetry(
                    account_id=account.id
                )

            row.balance = amounts["balance"]
            row.equity = amounts["equity"]
            row.free_margin = amounts["free_margin"]
            row.floating_pnl = amounts["floating_pnl"]

            row.open_positions_count = positions

            row.active_symbol = str(
                payload.get("symbol", "")
            )[:40]

            row.entries_enabled = entries_enabled
            row.connected_to_broker = connected
            row.updated_at = utcnow()

            account.last_seen = utcnow()

            account.actual_state = (
                "CONNECTED"
                if connected
                else "DISCONNECTED"
            )

            db.session.add(row)

        # ----------------------------------------------------
        # OTHER EVENTS
        # ----------------------------------------------------

        else:

            event_key = None

            if kind == "trade_deal":

                deal_id = str(
                    payload.get("deal_id", "")
                )

                if (
                    not deal_id.isdigit()
                    or len(deal_id) > 32
                ):
                    return error_response(
                        "invalid_deal_id",
                        400,
                    )

                event_key = (
                    f"{account.id}:deal:{deal_id}"
                )

                existing = AccountEvent.query.filter_by(
                    event_key=event_key
                ).first()

                if existing:
                    return jsonify(
                        ok=True,
                        duplicate=True,
                    ), 200

            row = AccountEvent(
                account_id=account.id,
                event_type=kind,
                payload=payload,
                event_key=event_key,
            )

            db.session.add(row)

            if kind == "status":

                state = str(
                    payload.get(
                        "state",
                        "UNKNOWN",
                    )
                ).strip().upper()

                if not state or len(state) > 20:
                    return error_response(
                        "invalid_account_status",
                        400,
                    )

                account.actual_state = state

        db.session.commit()

        return jsonify(
            ok=True
        ), 200

    except IntegrityError:
        db.session.rollback()

        if kind == "trade_deal":

            deal_id = str(
                payload.get("deal_id", "")
            )

            event_key = (
                f"{account.id}:deal:{deal_id}"
            )

            existing = AccountEvent.query.filter_by(
                event_key=event_key
            ).first()

            if existing:
                return jsonify(
                    ok=True,
                    duplicate=True,
                ), 200

        logger.exception(
            "EA event database conflict"
        )

        return error_response(
            "event_conflict_retry",
            409,
        )

    except Exception:
        db.session.rollback()

        logger.exception(
            "EA event processing failed"
        )

        return error_response(
            "event_processing_failed",
            500,
        )


# ============================================================
# COMMAND ACKNOWLEDGEMENT
# ============================================================

@bp.post("/ack")
def acknowledge_command():
    data = json_body()

    account = authenticate_request(
        data.get("account_id")
    )

    if account is None:
        return error_response(
            "unauthorized",
            401,
        )

    try:
        command_id = _safe_int(
            data.get("command_id")
        )
    except (
        TypeError,
        ValueError,
        OverflowError,
    ):
        return error_response(
            "invalid_command_id",
            400,
        )

    if command_id <= 0:
        return error_response(
            "invalid_command_id",
            400,
        )

    try:
        row = (
            Command.query
            .filter_by(
                id=command_id,
                account_id=account.id,
            )
            .with_for_update()
            .first()
        )

        if row is None:
            return error_response(
                "command_not_found",
                404,
            )

        if row.status == "DONE":
            return jsonify(
                ok=True,
                duplicate=True,
            ), 200

        if row.status != "CLAIMED":
            return error_response(
                "command_not_claimed",
                409,
            )

        if row.command not in ALLOWED_COMMANDS:
            return error_response(
                "unsupported_command",
                400,
            )

        result = data.get("result")

        if result is None:
            result = {}

        if not isinstance(result, dict):
            return error_response(
                "result_must_be_object",
                400,
            )

        row.status = "DONE"
        row.completed_at = utcnow()
        row.result = result

        db.session.commit()

        return jsonify(
            ok=True,
            status=row.status,
        ), 200

    except Exception:
        db.session.rollback()

        logger.exception(
            "EA command acknowledgement failed"
        )

        return error_response(
            "acknowledgement_failed",
            500,
        )


# ============================================================
# NEW-ENTRY PERMISSION
# ============================================================

@bp.get("/permission")
def permission():
    account_id = request.args.get(
        "account_id",
        type=int,
    )

    account = authenticate_request(account_id)

    if account is None:
        return error_response(
            "unauthorized",
            401,
        )

    allowed, reason = permission_result(account)

    return jsonify(
        entries_allowed=bool(allowed),
        reason=reason,
        desired_state=account.desired_state,
        mode=account.mode,
        platform="MT5",
        broker="EXNESS",
        is_deleted=bool(account.is_deleted),
        server_live_trading_enabled=bool(
            current_app.config.get(
                "ALLOW_LIVE_TRADING",
                False,
            )
        ),
    ), 200


# ============================================================
# BATCH TRADE DEAL TELEMETRY
# ============================================================

@bp.post("/deals/batch")
def deals_batch():
    data = json_body()

    account = authenticate_request(
        data.get("account_id")
    )

    if account is None:
        return error_response(
            "unauthorized",
            401,
        )

    deals = data.get("deals")

    if (
        not isinstance(deals, list)
        or len(deals) > 1000
    ):
        return error_response(
            "deals_must_be_array_max_1000",
            400,
        )

    normalized = []
    keys = []
    seen = set()
    duplicates = 0

    for item in deals:

        if not isinstance(item, dict):
            return error_response(
                "invalid_deal_record",
                400,
            )

        deal_id = str(
            item.get("deal_id", "")
        )

        if (
            not deal_id.isdigit()
            or len(deal_id) > 32
        ):
            return error_response(
                "invalid_deal_id",
                400,
            )

        key = (
            f"{account.id}:deal:{deal_id}"
        )

        if key in seen:
            duplicates += 1
            continue

        seen.add(key)
        keys.append(key)

        try:
            volume = _decimal_value(
                item.get("volume", 0),
                "volume",
            )

            profit = _decimal_value(
                item.get("profit", 0),
                "profit",
            )

            magic = _safe_int(
                item.get("magic", 0)
            )

            entry = _safe_int(
                item.get("entry", 0)
            )

            deal_time = _safe_int(
                item.get("time", 0)
            )

        except (
            ValueError,
            TypeError,
            OverflowError,
        ):
            return error_response(
                "invalid_deal_values",
                400,
            )

        if (
            volume < 0
            or volume > Decimal("1000000")
            or abs(profit) > Decimal("1000000000")
            or magic < 0
            or entry < 0
            or entry > 3
            or deal_time < 0
        ):
            return error_response(
                "invalid_deal_values",
                400,
            )

        side = str(
            item.get("side", "OTHER")
        ).strip().upper()

        if side not in {
            "BUY",
            "SELL",
            "OTHER",
        }:
            return error_response(
                "invalid_deal_side",
                400,
            )

        symbol = str(
            item.get("symbol", "")
        ).strip()[:40]

        normalized.append((
            key,
            {
                "deal_id": deal_id,
                "magic": magic,
                "symbol": symbol,
                "side": side,
                "volume": str(volume),
                "profit": str(profit),
                "entry": entry,
                "time": deal_time,
            },
        ))

    existing = set()

    if keys:
        existing = {
            row[0]
            for row in (
                AccountEvent.query
                .filter(
                    AccountEvent.event_key.in_(keys)
                )
                .with_entities(
                    AccountEvent.event_key
                )
                .all()
            )
        }

    rows = []

    for key, payload in normalized:

        if key in existing:
            duplicates += 1
            continue

        rows.append(
            AccountEvent(
                account_id=account.id,
                event_type="trade_deal",
                payload=payload,
                event_key=key,
            )
        )

    try:
        if rows:
            db.session.add_all(rows)
            db.session.commit()

        return jsonify(
            ok=True,
            inserted=len(rows),
            duplicates=duplicates,
        ), 200

    except IntegrityError:
        db.session.rollback()

        submitted_keys = [
            key for key, _ in normalized
        ]

        existing_after_conflict = set()

        if submitted_keys:
            existing_after_conflict = {
                row[0]
                for row in (
                    AccountEvent.query
                    .filter(
                        AccountEvent.event_key.in_(
                            submitted_keys
                        )
                    )
                    .with_entities(
                        AccountEvent.event_key
                    )
                    .all()
                )
            }

        if set(submitted_keys).issubset(
            existing_after_conflict
        ):
            return jsonify(
                ok=True,
                duplicate=True,
            ), 200

        return error_response(
            "batch_conflict_retry",
            409,
        )

    except Exception:
        db.session.rollback()

        logger.exception(
            "EA batch deal processing failed"
        )

        return error_response(
            "batch_processing_failed",
            500,
        )
