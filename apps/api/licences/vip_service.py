
"""VIP entitlement assignment and customer activation."""

from ..extensions import db
from ..models import Entitlement
from .service import VIP_CODES


def _validate_user(user_id):
    if not user_id:
        raise ValueError("user_id_required")


def _validate_code(code):
    code = str(code or "").strip().upper()

    if code not in VIP_CODES:
        raise ValueError("invalid_vip_code")

    return code


def assign_vip(user_id, code):
    """Allow an authorized administrator to assign a VIP code."""

    _validate_user(user_id)
    code = _validate_code(code)

    try:
        existing = (
            Entitlement.query
            .filter(
                Entitlement.user_id == user_id,
                Entitlement.code == code,
                Entitlement.status.in_(
                    ["ACTIVE", "ASSIGNED"]
                ),
            )
            .first()
        )

        if existing:
            raise ValueError(
                "vip_already_active_or_assigned_for_user"
            )

        row = Entitlement(
            user_id=user_id,
            code=code,
            status="ASSIGNED",
            expires_at=None,
        )

        db.session.add(row)
        db.session.commit()

        return row

    except Exception:
        db.session.rollback()
        raise


def activate_assigned_vip(user_id, code):
    """Activate a VIP licence previously assigned to this customer."""

    _validate_user(user_id)
    code = _validate_code(code)

    try:
        row = (
            Entitlement.query
            .filter_by(
                user_id=user_id,
                code=code,
                status="ASSIGNED",
            )
            .with_for_update()
            .first()
        )

        if row:
            row.status = "ACTIVE"
            row.expires_at = None

            db.session.commit()
            return row

        existing = (
            Entitlement.query
            .filter_by(
                user_id=user_id,
                code=code,
                status="ACTIVE",
            )
            .first()
        )

        if existing:
            return existing

        raise ValueError(
            "vip_code_not_assigned_to_user"
        )

    except Exception:
        db.session.rollback()
        raise
