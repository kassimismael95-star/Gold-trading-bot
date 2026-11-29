
"""Trial lifecycle policy: 24h access, 96h cooldown, two uses."""

from datetime import datetime, timezone, timedelta

from sqlalchemy import text

from ..extensions import db
from ..models import Entitlement

from .service import (
    TRIAL_CODE,
    TRIAL_HOURS,
    TRIAL_COOLDOWN_HOURS,
    MAX_TRIALS,
    has_valid_vip_entitlement,
    has_valid_paid_entitlement,
)


# Dedicated PostgreSQL advisory-lock key for trial activation.
TRIAL_LOCK_NAMESPACE = 731942
TRIAL_LOCK_KEY = 1


def _utc(value):
    if value is None:
        return None

    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)

    return value.astimezone(timezone.utc)


def activate_trial(user_id, now=None):
    """Activate a trial if the user satisfies trial eligibility rules.

    Returns:
        (entitlement, error, eligible_at)
    """

    if not user_id:
        return None, "user_id_required", None

    now = _utc(now or datetime.now(timezone.utc))

    try:
        # Serialize trial activation requests for this customer.
        # The transaction-level lock releases automatically at commit
        # or rollback.
        db.session.execute(
            text(
                "SELECT pg_advisory_xact_lock(:namespace, :lock_key)"
            ),
            {
                "namespace": TRIAL_LOCK_NAMESPACE,
                "lock_key": int(user_id),
            },
        )

        # Existing permanent or paid access makes a trial unnecessary.
        if (
            has_valid_vip_entitlement(user_id, now)
            or has_valid_paid_entitlement(user_id, now)
        ):
            db.session.rollback()
            return None, "active_paid_or_vip_access", None

        trials = (
            Entitlement.query
            .filter_by(
                user_id=user_id,
                code=TRIAL_CODE,
            )
            .order_by(Entitlement.id.asc())
            .with_for_update()
            .all()
        )

        if len(trials) >= MAX_TRIALS:
            db.session.rollback()
            return None, "trial_limit_reached", None

        if trials:
            expiry = _utc(trials[-1].expires_at)

            if expiry is None:
                db.session.rollback()
                return None, "trial_history_invalid", None

            eligible_at = (
                expiry + timedelta(hours=TRIAL_COOLDOWN_HOURS)
            )

            if now < eligible_at:
                db.session.rollback()
                return None, "trial_cooldown_active", eligible_at

        row = Entitlement(
            user_id=user_id,
            code=TRIAL_CODE,
            status="ACTIVE",
            expires_at=now + timedelta(hours=TRIAL_HOURS),
        )

        db.session.add(row)
        db.session.commit()

        return row, None, None

    except Exception:
        db.session.rollback()
        raise
