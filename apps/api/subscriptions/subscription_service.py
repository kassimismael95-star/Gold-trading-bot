
"""Create payment-linked subscription history idempotently."""

from datetime import datetime, timezone

from ..extensions import db
from ..models import Subscription


def _normalize_datetime(value, field_name):
    if not isinstance(value, datetime):
        raise ValueError(f"invalid_{field_name}")

    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)

    return value.astimezone(timezone.utc)


def create_for_payment(payment, start_at, expires_at):
    """Create one subscription record for a payment.

    The caller is responsible for verifying the payment and committing
    the surrounding payment activation transaction.
    """

    if payment is None or not getattr(payment, "id", None):
        raise ValueError("invalid_payment")

    if not payment.user_id:
        raise ValueError("payment_user_missing")

    if not payment.plan_code:
        raise ValueError("payment_plan_missing")

    if payment.status != "SUCCESS":
        raise ValueError("payment_not_successful")

    start_at = _normalize_datetime(
        start_at,
        "subscription_start",
    )

    expires_at = _normalize_datetime(
        expires_at,
        "subscription_expiry",
    )

    if expires_at <= start_at:
        raise ValueError("invalid_subscription_period")

    existing = Subscription.query.filter_by(
        payment_id=payment.id
    ).first()

    if existing is not None:
        # Do not silently reuse a record linked to different details.
        if (
            existing.user_id != payment.user_id
            or existing.plan_code != payment.plan_code
            or existing.starts_at != start_at
            or existing.expires_at != expires_at
        ):
            raise ValueError(
                "existing_subscription_payment_mismatch"
            )

        return existing

    row = Subscription(
        user_id=payment.user_id,
        payment_id=payment.id,
        plan_code=payment.plan_code,
        status="ACTIVE",
        starts_at=start_at,
        expires_at=expires_at,
    )

    db.session.add(row)

    # Flush obtains the database-generated ID without committing.
    db.session.flush()

    return row
