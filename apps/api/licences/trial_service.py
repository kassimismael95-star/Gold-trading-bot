
"""Trial lifecycle: 24-hour access, 96-hour cooldown, two activations."""

from datetime import datetime, timezone, timedelta

from ..extensions import db
from ..models import Entitlement

from .service import (
    TRIAL_CODE,
    TRIAL_HOURS,
    TRIAL_COOLDOWN_HOURS,
    MAX_TRIALS,
    has_valid_vip_entitlement,
    lock_user_entitlements,
    _utc,
)


def activate_trial(user_id, now=None):
    """Return (entitlement, error, eligible_at) for a trial request.

    Rules:
    - Each trial lasts TRIAL_HOURS.
    - The next trial becomes eligible TRIAL_COOLDOWN_HOURS after expiry.
    - A user can activate at most MAX_TRIALS trials.
    - Existing valid VIP access prevents trial activation.
    """

    try:
        user_id = lock_user_entitlements(user_id)
    except ValueError:
        return None, "user_id_required", None

    now = _utc(now or datetime.now(timezone.utc))

    if now is None:
        return None, "invalid_activation_time", None

    try:
        # VIP access and trial activation share the same user lock.
        if has_valid_vip_entitlement(user_id, now):
            db.session.rollback()
            return None, "active_vip_access", None

        # Lock existing trial records while checking activation history.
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

        # Count every historical trial, including expired trials.
        if len(trials) >= MAX_TRIALS:
            db.session.rollback()
            return None, "trial_limit_reached", None

        if trials:
            previous_trial = trials[-1]
            previous_expiry = _utc(previous_trial.expires_at)

            if previous_expiry is None:
                db.session.rollback()
                return None, "trial_history_invalid", None

            eligible_at = (
                previous_expiry
                + timedelta(hours=TRIAL_COOLDOWN_HOURS)
            )

            if now < eligible_at:
                db.session.rollback()
                return (
                    None,
                    "trial_cooldown_active",
                    eligible_at,
                )

        # Create the next trial only after all checks pass.
        row = Entitlement(
            user_id=user_id,
            code=TRIAL_CODE,
            status="ACTIVE",
            expires_at=(
                now + timedelta(hours=TRIAL_HOURS)
            ),
        )

        db.session.add(row)
        db.session.commit()

        return row, None, None

    except Exception:
        db.session.rollback()
        raise
