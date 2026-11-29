
"""Trial lifecycle policy: 24h access, 96h cooldown, two uses."""

from datetime import datetime, timezone, timedelta

from ..extensions import db
from ..models import Entitlement

from .service import (
    TRIAL_CODE,
    TRIAL_HOURS,
    TRIAL_COOLDOWN_HOURS,
    MAX_TRIALS,
)


def _utc(value):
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
            return None, "trial_limit_reached", None

        if trials:
            expiry = trials[-1].expires_at

            if expiry is None:
                return None, "trial_history_invalid", None

            eligible_at = (
                _utc(expiry)
                + timedelta(hours=TRIAL_COOLDOWN_HOURS)
            )

            if now < eligible_at:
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
