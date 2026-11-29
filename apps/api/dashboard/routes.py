"""Customer dashboard summary, payment history, and trade history."""

from datetime import datetime, timezone

from flask import Blueprint, jsonify
from flask_jwt_extended import jwt_required

from ..security import current_user
from ..models import TradingAccount, Payment, AccountTelemetry, AccountEvent
from ..licences.service import (
    VIP_CODES,
    PAID_CODE,
    TRIAL_CODE,
    _valid_entitlements,
    _valid_paid_subscriptions,
    _utc,
    can_start_new_entries,
)

bp = Blueprint("dashboard", __name__, url_prefix="/api/dashboard")


@bp.get("/summary")
@jwt_required()
def summary():
    user = current_user()
    now = datetime.now(timezone.utc)
    accounts = TradingAccount.query.filter_by(owner_id=user.id).all()
    account_ids = [account.id for account in accounts]

    telemetry = {}
    if account_ids:
        telemetry = {
            row.account_id: row
            for row in AccountTelemetry.query.filter(
                AccountTelemetry.account_id.in_(account_ids)
            ).all()
        }

    entitlements = _valid_entitlements(user.id, now)
    paid_subscriptions = _valid_paid_subscriptions(user.id, now)
    vip = next((row for row in entitlements if row.code in VIP_CODES), None)
    paid = next((row for row in entitlements if row.code == PAID_CODE), None)
    trial = next((row for row in entitlements if row.code == TRIAL_CODE), None)

    if vip:
        code, expiry = vip.code, None
    elif paid_subscriptions:
        code, expiry = PAID_CODE, _utc(paid_subscriptions[0].expires_at)
    elif paid:
        code, expiry = PAID_CODE, _utc(paid.expires_at)
    elif trial:
        code, expiry = TRIAL_CODE, _utc(trial.expires_at)
    else:
        code, expiry = None, None

    serialized_accounts = []
    for account in accounts:
        row = telemetry.get(account.id)
        serialized_accounts.append({
            "id": account.id,
            "label": account.label,
            "state": account.actual_state,
            "mode": account.mode,
            "desired_state": account.desired_state,
            "risk_settings": account.risk_settings or {},
            "telemetry": ({
                "balance": str(row.balance),
                "equity": str(row.equity),
                "free_margin": str(row.free_margin),
                "floating_pnl": str(row.floating_pnl),
                "open_positions_count": row.open_positions_count,
                "active_symbol": row.active_symbol,
                "entries_enabled": row.entries_enabled,
                "connected_to_broker": row.connected_to_broker,
                "updated_at": row.updated_at.isoformat(),
            } if row else None),
        })

    return jsonify(
        accounts_total=len(accounts),
        accounts=serialized_accounts,
        entitlement_active=can_start_new_entries(user.id, now),
        entitlement_code=code,
        entitlement_expires_at=expiry.isoformat() if expiry else None,
    )


@bp.get("/payments")
@jwt_required()
def payment_history():
    user = current_user()
    rows = (
        Payment.query.filter_by(user_id=user.id)
        .order_by(Payment.id.desc())
        .limit(100)
        .all()
    )
    return jsonify(payments=[{
        "tx_ref": row.tx_ref,
        "plan_code": row.plan_code,
        "amount": str(row.amount),
        "currency": row.currency,
        "status": row.status,
        "created_at": row.created_at.isoformat(),
    } for row in rows])


@bp.get("/trades")
@jwt_required()
def trade_history():
    user = current_user()
    account_ids = [
        row.id for row in TradingAccount.query.filter_by(owner_id=user.id).all()
    ]
    if not account_ids:
        return jsonify(trades=[])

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
    return jsonify(trades=[{
        "account_id": row.account_id,
        "payload": row.payload,
        "created_at": row.created_at.isoformat(),
    } for row in rows])
