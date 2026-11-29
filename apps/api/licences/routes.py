
"""Customer licence activation and status routes."""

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
)

bp = Blueprint(
    "licences",
    __name__,
    url_prefix="/api/licences",
)


PLANS = [
    {
        "plan_code": "PLAN_15D",
        "amount": 25,
        "currency": "USD",
        "duration_days": 15,
    },
    {
        "plan_code": "PLAN_33D",
        "amount": 50,
        "currency": "USD",
        "duration_days": 33,
    },
    {
        "plan_code": "PLAN_70D",
        "amount": 100,
        "currency": "USD",
        "duration_days": 70,
    },
]


def _utc(value):
    if value is None:
        return None

    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)

    return value.astimezone(timezone.utc)


def _valid_active_entitlements(user_id, now):
    rows = (
        Entitlement.query
        .filter_by(
            user_id=user_id,
            status="ACTIVE",
        )
        .order_by(Entitlement.id.desc())
        .all()
    )

    return [
        row for row in rows
        if row.expires_at is None or _utc(row.expires_at) > now
    ]


def _active_paid_subscription(user_id, now):
    subscriptions = (
        Subscription.query
        .filter_by(
            user_id=user_id,
            status="ACTIVE",
        )
        .order_by(Subscription.expires_at.desc())
        .all()
    )

    for subscription in subscriptions:
        expiry = _utc(subscription.expires_at)

        if expiry and expiry > now:
            return subscription

    return None


def _expiry_response(value):
    expiry = _utc(value)
    return expiry.isoformat() if expiry else None


def _active_response(code, expires_at, already_active=False):
    return jsonify(
        status="ACTIVE",
        active=True,
        code=code,
        already_active=already_active,
        expires_at=_expiry_response(expires_at),
    ), 200


@bp.post("/activate")
@jwt_required()
def activate():
    user = current_user()

    if user is None:
        return jsonify(error="authenticated_user_not_found"), 401

    data = request.get_json(silent=True)

    if not isinstance(data, dict):
        return jsonify(error="invalid_request_body"), 400

    code = str(data.get("code") or "").strip().upper()

    if not code:
        return jsonify(error="licence_code_required"), 400

    now = datetime.now(timezone.utc)

    active_rows = _valid_active_entitlements(user.id, now)

    # VIP: customer must have an administrator-assigned licence.
    if code in VIP_CODES:
        from .activation_service import activate_vip_for_user

        try:
            row = activate_vip_for_user(user.id, code)

        except ValueError as exc:
            error = str(exc)

            if error == "vip_code_not_assigned_to_user":
                return jsonify(error=error), 403

            return jsonify(error=error), 409

        # The service returns an existing ACTIVE row when already active.
        # A newly assigned row has just transitioned to ACTIVE.
        # Check the response before activation to distinguish the cases.
        return _active_response(
            row.code,
            row.expires_at,
            already_active=not getattr(row, "_just_activated", False),
        )

    # Trial: the trial service enforces limits and cooldown.
    if code == TRIAL_CODE:
        if active_rows:
            existing = active_rows[0]

            return jsonify(
                error="an_active_entitlement_already_exists",
                active_code=existing.code,
                expires_at=_expiry_response(existing.expires_at),
            ), 409

        from .activation_service import activate_trial_for_user

        try:
            row, error, eligible_at = activate_trial_for_user(
                user.id,
                now,
            )

        except ValueError as exc:
            return jsonify(error=str(exc)), 409

        if error:
            return jsonify(
                error=error,
                eligible_at=_expiry_response(eligible_at),
            ), 409

        return jsonify(
            status="ACTIVE",
            active=True,
            code=row.code,
            expires_at=_expiry_response(row.expires_at),
        ), 201

    # Paid activation is exclusively handled by verified payment.
    if code == PAID_CODE:
        paid_subscription = _active_paid_subscription(
            user.id,
            now,
        )

        if paid_subscription:
            return _active_response(
                PAID_CODE,
                paid_subscription.expires_at,
                already_active=True,
            )

        paid_entitlement = next(
            (
                row for row in active_rows
                if row.code == PAID_CODE
            ),
            None,
        )

        if paid_entitlement:
            return _active_response(
                PAID_CODE,
                paid_entitlement.expires_at,
                already_active=True,
            )

        if active_rows:
            existing = active_rows[0]

            return jsonify(
                error="an_active_entitlement_already_exists",
                active_code=existing.code,
                expires_at=_expiry_response(existing.expires_at),
            ), 409

        return jsonify(
            status="PLAN_SELECTION_REQUIRED",
            active=False,
            code=PAID_CODE,
            requires_plan_selection=True,
            plans=PLANS,
        ), 200

    return jsonify(error="invalid_licence_code"), 400


@bp.get("/status")
@jwt_required()
def status():
    user = current_user()

    if user is None:
        return jsonify(error="authenticated_user_not_found"), 401

    now = datetime.now(timezone.utc)

    active_rows = _valid_active_entitlements(user.id, now)

    trial_uses = Entitlement.query.filter_by(
        user_id=user.id,
        code=TRIAL_CODE,
    ).count()

    paid_subscription = _active_paid_subscription(
        user.id,
        now,
    )

    vip = next(
        (row for row in active_rows if row.code in VIP_CODES),
        None,
    )

    paid_entitlement = next(
        (row for row in active_rows if row.code == PAID_CODE),
        None,
    )

    trial = next(
        (row for row in active_rows if row.code == TRIAL_CODE),
        None,
    )

    if vip:
        active_code = vip.code
        expires_at = vip.expires_at

    elif paid_subscription:
        active_code = PAID_CODE
        expires_at = paid_subscription.expires_at

    elif paid_entitlement:
        active_code = PAID_CODE
        expires_at = paid_entitlement.expires_at

    elif trial:
        active_code = TRIAL_CODE
        expires_at = trial.expires_at

    else:
        active_code = None
        expires_at = None

    return jsonify(
        active=active_code is not None,
        code=active_code,
        expires_at=_expiry_response(expires_at),
        trial_uses=trial_uses,
        trial_uses_remaining=max(
            0,
            MAX_TRIALS - trial_uses,
        ),
        paid_subscription_active=bool(
            paid_subscription or paid_entitlement
        ),
    ), 200
