"""Transactional grant, expiry, and revocation operations."""

from datetime import datetime, timezone

from ..extensions import db
from ..models import Entitlement
from .service import PAID_CODE, _utc, lock_user_entitlements


def grant_paid_entitlement(user_id, expires_at):
    """Create or extend the single current paid entitlement for a user.

    The caller owns the surrounding transaction and commits it together with
    the corresponding verified payment/subscription records.
    """
    user_id = lock_user_entitlements(user_id)
    expires_at = _utc(expires_at)
    if expires_at is None:
        raise ValueError("valid_subscription_expiry_required")

    rows = (
        Entitlement.query
        .filter_by(user_id=user_id, code=PAID_CODE)
        .order_by(Entitlement.id.desc())
        .with_for_update()
        .all()
    )
    row = rows[0] if rows else None
    for older in rows[1:]:
        if older.status == "ACTIVE":
            older.status = "SUPERSEDED"

    if row is None:
        row = Entitlement(
            user_id=user_id,
            code=PAID_CODE,
            status="ACTIVE",
            expires_at=expires_at,
        )
        db.session.add(row)
    else:
        row.status = "ACTIVE"
        row.expires_at = expires_at
    return row


def expire_due_entitlements(now=None):
    """Expire due entitlements without overwriting concurrent renewals."""
    now = _utc(now or datetime.now(timezone.utc))
    rows = (
        Entitlement.query
        .filter(
            Entitlement.status == "ACTIVE",
            Entitlement.expires_at.isnot(None),
            Entitlement.expires_at <= now,
        )
        .with_for_update(skip_locked=True)
        .all()
    )
    for row in rows:
        expiry = _utc(row.expires_at)
        if expiry is not None and expiry <= now:
            row.status = "EXPIRED"
    if rows:
        db.session.commit()
    return len(rows)


def revoke_user_entitlements(user_id, code=None):
    """Revoke entitlements for one user under the shared per-user lock."""
    user_id = lock_user_entitlements(user_id)
    query = Entitlement.query.filter_by(user_id=user_id, status="ACTIVE")
    if code:
        query = query.filter_by(code=str(code).strip().upper())
    rows = query.with_for_update().all()
    for row in rows:
        row.status = "REVOKED"
    if rows:
        db.session.commit()
    else:
        db.session.rollback()
    return len(rows)
