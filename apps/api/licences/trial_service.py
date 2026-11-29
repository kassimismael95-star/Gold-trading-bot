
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


# Must match the VIP service namespace.
# This serializes trial and VIP operations for each customer.
ENTITLEMENT_LOCK_NAMESPACE = 731943


def _utc(value):
    if value is None:
        return None

    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)

    return value.astimezone(timezone.utc)


def _validate_user_id(user_id):
    if isinstance(user_id, bool):
        raise ValueError("invalid_user_id")

    try:
        user_id = int(user_id)
    except (TypeError, ValueError):
        raise ValueError("invalid_user_id")

    if user_id <= 0 or user_id > 2147483647:
        raise ValueError("invalid_user_id")

    return user_id


def activate_trial(user_id, now=None):
    """Activate a trial if the customer satisfies eligibility rules.

    Returns:
        (entitlement, error, eligible_at)
    """

    try:
        user_id = _validate_user_id(user_id)
    except ValueError:
        return None, "user_id_required", None

    now = _utc(now or datetime.now(timezone.utc))

    try:
        # Serialize trial and VIP operations for this customer.
        db.session.execute(
            text("""
                SELECT pg_advisory_xact_lock(
                    CAST(:namespace AS INTEGER),
                    CAST(:user_id AS INTEGER)
                )
            """),
            {
                "namespace": ENTITLEMENT_LOCK_NAMESPACE,
                "user_id": user_id,
            },
        )

        # Do not issue a trial when paid or VIP access is valid.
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

        # Maximum of two trial activations, including expired trials.
        if len(trials) >= MAX_TRIALS:
            db.session.rollback()
            return None, "trial_limit_reached", None

        # Enforce the cooldown after the previous trial expires.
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
