"""Trial lifecycle: 24h access, 96h cooldown after expiry, two uses."""

from datetime import datetime, timezone, timedelta

from ..extensions import db
from ..models import Entitlement
from .service import (
    TRIAL_CODE,
    TRIAL_HOURS,
    TRIAL_COOLDOWN_HOURS,
    MAX_TRIALS,
    has_valid_vip_entitlement,
    has_valid_paid_entitlement,
    lock_user_entitlements,
    _utc,
)


def activate_trial(user_id, now=None):
    """Return ``(entitlement, error, eligible_at)`` for a trial request."""
    try:
        user_id = lock_user_entitlements(user_id)
    except ValueError:
        return None, "user_id_required", None

    now = _utc(now or datetime.now(timezone.utc))

    try:
        # The same per-customer PostgreSQL lock is used by VIP and paid
        # activation, preventing overlapping trial/paid/VIP grants.
        if (
            has_valid_vip_entitlement(user_id, now)
            or has_valid_paid_entitlement(user_id, now)
        ):
            db.session.rollback()
            return None, "active_paid_or_vip_access", None

        trials = (
            Entitlement.query
            .filter_by(user_id=user_id, code=TRIAL_CODE)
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

            eligible_at = expiry + timedelta(hours=TRIAL_COOLDOWN_HOURS)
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
