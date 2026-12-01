
"""Customer-facing licence activation and status endpoints.

Only direct VIP and trial licenses are supported:
- BOSSMODE98
- BOSSMODE99
- BOSSMODE01D

Paid subscription activation and payment-plan selection have been removed.
"""

from datetime import datetime, timezone

from flask import Blueprint, jsonify, request
from flask_jwt_extended import jwt_required

from ..models import Entitlement
from ..security import current_user
from .service import (
    VIP_CODES,
    TRIAL_CODE,
    MAX_TRIALS,
    _utc,
    _valid_entitlements,
)

bp = Blueprint("licences", __name__, url_prefix="/api/licences")


def _json_object():
    """Return request JSON as a dictionary."""
    value = request.get_json(silent=True)
    return value if isinstance(value, dict) else {}


def _expiry_value(value):
    """Return an ISO-8601 UTC expiry value, or None."""
    return _utc(value).isoformat() if value else None


@bp.post("/activate")
@jwt_required()
def activate():
    """Activate a VIP or trial license directly."""
    user = current_user()

    if user is None:
        return jsonify(error="authentication_required"), 401

    data = _json_object()
    code = str(data.get("code", "")).strip().upper()
    now = datetime.now(timezone.utc)

    if not code:
        return jsonify(error="licence_code_required"), 400

    # VIP licenses activate directly without payment.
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
            already_active=not bool(
                getattr(row, "_just_activated", False)
            ),
            expires_at=None,
        ), 200

    # Trial license activates directly under the existing trial rules.
    if code == TRIAL_CODE:
        from .activation_service import activate_trial_for_user

        row, error, eligible_at = activate_trial_for_user(
            user.id,
            now,
        )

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

    # BOSSMODE30D and all other codes are not accepted here.
    return jsonify(error="invalid_licence_code"), 400


@bp.get("/status")
@jwt_required()
def status():
    """Return the user's currently valid direct license status."""
    user = current_user()

    if user is None:
        return jsonify(error="authentication_required"), 401

    now = datetime.now(timezone.utc)
    entitlements = _valid_entitlements(user.id, now)

    vip = next(
        (row for row in entitlements if row.code in VIP_CODES),
        None,
    )

    trial = next(
        (row for row in entitlements if row.code == TRIAL_CODE),
        None,
    )

    # VIP access takes priority over trial access.
    if vip:
        active_code = vip.code
        expires_at = None
    elif trial:
        active_code = TRIAL_CODE
        expires_at = trial.expires_at
    else:
        active_code = None
        expires_at = None

    trial_uses = Entitlement.query.filter_by(
        user_id=user.id,
        code=TRIAL_CODE,
    ).count()

    return jsonify(
        active=bool(active_code),
        code=active_code,
        expires_at=_expiry_value(expires_at),
        trial_uses=trial_uses,
        trial_uses_remaining=max(
            0,
            MAX_TRIALS - trial_uses,
        ),
        # Kept for compatibility with clients that expect this field.
        # Paid subscriptions no longer grant access.
        paid_subscription_active=False,
    ), 200
