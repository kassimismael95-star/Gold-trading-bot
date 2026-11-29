
"""Server-side entitlement grant and expiry operations."""

from datetime import datetime, timezone

from ..extensions import db
from ..models import Entitlement
from .service import PAID_CODE


def _normalize_datetime(value, field_name):
    if not isinstance(value, datetime):
        raise ValueError(f"invalid_{field_name}")

    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)

    return value.astimezone(timezone.utc)


def grant_paid_entitlement(user_id, expires_at):
    """Create or renew one active paid entitlement.

    The caller controls the transaction and must commit.
    """

    if not user_id:
        raise ValueError("user_id_required")

    expires_at = _normalize_datetime(
        expires_at,
        "entitlement_expiry",
    )

    if expires_at <= datetime.now(timezone.utc):
        raise ValueError("entitlement_expiry_must_be_future")

    if not PAID_CODE:
        raise RuntimeError("paid_entitlement_code_not_configured")

    rows = (
        Entitlement.query
        .filter_by(
            user_id=user_id,
            code=PAID_CODE,
        )
        .order_by(Entitlement.id.desc())
        .with_for_update()
        .all()
    )

    if rows:
        entitlement = rows[0]
        entitlement.status = "ACTIVE"
        entitlement.expires_at = expires_at

        # Retain older records as history without leaving
        # duplicate active paid entitlements.
        for older in rows[1:]:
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


def expire_due_entitlements(now=None):
    """Expire all active entitlements whose expiry has passed."""

    now = _normalize_datetime(
        now or datetime.now(timezone.utc),
        "current_time",
    )

    try:
        rows = (
            Entitlement.query
            .filter(
                Entitlement.status == "ACTIVE",
                Entitlement.expires_at.isnot(None),
                Entitlement.expires_at <= now,
            )
            .with_for_update()
            .all()
        )

        for row in rows:
            row.status = "EXPIRED"

        if rows:
            db.session.commit()

        return len(rows)

    except Exception:
        db.session.rollback()
        raise


def revoke_user_entitlements(user_id, code=None):
    """Revoke active entitlements for one user."""

    if not user_id:
        raise ValueError("user_id_required")

    query = Entitlement.query.filter_by(
        user_id=user_id,
        status="ACTIVE",
    )

    if code is not None:
        code = str(code).strip()

        if not code:
            raise ValueError("invalid_entitlement_code")

        query = query.filter_by(code=code)

    try:
        rows = query.with_for_update().all()

        for row in rows:
            row.status = "REVOKED"

        if rows:
            db.session.commit()

        return len(rows)

    except Exception:
        db.session.rollback()
        raise
