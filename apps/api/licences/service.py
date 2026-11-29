
"""Central licence and entitlement authorization rules."""

from datetime import datetime, timezone

from ..models import Entitlement


VIP_CODES = {"BOSSMODE98", "BOSSMODE99"}

TRIAL_CODE = "BOSSMODE01D"
PAID_CODE = "BOSSMODE30D"

TRIAL_HOURS = 24
TRIAL_COOLDOWN_HOURS = 96
MAX_TRIALS = 2


def _utc(value):
    """Normalize a datetime to timezone-aware UTC."""

    if value is None:
        return None

    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)

    return value.astimezone(timezone.utc)


def active_entitlement(user_id, now=None):
    """Return the newest currently valid active entitlement.

    An entitlement without an expiry is treated as permanent.
    Expired and revoked entitlements are never returned.
    """

    if not user_id:
        return None

    now = _utc(now or datetime.now(timezone.utc))

    rows = (
        Entitlement.query
        .filter_by(
            user_id=user_id,
            status="ACTIVE",
        )
        .order_by(Entitlement.id.desc())
        .all()
    )

    for row in rows:
        expiry = _utc(row.expires_at)

        if expiry is None or expiry > now:
            return row

    return None


def has_valid_vip_entitlement(user_id, now=None):
    """Check whether the user has a valid permanent VIP licence."""

    entitlement = active_entitlement(user_id, now)

    return bool(
        entitlement
        and entitlement.code in VIP_CODES
    )


def has_valid_trial_entitlement(user_id, now=None):
    """Check whether the user has a valid trial entitlement."""

    entitlement = active_entitlement(user_id, now)

    return bool(
        entitlement
        and entitlement.code == TRIAL_CODE
    )


def has_valid_paid_entitlement(user_id, now=None):
    """Check whether the user has a valid paid entitlement."""

    entitlement = active_entitlement(user_id, now)

    return bool(
        entitlement
        and entitlement.code == PAID_CODE
    )


def can_start_new_entries(user_id, now=None):
    """Determine whether the user may start new trades.

    This checks entitlement authorization only. It does not manage
    existing positions or interfere with post-entry trade supervision.
    """

    return active_entitlement(user_id, now) is not None
