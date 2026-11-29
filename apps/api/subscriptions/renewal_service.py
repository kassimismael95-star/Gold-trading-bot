"""Renewal date calculation preserving unexpired customer time."""

from datetime import datetime, timezone

from ..models import Subscription, Entitlement


def _utc(value):
    if value is None:
        return None

    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)

    return value.astimezone(timezone.utc)


def renewal_start(user_id, now=None):
    if not user_id:
        raise ValueError("user_id_required")

    now = _utc(now or datetime.now(timezone.utc))
    candidates = [now]

    subscriptions = Subscription.query.filter_by(
        user_id=user_id,
        status="ACTIVE",
    ).all()

    for row in subscriptions:
        expiry = _utc(row.expires_at)

        if expiry and expiry > now:
            candidates.append(expiry)

    entitlements = Entitlement.query.filter_by(
        user_id=user_id,
        status="ACTIVE",
    ).all()

    for row in entitlements:
        expiry = _utc(row.expires_at)

        if expiry and expiry > now:
            candidates.append(expiry)

    return max(candidates)
