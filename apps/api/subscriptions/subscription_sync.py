
"""Synchronize verified paid subscriptions with licence entitlements."""

from datetime import datetime, timezone

from ..extensions import db
from ..models import Entitlement
from .service import PAID_CODE


def sync_paid_entitlement(user_id, expires_at):
    """Create or update the paid entitlement after verified payment.

    The caller controls the database transaction and commits it
    together with the payment and subscription records.
    """

    if not user_id:
        raise ValueError("user_id_required")

    if not isinstance(expires_at, datetime):
        raise ValueError("valid_subscription_expiry_required")

    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    else:
        expires_at = expires_at.astimezone(timezone.utc)

    if expires_at <= datetime.now(timezone.utc):
        raise ValueError("subscription_expiry_must_be_future")

    if not PAID_CODE:
        raise RuntimeError("paid_entitlement_code_not_configured")

    # Lock all matching paid entitlements for this customer.
    entitlements = (
        Entitlement.query
        .filter_by(
            user_id=user_id,
            code=PAID_CODE,
        )
        .order_by(Entitlement.id.desc())
        .with_for_update()
        .all()
    )

    if entitlements:
        # Reuse the newest record rather than creating duplicates.
        entitlement = entitlements[0]

        entitlement.status = "ACTIVE"
        entitlement.expires_at = expires_at

        # Preserve older records as history, but do not leave
        # duplicate active paid entitlements.
        for older in entitlements[1:]:
            if older.status == "ACTIVE":
                older.status = "EXPIRED"

    else:
        entitlement = Entitlement(
            user_id=user_id,
            code=PAID_CODE,
            status="ACTIVE",
            expires_at=expires_at,
        )

        db.session.add(entitlement)

    return entitlement
