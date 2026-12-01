
"""Trial lifecycle: 24-hour access, 96-hour cooldown, two activations.

Rules:
- Each trial lasts 24 hours.
- The second trial becomes eligible 96 hours after the first expires.
- Each customer can activate at most two trials.
- Active VIP access prevents trial activation.
- Expired trials remain in the customer's activation history.

All trial activation changes use the shared per-user entitlement lock.
"""

from datetime import datetime, timezone, timedelta

from sqlalchemy import func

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
    """Return (entitlement, error, eligible_at) for a trial request."""

    # --------------------------------------------------------
    # Validate user and activation time
    # --------------------------------------------------------

    try:
        user_id = lock_user_entitlements(user_id)
    except (TypeError, ValueError, OverflowError):
        db.session.rollback()
        return None, "user_id_required", None

    try:
        now = _utc(
            now if now is not None else datetime.now(timezone.utc)
        )

        if now is None:
            db.session.rollback()
            return None, "invalid_activation_time", None

    except (TypeError, ValueError, OverflowError):
        db.session.rollback()
        return None, "invalid_activation_time", None

    try:
        # ----------------------------------------------------
        # An active VIP licence prevents trial activation.
        # VIP and trial operations use the same advisory lock.
        # ----------------------------------------------------

        if has_valid_vip_entitlement(user_id, now):
            db.session.rollback()
            return None, "active_vip_access", None

        # ----------------------------------------------------
        # Retrieve and lock all historical trial records.
        # Count expired trials too.
        # ----------------------------------------------------

        trials = (
            Entitlement.query
            .filter(
                Entitlement.user_id == user_id,
                func.upper(func.trim(Entitlement.code)) == TRIAL_CODE,
            )
            .order_by(Entitlement.id.asc())
            .with_for_update()
            .all()
        )

        # ----------------------------------------------------
        # Enforce the maximum number of trial activations.
        # ----------------------------------------------------

        if len(trials) >= MAX_TRIALS:
            db.session.rollback()
            return None, "trial_limit_reached", None

        # ----------------------------------------------------
        # Enforce cooldown after the previous trial expires.
        # ----------------------------------------------------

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

        # ----------------------------------------------------
        # Create the new 24-hour trial.
        # ----------------------------------------------------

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
