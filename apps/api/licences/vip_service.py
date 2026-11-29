"""Administrator-assigned VIP entitlements and customer activation."""

from ..extensions import db
from ..models import Entitlement
from .service import VIP_CODES, lock_user_entitlements, validate_user_id


def _validate_code(code):
    value = str(code or "").strip().upper()
    if value not in VIP_CODES:
        raise ValueError("invalid_vip_code")
    return value


def assign_vip(user_id, code, *, commit=True):
    """Create an ASSIGNED VIP entitlement; only administrators call this."""
    user_id = validate_user_id(user_id)
    code = _validate_code(code)

    try:
        lock_user_entitlements(user_id)
        existing = (
            Entitlement.query
            .filter(
                Entitlement.user_id == user_id,
                Entitlement.code == code,
                Entitlement.status.in_(("ACTIVE", "ASSIGNED")),
            )
            .with_for_update()
            .first()
        )
        if existing:
            raise ValueError("vip_already_active_or_assigned_for_user")

        row = Entitlement(
            user_id=user_id,
            code=code,
            status="ASSIGNED",
            expires_at=None,
        )
        db.session.add(row)
        db.session.flush()
        if commit:
            db.session.commit()
        return row
    except Exception:
        db.session.rollback()
        raise


def activate_assigned_vip(user_id, code):
    """Activate only a VIP entitlement previously assigned by an admin."""
    user_id = validate_user_id(user_id)
    code = _validate_code(code)

    try:
        lock_user_entitlements(user_id)

        row = (
            Entitlement.query
            .filter_by(user_id=user_id, code=code, status="ASSIGNED")
            .with_for_update()
            .first()
        )

        if row is not None:
            row.status = "ACTIVE"
            row.expires_at = None
            db.session.commit()
            row._just_activated = True
            return row

        existing = (
            Entitlement.query
            .filter_by(user_id=user_id, code=code, status="ACTIVE")
            .order_by(Entitlement.id.desc())
            .first()
        )
        if existing is not None:
            existing._just_activated = False
            db.session.commit()
            return existing

        db.session.rollback()
        raise ValueError("vip_code_not_assigned_to_user")

    except Exception:
        db.session.rollback()
        raise
