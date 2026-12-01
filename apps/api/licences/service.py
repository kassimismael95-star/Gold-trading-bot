
"""Central licence and entitlement authorization rules.

PostgreSQL advisory locks serialize all licence-changing operations for a
customer. The lock namespace must be shared by trial and VIP services.

Only these licence codes authorize new trading entries:
- BOSSMODE98
- BOSSMODE99
- BOSSMODE01D

Paid subscription authorization is not supported.

IMPORTANT:
Licence expiry blocks NEW entries only. Existing open positions must
continue to be managed independently by the trading supervisor.
"""

from datetime import datetime, timezone

from sqlalchemy import text

from ..extensions import db
from ..models import Entitlement


# ============================================================
# AUTHORISED LICENCE CODES
# ============================================================

VIP_CODES = frozenset({
    "BOSSMODE98",
    "BOSSMODE99",
})

TRIAL_CODE = "BOSSMODE01D"

TRIAL_HOURS = 24
TRIAL_COOLDOWN_HOURS = 96
MAX_TRIALS = 2

# This namespace must remain identical in every service that
# changes a customer's entitlement state.
ENTITLEMENT_LOCK_NAMESPACE = 731943

MAX_USER_ID = 2147483647


# ============================================================
# DATETIME VALIDATION
# ============================================================

def _utc(value):
    """Normalize a datetime to timezone-aware UTC."""

    if value is None:
        return None

    if not isinstance(value, datetime):
        raise ValueError("invalid_datetime")

    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)

    return value.astimezone(timezone.utc)


# ============================================================
# USER ID VALIDATION
# ============================================================

def validate_user_id(user_id):
    """Validate a positive signed SQL INTEGER user ID."""

    if isinstance(user_id, bool):
        raise ValueError("invalid_user_id")

    if isinstance(user_id, int):
        value = user_id

    elif isinstance(user_id, str):
        candidate = user_id.strip()

        if not candidate or not candidate.isdecimal():
            raise ValueError("invalid_user_id")

        try:
            value = int(candidate)
        except (TypeError, ValueError, OverflowError):
            raise ValueError("invalid_user_id")

    else:
        raise ValueError("invalid_user_id")

    if value <= 0 or value > MAX_USER_ID:
        raise ValueError("invalid_user_id")

    return value


# ============================================================
# CUSTOMER ENTITLEMENT LOCK
# ============================================================

def lock_user_entitlements(user_id):
    """Acquire a transaction-scoped lock for one customer's licences.

    PostgreSQL advisory locks serialize concurrent licence changes,
    including the first activation when no entitlement row exists.

    SQLite does not support PostgreSQL advisory locks. Local SQLite
    tests therefore use a no-op implementation. Production must use
    PostgreSQL.
    """

    user_id = validate_user_id(user_id)

    bind = db.session.get_bind()

    if bind.dialect.name == "postgresql":
        db.session.execute(
            text(
                "SELECT pg_advisory_xact_lock("
                ":namespace, :user_id)"
            ),
            {
                "namespace": ENTITLEMENT_LOCK_NAMESPACE,
                "user_id": user_id,
            },
        )

    return user_id


# ============================================================
# ENTITLEMENT RETRIEVAL
# ============================================================

def _valid_entitlements(user_id, now=None):
    """Return valid ACTIVE entitlements, newest first."""

    if user_id is None:
        return []

    user_id = validate_user_id(user_id)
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

    valid_rows = []

    for row in rows:
        expiry = _utc(row.expires_at)

        # VIP entitlements may have no expiry.
        if expiry is None or expiry > now:
            valid_rows.append(row)

    return valid_rows


def active_entitlement(user_id, now=None):
    """Return the newest valid ACTIVE entitlement, if one exists."""

    rows = _valid_entitlements(user_id, now)

    return rows[0] if rows else None


# ============================================================
# LICENCE TYPE CHECKS
# ============================================================

def has_valid_vip_entitlement(user_id, now=None):
    """Check whether the customer has a valid VIP entitlement."""

    return any(
        str(row.code or "").strip().upper() in VIP_CODES
        for row in _valid_entitlements(user_id, now)
    )


def has_valid_trial_entitlement(user_id, now=None):
    """Check whether the customer has a valid trial entitlement."""

    return any(
        str(row.code or "").strip().upper() == TRIAL_CODE
        for row in _valid_entitlements(user_id, now)
    )


# ============================================================
# NEW ENTRY AUTHORIZATION
# ============================================================

def can_start_new_entries(user_id, now=None):
    """Return whether a customer may open NEW trading positions.

    Only BOSSMODE98, BOSSMODE99 and BOSSMODE01D are accepted.

    This function must not be used to stop management of positions
    that are already open.
    """

    if user_id is None:
        return False

    try:
        rows = _valid_entitlements(user_id, now)
    except (TypeError, ValueError, OverflowError):
        return False

    allowed_codes = VIP_CODES | {TRIAL_CODE}

    return any(
        str(row.code or "").strip().upper() in allowed_codes
        for row in rows
    )
