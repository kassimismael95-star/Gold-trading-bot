"""Create payment-linked subscription history idempotently."""

from ..extensions import db
from ..models import Subscription
from ..licences.service import lock_user_entitlements


def create_for_payment(payment, start_at, expires_at):
    if payment is None or not getattr(payment, "id", None):
        raise ValueError("verified_payment_required")

    lock_user_entitlements(payment.user_id)
    existing = (
        Subscription.query
        .filter_by(payment_id=payment.id)
        .with_for_update()
        .first()
    )
    if existing:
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
    return row
