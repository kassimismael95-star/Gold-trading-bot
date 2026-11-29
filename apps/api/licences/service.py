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


def _valid_entitlements(user_id, now=None):
    """Return all currently valid active entitlements."""

    if not user_id:
        return []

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

    valid = []

    for row in rows:
        expiry = _utc(row.expires_at)

        if expiry is None or expiry > now:
            valid.append(row)

    return valid


def active_entitlement(user_id, now=None):
    """Return the newest currently valid active entitlement."""

    entitlements = _valid_entitlements(user_id, now)

    return entitlements[0] if entitlements else None


def has_valid_vip_entitlement(user_id, now=None):
    """Check for any valid VIP entitlement."""

    return any(
        row.code in VIP_CODES
        for row in _valid_entitlements(user_id, now)
    )


def has_valid_trial_entitlement(user_id, now=None):
    """Check for any valid trial entitlement."""

    return any(
        row.code == TRIAL_CODE
        for row in _valid_entitlements(user_id, now)
    )


def has_valid_paid_entitlement(user_id, now=None):
    """Check for any valid paid entitlement."""

    return any(
        row.code == PAID_CODE
        for row in _valid_entitlements(user_id, now)
    )


def can_start_new_entries(user_id, now=None):
    """Check whether the customer may start new trades.

    This controls new entries only. Existing open positions must
    continue to receive post-entry management after licence expiry.
    """

    return bool(_valid_entitlements(user_id, now))
