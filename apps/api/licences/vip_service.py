
"""Administrator-assigned VIP entitlements and customer activation.

BOSSMODE98 and BOSSMODE99 are VIP licences.

Administrators assign VIP licences.
Customers can activate only VIP licences already assigned to them.

All licence changes use the shared per-user entitlement lock.
"""

from ..extensions import db
from ..models import Entitlement

from .service import (
    VIP_CODES,
    lock_user_entitlements,
    validate_user_id,
)


def _validate_code(code):
    """Normalize and validate an authorised VIP code."""

    value = str(code or "").strip().upper()

    if value not in VIP_CODES:
        raise ValueError("invalid_vip_code")

    return value


def assign_vip(user_id, code, *, commit=True):
    """Create an administrator-assigned VIP entitlement.

    This function must only be called by an authenticated,
    authorised administrator.

    When commit=False, the caller owns the final transaction commit.
    """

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

        if existing is not None:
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
        db.session.flush()

        if commit:
            db.session.commit()

        return row

    except Exception:
        db.session.rollback()
        raise


def activate_assigned_vip(user_id, code):
    """Activate a VIP entitlement previously assigned by an admin.

    Customers cannot create their own VIP entitlement by submitting
    a code that has not been assigned to their account.
    """

    user_id = validate_user_id(user_id)
    code = _validate_code(code)

    try:
        lock_user_entitlements(user_id)

        # First, look for an administrator-assigned entitlement.
        assigned = (
            Entitlement.query
            .filter_by(
                user_id=user_id,
                code=code,
                status="ASSIGNED",
            )
            .order_by(Entitlement.id.desc())
            .with_for_update()
            .first()
        )

        if assigned is not None:
            assigned.status = "ACTIVE"
            assigned.expires_at = None

            db.session.flush()
            db.session.commit()

            assigned._just_activated = True
            return assigned

        # If no assignment exists, check whether this exact VIP
        # entitlement has already been activated.
        active = (
            Entitlement.query
            .filter_by(
                user_id=user_id,
                code=code,
                status="ACTIVE",
            )
            .order_by(Entitlement.id.desc())
            .with_for_update()
            .first()
        )

        if active is not None:
            # No database change is needed.
            db.session.rollback()

            active._just_activated = False
            return active

        db.session.rollback()

        raise ValueError(
            "vip_code_not_assigned_to_user"
        )

    except Exception:
        db.session.rollback()
        raise
