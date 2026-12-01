
"""Customer dashboard summary and trade history.

Only VIP and trial licences are supported:
- BOSSMODE98
- BOSSMODE99
- BOSSMODE01D

Payment history and paid subscription handling have been removed.
"""

from datetime import datetime, timezone

from flask import Blueprint, jsonify
from flask_jwt_extended import jwt_required

from ..security import current_user
from ..models import (
    TradingAccount,
    AccountTelemetry,
    AccountEvent,
)
from ..licences.service import (
    VIP_CODES,
    TRIAL_CODE,
    _valid_entitlements,
    _utc,
    can_start_new_entries,
)


bp = Blueprint(
    "dashboard",
    __name__,
    url_prefix="/api/dashboard",
)


def _authenticated_user():
    """Return the current user or a consistent authentication response."""
    user = current_user()

    if user is None:
        return None, (
            jsonify(error="authentication_required"),
            401,
        )

    return user, None


def _entitlement_summary(user_id, now):
    """Return the strongest currently valid VIP or trial entitlement."""
    entitlements = _valid_entitlements(user_id, now)

    vip = next(
        (row for row in entitlements if row.code in VIP_CODES),
        None,
    )

    trial = next(
        (row for row in entitlements if row.code == TRIAL_CODE),
        None,
    )

    if vip:
        return vip.code, _utc(vip.expires_at)

    if trial:
        return TRIAL_CODE, _utc(trial.expires_at)

    return None, None


def _serialize_telemetry(row):
    """Convert account telemetry into JSON-safe values."""
    if row is None:
        return None

    updated_at = _utc(row.updated_at)

    return {
        "balance": str(row.balance),
        "equity": str(row.equity),
        "free_margin": str(row.free_margin),
        "floating_pnl": str(row.floating_pnl),
        "open_positions_count": row.open_positions_count,
        "active_symbol": row.active_symbol,
        "entries_enabled": bool(row.entries_enabled),
        "connected_to_broker": bool(row.connected_to_broker),
        "updated_at": (
            updated_at.isoformat()
            if updated_at
            else None
        ),
    }


@bp.get("/summary")
@jwt_required()
def summary():
    """Return the customer's accounts and current licence status."""
    user, error = _authenticated_user()

    if error:
        return error

    now = datetime.now(timezone.utc)

    accounts = (
        TradingAccount.query
        .filter_by(owner_id=user.id)
        .order_by(TradingAccount.id.asc())
        .all()
    )

    account_ids = [account.id for account in accounts]

    telemetry = {}

    if account_ids:
        telemetry = {
            row.account_id: row
            for row in AccountTelemetry.query.filter(
                AccountTelemetry.account_id.in_(account_ids)
            ).all()
        }

    code, expiry = _entitlement_summary(user.id, now)

    serialized_accounts = []

    for account in accounts:
        telemetry_row = telemetry.get(account.id)

        serialized_accounts.append({
            "id": account.id,
            "label": account.label,
            "state": account.actual_state,
            "mode": account.mode,
            "desired_state": account.desired_state,
            "risk_settings": account.risk_settings or {},
            "telemetry": _serialize_telemetry(telemetry_row),
        })

    return jsonify(
        accounts_total=len(serialized_accounts),
        accounts=serialized_accounts,
        entitlement_active=can_start_new_entries(user.id, now),
        entitlement_code=code,
        entitlement_expires_at=(
            expiry.isoformat()
            if expiry
            else None
        ),
    ), 200


@bp.get("/trades")
@jwt_required()
def trade_history():
    """Return recent trade events belonging to the customer's accounts."""
    user, error = _authenticated_user()

    if error:
        return error

    account_ids = [
        row.id
        for row in TradingAccount.query.filter_by(
            owner_id=user.id
        ).all()
    ]

    if not account_ids:
        return jsonify(trades=[]), 200

    rows = (
        AccountEvent.query
        .filter(
            AccountEvent.account_id.in_(account_ids),
            AccountEvent.event_type == "trade_deal",
        )
        .order_by(AccountEvent.id.desc())
        .limit(300)
        .all()
    )

    trades = []

    for row in rows:
        created_at = _utc(row.created_at)

        trades.append({
            "account_id": row.account_id,
            "payload": row.payload or {},
            "created_at": (
                created_at.isoformat()
                if created_at
                else None
            ),
        })

    return jsonify(trades=trades), 200
