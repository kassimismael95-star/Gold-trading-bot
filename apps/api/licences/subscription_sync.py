"""Synchronize paid subscriptions with one current paid entitlement."""

from datetime import datetime, timezone

from ..extensions import db
from ..models import Entitlement
from .service import PAID_CODE, _utc, lock_user_entitlements


def sync_paid_entitlement(user_id, expires_at):
    """Create/update paid entitlement inside the caller's transaction."""
    user_id = lock_user_entitlements(user_id)
    if not isinstance(expires_at, datetime):
        raise ValueError("valid_subscription_expiry_required")
    expires_at = _utc(expires_at)

    rows = (
        Entitlement.query
        .filter_by(user_id=user_id, code=PAID_CODE)
        .order_by(Entitlement.id.desc())
        .with_for_update()
        .all()
    )

    entitlement = rows[0] if rows else None
    for older in rows[1:]:
        if older.status == "ACTIVE":
            older.status = "SUPERSEDED"

    if entitlement is None:
        entitlement = Entitlement(
            user_id=user_id,
            code=PAID_CODE,
            status="ACTIVE",
            expires_at=expires_at,
        )
        db.session.add(entitlement)
    else:
        entitlement.status = "ACTIVE"
        entitlement.expires_at = expires_at

    return entitlement
