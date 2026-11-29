
"""Mark due paid subscription and entitlement records expired."""

from datetime import datetime, timezone

from ..extensions import db
from ..models import Subscription, Entitlement


def _utc_now(value=None):
    """Return a timezone-aware UTC datetime."""

    value = value or datetime.now(timezone.utc)

    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)

    return value.astimezone(timezone.utc)


def expire_due(now=None):
    """Expire subscriptions and entitlements whose expiry has passed.

    This function does not delete records, revoke unrelated active
    subscriptions, or change wallet balances.
    """

    now = _utc_now(now)

    expired_subscriptions = 0
    expired_entitlements = 0

    try:
        # Lock selected rows so concurrent expiry workers do not
        # unnecessarily process the same records.
        subscriptions = (
            Subscription.query
            .filter(
                Subscription.status == "ACTIVE",
                Subscription.expires_at.isnot(None),
                Subscription.expires_at <= now,
            )
            .with_for_update(skip_locked=True)
            .all()
        )

        entitlements = (
            Entitlement.query
            .filter(
                Entitlement.status == "ACTIVE",
                Entitlement.expires_at.isnot(None),
                Entitlement.expires_at <= now,
            )
            .with_for_update(skip_locked=True)
            .all()
        )

        for row in subscriptions:
            row.status = "EXPIRED"
            expired_subscriptions += 1

        for row in entitlements:
            row.status = "EXPIRED"
            expired_entitlements += 1

        if expired_subscriptions or expired_entitlements:
            db.session.commit()

        return {
            "subscriptions": expired_subscriptions,
            "entitlements": expired_entitlements,
            "checked_at": now.isoformat(),
        }

    except Exception:
        db.session.rollback()
        raise
