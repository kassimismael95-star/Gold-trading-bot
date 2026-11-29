
"""VIP entitlement assignment and customer activation."""

from sqlalchemy import text

from ..extensions import db
from ..models import Entitlement
from .service import VIP_CODES


VIP_LOCK_NAMESPACE = 731943


def _validate_user(user_id):
    if isinstance(user_id, bool) or not user_id:
        raise ValueError("user_id_required")

    try:
        user_id = int(user_id)
    except (TypeError, ValueError):
        raise ValueError("invalid_user_id")

    if user_id <= 0 or user_id > 2147483647:
        raise ValueError("invalid_user_id")

    return user_id


def _validate_code(code):
    code = str(code or "").strip().upper()

    if code not in VIP_CODES:
        raise ValueError("invalid_vip_code")

    return code


def _lock_user_vip(user_id):
    """Lock VIP operations for one customer in PostgreSQL."""

    db.session.execute(
        text("""
            SELECT pg_advisory_xact_lock(
                CAST(:namespace AS INTEGER),
                CAST(:user_id AS INTEGER)
            )
        """),
        {
            "namespace": VIP_LOCK_NAMESPACE,
            "user_id": user_id,
        },
    )


def assign_vip(user_id, code):
    """Assign a VIP code to a customer by an authorized administrator."""

    user_id = _validate_user(user_id)
    code = _validate_code(code)

    try:
        _lock_user_vip(user_id)

        existing = (
            Entitlement.query
            .filter(
                Entitlement.user_id == user_id,
                Entitlement.code == code,
                Entitlement.status.in_(["ACTIVE", "ASSIGNED"]),
            )
            .first()
        )

        if existing:
            raise ValueError(
                "vip_already_active_or_assigned_for_user"
            )

        row = Entitlement(
            user_id=user_id,
            code=code,
            status="ASSIGNED",
            expires_at=None,
        )

        db.session.add(row)
        db.session.commit()

        return row

    except Exception:
        db.session.rollback()
        raise


def activate_assigned_vip(user_id, code):
    """Activate a VIP licence previously assigned to this customer."""

    user_id = _validate_user(user_id)
    code = _validate_code(code)

    try:
        _lock_user_vip(user_id)

        row = (
            Entitlement.query
            .filter_by(
                user_id=user_id,
                code=code,
                status="ASSIGNED",
            )
            .order_by(Entitlement.id.desc())
            .first()
        )

        if row:
            row.status = "ACTIVE"
            row.expires_at = None

            db.session.commit()

            # Transient flag used by the activation route.
            row._just_activated = True

            return row

        existing = (
            Entitlement.query
            .filter_by(
                user_id=user_id,
                code=code,
                status="ACTIVE",
            )
            .order_by(Entitlement.id.desc())
            .first()
        )

        if existing:
            db.session.commit()
            existing._just_activated = False
            return existing

        raise ValueError("vip_code_not_assigned_to_user")

    except Exception:
        db.session.rollback()
        raise
