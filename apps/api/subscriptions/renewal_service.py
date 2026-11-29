"""Renewal calculation that preserves all unexpired paid time."""

from datetime import datetime, timezone

from ..models import Subscription, Entitlement
from ..licences.service import _utc


def renewal_start(user_id, now=None):
    if not user_id:
        raise ValueError("user_id_required")
    now = _utc(now or datetime.now(timezone.utc))
    candidates = [now]

    for row in Subscription.query.filter_by(
        user_id=user_id, status="ACTIVE"
    ).all():
        expiry = _utc(row.expires_at)
        if expiry and expiry > now:
            candidates.append(expiry)

    for row in Entitlement.query.filter_by(
        user_id=user_id, status="ACTIVE"
    ).all():
        expiry = _utc(row.expires_at)
        if expiry and expiry > now:
            candidates.append(expiry)

    return max(candidates)
