"""Mark due paid subscriptions and entitlements expired."""

from datetime import datetime, timezone

from ..extensions import db
from ..models import Subscription, Entitlement
from ..licences.service import _utc


def expire_due(now=None):
    now = _utc(now or datetime.now(timezone.utc))
    subscriptions = (
        Subscription.query
        .filter(
            Subscription.status == "ACTIVE",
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
        if _utc(row.expires_at) <= now:
            row.status = "EXPIRED"
    for row in entitlements:
        if _utc(row.expires_at) <= now:
            row.status = "EXPIRED"

    if subscriptions or entitlements:
        db.session.commit()
    return {
        "subscriptions": len(subscriptions),
        "entitlements": len(entitlements),
    }
