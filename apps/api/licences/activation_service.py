
"""Customer-facing licence activation and status endpoints.

Supported direct licences:
- BOSSMODE98: VIP access
- BOSSMODE99: VIP access
- BOSSMODE01D: limited trial access

Paid subscriptions and payment-plan activation are not supported.
BOSSMODE30D and all other unsupported codes are rejected.
"""

import logging
from datetime import datetime, timezone

from flask import Blueprint, jsonify, request, current_app
from flask_jwt_extended import jwt_required
from sqlalchemy import func

from ..models import Entitlement
from ..security import current_user

from .service import (
    VIP_CODES,
    TRIAL_CODE,
    MAX_TRIALS,
    _utc,
    _valid_entitlements,
)


bp = Blueprint(
    "licences",
    __name__,
    url_prefix="/api/licences",
)

logger = logging.getLogger(__name__)

MAX_LICENCE_CODE_LENGTH = 64


# ============================================================
# REQUEST AND RESPONSE HELPERS
# ============================================================

def _json_object():
    """Return request JSON as a dictionary."""

    value = request.get_json(silent=True)

    return value if isinstance(value, dict) else {}


def _normalize_code(value):
    """Normalize a stored or submitted licence code."""

    if not isinstance(value, str):
        return ""

    return value.strip().upper()


def _expiry_value(value):
    """Return an ISO-8601 UTC expiry value, or None."""

    if value is None:
        return None

    normalized = _utc(value)

    if normalized is None:
        return None

    return normalized.isoformat()


def _authenticated_user():
    """Return the current authenticated user, if available."""

    try:
        return current_user()

    except Exception:
        current_app.logger.exception(
            "Unable to resolve authenticated user"
        )

        return None


def _trial_usage(user_id):
    """Count all trial records, including expired trials."""

    return (
        Entitlement.query
        .filter(
            Entitlement.user_id == user_id,
            func.upper(func.trim(Entitlement.code)) == TRIAL_CODE,
        )
        .count()
    )


# ============================================================
# DIRECT LICENCE ACTIVATION
# ============================================================

@bp.post("/activate")
@jwt_required()
def activate():
    """Activate an eligible VIP or trial licence directly."""

    user = _authenticated_user()

    if user is None:
        return jsonify(
            error="authentication_required"
        ), 401

    data = _json_object()
    raw_code = data.get("code")

    if not isinstance(raw_code, str):
        return jsonify(
            error="licence_code_required"
        ), 400

    raw_code = raw_code.strip()

    if not raw_code:
        return jsonify(
            error="licence_code_required"
        ), 400

    if len(raw_code) > MAX_LICENCE_CODE_LENGTH:
        return jsonify(
            error="invalid_licence_code"
        ), 400

    code = raw_code.upper()
    now = datetime.now(timezone.utc)

    # --------------------------------------------------------
    # VIP ACTIVATION
    # BOSSMODE98 / BOSSMODE99
    # --------------------------------------------------------

    if code in VIP_CODES:
        from .activation_service import activate_vip_for_user

        try:
            row = activate_vip_for_user(
                user.id,
                code,
            )

        except ValueError:
            return jsonify(
                error="vip_licence_activation_not_allowed"
            ), 403

        except Exception:
            current_app.logger.exception(
                "VIP licence activation failed for user_id=%s",
                user.id,
            )

            return jsonify(
                error="licence_activation_failed"
            ), 500

        if row is None:
            return jsonify(
                error="licence_activation_failed"
            ), 500

        return jsonify(
            status="ACTIVE",
            active=True,
            code=code,
            already_active=not bool(
                getattr(row, "_just_activated", False)
            ),
            expires_at=None,
        ), 200

    # --------------------------------------------------------
    # TRIAL ACTIVATION
    # BOSSMODE01D
    # --------------------------------------------------------

    if code == TRIAL_CODE:
        from .activation_service import activate_trial_for_user

        try:
            row, error, eligible_at = activate_trial_for_user(
                user.id,
                now,
            )

        except Exception:
            current_app.logger.exception(
                "Trial licence activation failed for user_id=%s",
                user.id,
            )

            return jsonify(
                error="licence_activation_failed"
            ), 500

        if error:
            return jsonify(
                error=error,
                eligible_at=_expiry_value(eligible_at),
            ), 409

        if row is None:
            return jsonify(
                error="trial_activation_failed"
            ), 500

        return jsonify(
            status="ACTIVE",
            active=True,
            code=TRIAL_CODE,
            expires_at=_expiry_value(row.expires_at),
        ), 201

    # --------------------------------------------------------
    # UNSUPPORTED LICENCES
    # No payment or subscription activation is available.
    # --------------------------------------------------------

    return jsonify(
        error="invalid_licence_code"
    ), 400


# ============================================================
# LICENCE STATUS
# ============================================================

@bp.get("/status")
@jwt_required()
def status():
    """Return the customer's currently valid direct licence."""

    user = _authenticated_user()

    if user is None:
        return jsonify(
            error="authentication_required"
        ), 401

    now = datetime.now(timezone.utc)

    try:
        entitlements = _valid_entitlements(
            user.id,
            now,
        )

        vip = next(
            (
                row
                for row in entitlements
                if _normalize_code(row.code) in VIP_CODES
            ),
            None,
        )

        trial = next(
            (
                row
                for row in entitlements
                if _normalize_code(row.code) == TRIAL_CODE
            ),
            None,
        )

        # VIP access takes priority over trial access.
        if vip is not None:
            active_code = _normalize_code(vip.code)
            expires_at = None

        elif trial is not None:
            active_code = TRIAL_CODE
            expires_at = trial.expires_at

        else:
            active_code = None
            expires_at = None

        trial_uses = _trial_usage(user.id)

    except Exception:
        current_app.logger.exception(
            "Licence status lookup failed for user_id=%s",
            user.id,
        )

        return jsonify(
            error="licence_status_unavailable"
        ), 500

    return jsonify(
        active=bool(active_code),
        code=active_code,
        expires_at=_expiry_value(expires_at),
        trial_uses=trial_uses,
        trial_uses_remaining=max(
            0,
            MAX_TRIALS - trial_uses,
        ),
        paid_subscription_active=False,
    ), 200
