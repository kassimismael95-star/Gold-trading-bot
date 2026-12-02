
"""Customer licence activation service.

Supported direct licences:
- BOSSMODE98: VIP access
- BOSSMODE99: VIP access
- BOSSMODE01D: limited trial access

VIP codes can be activated by any authenticated customer.
VIP codes are reusable across customer accounts and repeat activation
for the same customer returns their existing VIP entitlement.

Paid subscriptions and BOSSMODE30D are not supported.
"""

from datetime import datetime, timezone

from ..extensions import db
from ..models import Entitlement

from .service import (
    VIP_CODES,
    TRIAL_CODE,
    validate_user_id,
    lock_user_entitlements,
    _utc,
)


def activate_trial_for_user(user_id, now=None):
    """Activate a trial using the existing per-customer trial policy."""
    user_id = validate_user_id(user_id)

    from .trial_service import activate_trial

    return activate_trial(
        user_id=user_id,
        now=now,
    )


def activate_vip_for_user(user_id, code):
    """Activate a reusable VIP code for the specified customer.

    The code is not globally consumed and is not restricted to a
    previously administrator-assigned entitlement.

    Existing VIP entitlement:
        Return the existing entitlement without creating a duplicate.

    Previously assigned entitlement:
        Convert it to ACTIVE.

    No existing entitlement:
        Create a new ACTIVE VIP entitlement.
    """

    user_id = validate_user_id(user_id)
    code = str(code or "").strip().upper()

    if code not in VIP_CODES:
        raise ValueError("invalid_vip_license_code")

    try:
        lock_user_entitlements(user_id)

        # First, look for an existing VIP entitlement for this customer.
        existing = (
            Entitlement.query
            .filter(
                Entitlement.user_id == user_id,
                Entitlement.code == code,
                Entitlement.status == "ACTIVE",
            )
            .order_by(Entitlement.id.desc())
            .with_for_update()
            .first()
        )

        if existing is not None:
            # VIP is indefinite. Restore its no-expiry status if needed.
            existing.expires_at = None
            db.session.commit()

            existing._just_activated = False
            return existing

        # Support VIP records previously assigned by an administrator.
        assigned = (
            Entitlement.query
            .filter(
                Entitlement.user_id == user_id,
                Entitlement.code == code,
                Entitlement.status == "ASSIGNED",
            )
            .order_by(Entitlement.id.desc())
            .with_for_update()
            .first()
        )

        if assigned is not None:
            assigned.status = "ACTIVE"
            assigned.expires_at = None

            db.session.commit()

            assigned._just_activated = True
            return assigned

        # No entitlement exists for this user and code.
        # Create VIP directly for this customer.
        row = Entitlement(
            user_id=user_id,
            code=code,
            status="ACTIVE",
            expires_at=None,
        )

        db.session.add(row)
        db.session.commit()

        row._just_activated = True
        return row

    except Exception:
        db.session.rollback()
        raise
