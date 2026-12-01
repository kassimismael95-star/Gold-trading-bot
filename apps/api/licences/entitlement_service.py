
"""Transactional entitlement expiry and revocation operations.

Supported entitlement codes:
- BOSSMODE98
- BOSSMODE99
- BOSSMODE01D

Paid subscription entitlement granting has been removed.
"""

from datetime import datetime, timezone

from sqlalchemy import distinct

from ..extensions import db
from ..models import Entitlement

from .service import (
    VIP_CODES,
    TRIAL_CODE,
    _utc,
    lock_user_entitlements,
)


ALLOWED_CODES = VIP_CODES | {TRIAL_CODE}


def grant_paid_entitlement(*args, **kwargs):
    """Reject legacy paid-entitlement requests.

    Retained only as a compatibility guard for any older caller.
    No paid subscription entitlement can be created.
    """
    raise ValueError("paid_subscriptions_not_supported")


def expire_due_entitlements(now=None):
    """Expire due entitlements under each customer's shared lock.

    Existing open trading positions must continue to be managed
    independently. This operation only changes licence status.
    """

    try:
        now = _utc(
            now if now is not None else datetime.now(timezone.utc)
        )

        if now is None:
            raise ValueError("invalid_expiry_time")

        # Fetch candidate customer IDs first. The actual entitlement
        # rows are rechecked after acquiring each customer's lock.
        user_ids = [
            row[0]
            for row in (
                db.session.query(
                    distinct(Entitlement.user_id)
                )
                .filter(
                    Entitlement.status == "ACTIVE",
                    Entitlement.expires_at.isnot(None),
                    Entitlement.expires_at <= now,
                    Entitlement.code.in_(ALLOWED_CODES),
                )
                .all()
            )
        ]

        expired_count = 0

        for user_id in user_ids:
            lock_user_entitlements(user_id)

            # Recheck after obtaining the lock. This prevents the
            # scheduler from expiring an entitlement that was renewed
            # or otherwise changed while the scheduler was waiting.
            rows = (
                Entitlement.query
                .filter(
                    Entitlement.user_id == user_id,
                    Entitlement.status == "ACTIVE",
                    Entitlement.expires_at.isnot(None),
                    Entitlement.expires_at <= now,
                    Entitlement.code.in_(ALLOWED_CODES),
                )
                .with_for_update()
                .all()
            )

            for row in rows:
                expiry = _utc(row.expires_at)

                if expiry is not None and expiry <= now:
                    row.status = "EXPIRED"
                    expired_count += 1

        db.session.commit()

        return expired_count

    except Exception:
        db.session.rollback()
        raise


def revoke_user_entitlements(user_id, code=None):
    """Revoke active direct entitlements under the shared user lock."""

    user_id = lock_user_entitlements(user_id)

    normalized_code = None

    if code is not None:
        if not isinstance(code, str):
            raise ValueError("invalid_licence_code")

        normalized_code = code.strip().upper()

        if normalized_code not in ALLOWED_CODES:
            raise ValueError("invalid_licence_code")

    try:
        query = Entitlement.query.filter(
            Entitlement.user_id == user_id,
            Entitlement.status == "ACTIVE",
            Entitlement.code.in_(ALLOWED_CODES),
        )

        if normalized_code is not None:
            query = query.filter(
                Entitlement.code == normalized_code
            )

        rows = query.with_for_update().all()

        for row in rows:
            row.status = "REVOKED"

        db.session.commit()

        return len(rows)

    except Exception:
        db.session.rollback()
        raise
