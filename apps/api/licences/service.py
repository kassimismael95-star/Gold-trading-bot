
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
    """Return every currently valid ACTIVE entitlement."""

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

    return [
        row
        for row in rows
        if row.expires_at is None or _utc(row.expires_at) > now
    ]


def active_entitlement(user_id, now=None):
    """Return the newest currently valid ACTIVE entitlement."""

    entitlements = _valid_entitlements(user_id, now)

    return entitlements[0] if entitlements else None


def has_valid_vip_entitlement(user_id, now=None):
    """Check whether the customer has valid VIP access."""

    return any(
        row.code in VIP_CODES
        for row in _valid_entitlements(user_id, now)
    )


def has_valid_trial_entitlement(user_id, now=None):
    """Check whether the customer has valid trial access."""

    return any(
        row.code == TRIAL_CODE
        for row in _valid_entitlements(user_id, now)
    )


def has_valid_paid_entitlement(user_id, now=None):
    """Check whether the customer has valid paid access."""

    return any(
        row.code == PAID_CODE
        for row in _valid_entitlements(user_id, now)
    )


def can_start_new_entries(user_id, now=None):
    """Authorize new trade entries only.

    Licence expiry or revocation must never disable management
    of positions that are already open.
    """

    return bool(_valid_entitlements(user_id, now))
