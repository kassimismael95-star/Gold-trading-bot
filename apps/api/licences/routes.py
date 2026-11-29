"""Customer-facing licence activation and status endpoints."""

from datetime import datetime, timezone

from flask import Blueprint, jsonify, request
from flask_jwt_extended import jwt_required

from ..models import Entitlement, Subscription
from ..security import current_user
from .service import (
    VIP_CODES,
    TRIAL_CODE,
    PAID_CODE,
    MAX_TRIALS,
    _utc,
    _valid_entitlements,
    _valid_paid_subscriptions,
)

bp = Blueprint("licences", __name__, url_prefix="/api/licences")


def _active_paid_subscription(user_id, now):
    rows = _valid_paid_subscriptions(user_id, now)
    return rows[0] if rows else None


def _json_object():
    value = request.get_json(silent=True)
    return value if isinstance(value, dict) else {}


def _expiry_value(value):
    return _utc(value).isoformat() if value else None


@bp.post("/activate")
@jwt_required()
def activate():
    user = current_user()
    if user is None:
        return jsonify(error="authentication_required"), 401

    data = _json_object()
    code = str(data.get("code", "")).strip().upper()
    now = datetime.now(timezone.utc)

    if not code:
        return jsonify(error="licence_code_required"), 400

    if code in VIP_CODES:
        from .activation_service import activate_vip_for_user
        try:
            row = activate_vip_for_user(user.id, code)
        except ValueError as exc:
            return jsonify(error=str(exc)), 403
        return jsonify(
            status="ACTIVE",
            active=True,
            code=row.code,
            already_active=not bool(getattr(row, "_just_activated", False)),
            expires_at=None,
        ), 200

    if code == TRIAL_CODE:
        from .activation_service import activate_trial_for_user
        row, error, eligible_at = activate_trial_for_user(user.id, now)
        if error:
            return jsonify(
                error=error,
                eligible_at=_expiry_value(eligible_at),
            ), 409
        return jsonify(
            status="ACTIVE",
            active=True,
            code=row.code,
            expires_at=_expiry_value(row.expires_at),
        ), 201

    if code == PAID_CODE:
        paid_subscription = _active_paid_subscription(user.id, now)
        paid_entitlement = next(
            (row for row in _valid_entitlements(user.id, now) if row.code == PAID_CODE),
            None,
        )
        if paid_subscription or paid_entitlement:
            expiry = (
                paid_subscription.expires_at
                if paid_subscription else paid_entitlement.expires_at
            )
            return jsonify(
                status="ACTIVE",
                active=True,
                code=PAID_CODE,
                already_active=True,
                requires_plan_selection=False,
                expires_at=_expiry_value(expiry),
            ), 200

        from ..payments.flutterwave import load_plans
        configured = load_plans()
        plans = [
            {
                "plan_code": plan_code,
                "amount": float(details["amount"]),
                "currency": details["currency"],
                "duration_days": details["duration_days"],
            }
            for plan_code, details in sorted(configured.items())
        ]
        return jsonify(
            status="PLAN_SELECTION_REQUIRED",
            active=False,
            code=PAID_CODE,
            requires_plan_selection=True,
            plans=plans,
        ), 200

    return jsonify(error="invalid_licence_code"), 400


@bp.get("/status")
@jwt_required()
def status():
    user = current_user()
    if user is None:
        return jsonify(error="authentication_required"), 401

    now = datetime.now(timezone.utc)
    entitlements = _valid_entitlements(user.id, now)
    paid_subscription = _active_paid_subscription(user.id, now)

    vip = next((row for row in entitlements if row.code in VIP_CODES), None)
    paid = next((row for row in entitlements if row.code == PAID_CODE), None)
    trial = next((row for row in entitlements if row.code == TRIAL_CODE), None)

    # Report the strongest applicable access, not merely the newest row.
    if vip:
        active_code, expires_at = vip.code, None
    elif paid_subscription:
        active_code, expires_at = PAID_CODE, paid_subscription.expires_at
    elif paid:
        active_code, expires_at = PAID_CODE, paid.expires_at
    elif trial:
        active_code, expires_at = TRIAL_CODE, trial.expires_at
    else:
        active_code, expires_at = None, None

    trial_uses = Entitlement.query.filter_by(
        user_id=user.id,
        code=TRIAL_CODE,
    ).count()

    return jsonify(
        active=bool(active_code),
        code=active_code,
        expires_at=_expiry_value(expires_at),
        trial_uses=trial_uses,
        trial_uses_remaining=max(0, MAX_TRIALS - trial_uses),
        paid_subscription_active=bool(paid_subscription),
    ), 200
