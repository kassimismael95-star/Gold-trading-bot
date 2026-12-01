
"""Central licence and entitlement authorization rules.

PostgreSQL advisory locks serialize all licence-changing operations for a
customer. The lock namespace is shared by trials and VIP assignment/activation.

Only these licenses authorize new trading entries:
- BOSSMODE98
- BOSSMODE99
- BOSSMODE01D

Paid subscription authorization has been removed.
"""

from datetime import datetime, timezone

from sqlalchemy import text

from ..extensions import db
from ..models import Entitlement

VIP_CODES = {"BOSSMODE98", "BOSSMODE99"}
TRIAL_CODE = "BOSSMODE01D"

TRIAL_HOURS = 24
TRIAL_COOLDOWN_HOURS = 96
MAX_TRIALS = 2

# Keep this namespace identical in every service that changes a customer's
# entitlement state.
ENTITLEMENT_LOCK_NAMESPACE = 731943


def _utc(value):
    """Normalize a datetime to timezone-aware UTC."""
    if value is None:
        return None

    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)

    return value.astimezone(timezone.utc)


def validate_user_id(user_id):
    """Validate IDs against the project's signed SQL INTEGER primary key."""
    if isinstance(user_id, bool):
        raise ValueError("invalid_user_id")

    try:
        value = int(user_id)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("invalid_user_id")

    if value <= 0 or value > 2147483647:
        raise ValueError("invalid_user_id")

    return value


def lock_user_entitlements(user_id):
    """Acquire a transaction-scoped per-user lock on PostgreSQL.

    SQLite does not implement advisory locks; the function intentionally
    becomes a no-op there so local unit tests can use SQLite. Production must
    use PostgreSQL, as enforced by production configuration validation.
    """
    user_id = validate_user_id(user_id)
    bind = db.session.get_bind()

    if bind.dialect.name == "postgresql":
        db.session.execute(
            text("SELECT pg_advisory_xact_lock(:namespace, :user_id)"),
            {
                "namespace": ENTITLEMENT_LOCK_NAMESPACE,
                "user_id": user_id,
            },
        )

    return user_id


def _valid_entitlements(user_id, now=None):
    """Return all currently valid ACTIVE entitlements, newest first."""
    if not user_id:
        return []

    user_id = validate_user_id(user_id)
    now = _utc(now or datetime.now(timezone.utc))

    rows = (
        Entitlement.query
        .filter_by(user_id=user_id, status="ACTIVE")
        .order_by(Entitlement.id.desc())
        .all()
    )

    return [
        row
        for row in rows
        if row.expires_at is None or _utc(row.expires_at) > now
    ]


def active_entitlement(user_id, now=None):
    """Return the newest valid ACTIVE entitlement, if any."""
    rows = _valid_entitlements(user_id, now)
    return rows[0] if rows else None


def has_valid_vip_entitlement(user_id, now=None):
    """Return whether the user has an active VIP license."""
    return any(
        row.code in VIP_CODES
        for row in _valid_entitlements(user_id, now)
    )


def has_valid_trial_entitlement(user_id, now=None):
    """Return whether the user has an active trial license."""
    return any(
        row.code == TRIAL_CODE
        for row in _valid_entitlements(user_id, now)
    )


def can_start_new_entries(user_id, now=None):
    """Authorize new entries only; never use this to stop position management.

    Paid subscriptions and BOSSMODE30D no longer grant trading access.
    Existing open positions must continue to be managed separately.
    """
    if not user_id:
        return False

    allowed_codes = VIP_CODES | {TRIAL_CODE}

    return any(
        row.code in allowed_codes
        for row in _valid_entitlements(user_id, now)
    )
