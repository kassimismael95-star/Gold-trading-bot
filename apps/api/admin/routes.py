
"""
Gold Scalper AI — administrator API.

All administrator operations require an authenticated admin account.

Execution workers are infrastructure records used to coordinate persistent
MT4/MT5 execution. The legacy Agent model is retained temporarily for
database compatibility.

Existing broker positions must remain managed during administrative actions.
"""

import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from functools import wraps

from flask import Blueprint, jsonify, request, current_app
from flask_jwt_extended import jwt_required

from ..extensions import db
from ..models import (
    User,
    TradingAccount,
    Agent,
    Entitlement,
    AuditLog,
    AccountTelemetry,
)
from ..security import current_user
from ..security.audit_service import record_audit
from ..licences.service import VIP_CODES
from ..licences.vip_service import assign_vip


bp = Blueprint("admin", __name__, url_prefix="/api/admin")


# =========================================================
# Authentication and shared helpers
# =========================================================

def admin_required(view):
    """Require an authenticated administrator."""

    @wraps(view)
    @jwt_required()
    def wrapped(*args, **kwargs):
        user = current_user()

        if user is None:
            return jsonify(error="authentication_required"), 401

        if str(user.role).lower() != "admin":
            return jsonify(error="administrator_access_required"), 403

        return view(*args, **kwargs)

    return wrapped


def utc_now():
    return datetime.now(timezone.utc)


def normalize_datetime(value):
    if value is None:
        return None

    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)

    return value.astimezone(timezone.utc)


def safe_json(value):
    return value if isinstance(value, dict) else {}


def audit(action, target_type=None, target_id=None, details=None):
    user = current_user()

    record_audit(
        action,
        user.id if user else None,
        target_type,
        target_id,
        details or {},
        request.remote_addr,
    )


def page_parameters():
    try:
        page = max(
            1,
            min(int(request.args.get("page", 1)), 100000),
        )

        per_page = max(
            1,
            min(int(request.args.get("per_page", 50)), 200),
        )

    except (TypeError, ValueError):
        page, per_page = 1, 50

    return page, per_page


def paginated(query):
    page, per_page = page_parameters()

    result = query.paginate(
        page=page,
        per_page=per_page,
        error_out=False,
    )

    return {
        "items": result.items,
        "page": result.page,
        "per_page": result.per_page,
        "total": result.total,
        "pages": result.pages,
    }


def serialize_user(user):
    return {
        "id": user.id,
        "email": user.email,
        "role": user.role,
        "email_verified": bool(user.email_verified),
        "created_at": (
            user.created_at.isoformat()
            if user.created_at else None
        ),
    }


def serialize_account(account):
    telemetry = db.session.get(
        AccountTelemetry,
        account.id,
    )

    return {
        "id": account.id,
        "owner_id": account.owner_id,
        "label": account.label,
        "broker": account.broker,
        "login": account.login,
        "server": account.server,
        "mode": account.mode,
        "symbol": account.symbol,
        "desired_state": account.desired_state,
        "actual_state": account.actual_state,
        "agent_id": account.agent_id,
        "is_deleted": bool(account.is_deleted),
        "risk_settings": safe_json(account.risk_settings),
        "last_seen": (
            account.last_seen.isoformat()
            if account.last_seen else None
        ),
        "telemetry": (
            {
                "balance": str(telemetry.balance),
                "equity": str(telemetry.equity),
                "floating_pnl": str(telemetry.floating_pnl),
                "open_positions_count": (
                    telemetry.open_positions_count
                ),
                "entries_enabled": telemetry.entries_enabled,
                "connected_to_broker": (
                    telemetry.connected_to_broker
                ),
                "updated_at": (
                    telemetry.updated_at.isoformat()
                    if telemetry.updated_at else None
                ),
            }
            if telemetry else None
        ),
    }


def serialize_worker(worker):
    """
    Serialize a persistent execution worker.

    The underlying Agent model is retained temporarily so this replacement
    does not require an unprepared database migration.
    """

    return {
        "id": worker.id,
        "worker_id": worker.agent_id,
        "agent_id": worker.agent_id,
        "hostname": worker.hostname,
        "status": worker.status,
        "capacity": worker.capacity,
        "last_seen": (
            worker.last_seen.isoformat()
            if worker.last_seen else None
        ),
        "metrics": safe_json(worker.metrics),
    }


def fresh_flat_telemetry(account_id):
    """
    Require recent broker confirmation that no positions remain open.

    Administrative reassignment must not interrupt management of
    existing broker positions.
    """

    telemetry = db.session.get(
        AccountTelemetry,
        account_id,
    )

    if telemetry is None or telemetry.updated_at is None:
        return False

    updated = normalize_datetime(telemetry.updated_at)
    age = utc_now() - updated

    return bool(
        timedelta(0) <= age <= timedelta(seconds=90)
        and telemetry.connected_to_broker
        and telemetry.open_positions_count == 0
        and not telemetry.entries_enabled
    )


def generate_ea_token(account):
    """Rotate an EA token only after the account is safely flat."""

    if (
        account.desired_state != "STOPPED"
        or not fresh_flat_telemetry(account.id)
    ):
        raise ValueError(
            "account_must_be_stopped_and_confirmed_flat"
        )

    from ..security.encryption import encrypt_secret

    token = secrets.token_urlsafe(32)

    account.ea_token_hash = hashlib.sha256(
        token.encode("utf-8")
    ).hexdigest()

    account.ea_token_ciphertext = encrypt_secret(
        token,
        f"ea-token:{account.id}",
    )

    account.ea_token_version = (
        account.ea_token_version or 0
    ) + 1

    account.desired_state = "STOPPED"

    return token


def get_worker_identifier(data):
    """Accept the new worker_id field and the legacy agent_id field."""

    return str(
        data.get("worker_id")
        or data.get("agent_id")
        or ""
    ).strip()


# =========================================================
# Administrator overview
# =========================================================

@bp.get("/overview")
@admin_required
def overview():
    total_workers = Agent.query.count()

    online_workers = Agent.query.filter_by(
        status="ONLINE"
    ).count()

    return jsonify(
        ok=True,
        overview={
            "customers": User.query.filter_by(
                role="customer"
            ).count(),

            "administrators": User.query.filter_by(
                role="admin"
            ).count(),

            "accounts": TradingAccount.query.filter_by(
                is_deleted=False
            ).count(),

            "running_accounts": TradingAccount.query.filter_by(
                desired_state="RUNNING",
                is_deleted=False,
            ).count(),

            "execution_workers": total_workers,
            "online_execution_workers": online_workers,

            # Temporary compatibility fields.
            "agents": total_workers,
            "online_agents": online_workers,
        },
    )


# =========================================================
# Customers
# =========================================================

@bp.get("/customers")
@admin_required
def customers():
    result = paginated(
        User.query.order_by(
            User.created_at.desc()
        )
    )

    return jsonify(
        items=[
            serialize_user(item)
            for item in result["items"]
        ],
        page=result["page"],
        per_page=result["per_page"],
        total=result["total"],
        pages=result["pages"],
    )


# =========================================================
# Trading accounts
# =========================================================

@bp.get("/accounts")
@admin_required
def accounts():
    result = paginated(
        TradingAccount.query.order_by(
            TradingAccount.created_at.desc()
        )
    )

    return jsonify(
        items=[
            serialize_account(item)
            for item in result["items"]
        ],
        page=result["page"],
        per_page=result["per_page"],
        total=result["total"],
        pages=result["pages"],
    )


@bp.post("/accounts/<int:account_id>/reassign")
@admin_required
def reassign_account(account_id):
    data = request.get_json(silent=True) or {}

    new_worker_id = get_worker_identifier(data)

    if not new_worker_id:
        return jsonify(
            error="worker_id_required"
        ), 400

    try:
        account = (
            TradingAccount.query
            .filter_by(
                id=account_id,
                is_deleted=False,
            )
            .with_for_update()
            .first()
        )

        if account is None:
            return jsonify(
                error="account_not_found"
            ), 404

        if account.agent_id == new_worker_id:
            return jsonify(
                error="account_already_assigned_to_worker"
            ), 409

        if account.agent_id and not fresh_flat_telemetry(account.id):
            return jsonify(
                error=(
                    "account_must_be_stopped_and_confirmed_flat"
                    "_before_reassignment"
                ),
                existing_positions_remain_managed=True,
            ), 409

        if account.desired_state != "STOPPED":
            return jsonify(
                error="stop_account_before_reassignment",
                existing_positions_remain_managed=True,
            ), 409

        worker = (
            Agent.query
            .filter_by(agent_id=new_worker_id)
            .with_for_update()
            .first()
        )

        if worker is None:
            return jsonify(
                error="execution_worker_not_found"
            ), 404

        if str(worker.status).upper() != "ONLINE":
            return jsonify(
                error="target_execution_worker_not_online"
            ), 409

        last_seen = normalize_datetime(worker.last_seen)

        if (
            last_seen is None
            or utc_now() - last_seen > timedelta(seconds=120)
        ):
            return jsonify(
                error="target_worker_heartbeat_is_stale"
            ), 409

        token = generate_ea_token(account)
        old_worker_id = account.agent_id

        account.agent_id = new_worker_id

        audit(
            "admin.account.reassigned",
            "account",
            account.id,
            {
                "previous_worker_id": old_worker_id,
                "new_worker_id": new_worker_id,
            },
        )

        db.session.commit()

        return jsonify(
            ok=True,
            account_id=account.id,
            worker_id=new_worker_id,
            agent_id=new_worker_id,
            ea_token=token,
            notice=(
                "A new EA token was generated. "
                "Configure it securely on the target worker."
            ),
        ), 200

    except ValueError as exc:
        db.session.rollback()

        return jsonify(
            error=str(exc)
        ), 409

    except Exception:
        db.session.rollback()

        current_app.logger.exception(
            "Execution worker reassignment failed"
        )

        return jsonify(
            error="account_reassignment_failed"
        ), 500


@bp.post("/accounts/<int:account_id>/risk-unlock")
@admin_required
def risk_unlock(account_id):
    account = (
        TradingAccount.query
        .filter_by(
            id=account_id,
            is_deleted=False,
        )
        .with_for_update()
        .first()
    )

    if account is None:
        return jsonify(
            error="account_not_found"
        ), 404

    settings = safe_json(account.risk_settings)

    known_flags = (
        "risk_locked",
        "manual_lock",
        "admin_lock",
    )

    found = [
        key
        for key in known_flags
        if settings.get(key) is True
    ]

    if not found:
        return jsonify(
            error="no_supported_risk_lock_found",
            notice=(
                "No explicit administrative risk lock "
                "exists on this account."
            ),
        ), 409

    for key in found:
        settings[key] = False

    account.risk_settings = settings

    audit(
        "admin.account.risk_unlocked",
        "account",
        account.id,
        {"cleared_flags": found},
    )

    db.session.commit()

    return jsonify(
        ok=True,
        notice=(
            "Administrative risk lock cleared. "
            "The account remains stopped until the customer starts it."
        ),
    )


# =========================================================
# Persistent execution workers
# =========================================================

@bp.get("/workers")
@bp.get("/agents")
@admin_required
def workers():
    result = paginated(
        Agent.query.order_by(
            Agent.agent_id.asc()
        )
    )

    items = [
        serialize_worker(item)
        for item in result["items"]
    ]

    return jsonify(
        items=items,
        page=result["page"],
        per_page=result["per_page"],
        total=result["total"],
        pages=result["pages"],
    )


@bp.post("/workers/rotate-secret")
@bp.post("/agents/rotate-secret")
@admin_required
def rotate_worker_secret():
    data = request.get_json(silent=True) or {}

    worker_id = get_worker_identifier(data)

    if not worker_id:
        return jsonify(
            error="worker_id_required"
        ), 400

    worker = (
        Agent.query
        .filter_by(agent_id=worker_id)
        .with_for_update()
        .first()
    )

    if worker is None:
        return jsonify(
            error="execution_worker_not_found"
        ), 404

    secret = secrets.token_urlsafe(48)

    worker.secret_hash = hashlib.sha256(
        secret.encode("utf-8")
    ).hexdigest()

    audit(
        "admin.execution_worker.secret_rotated",
        "execution_worker",
        worker.agent_id,
        {},
    )

    db.session.commit()

    return jsonify(
        ok=True,
        worker_id=worker.agent_id,
        agent_id=worker.agent_id,
        worker_secret=secret,
        agent_secret=secret,
        notice=(
            "This secret is shown only once. "
            "Store it securely in the worker's environment."
        ),
    )


@bp.put("/workers/<string:worker_id>/capacity")
@bp.put("/agents/<string:worker_id>/capacity")
@admin_required
def set_worker_capacity(worker_id):
    data = request.get_json(silent=True) or {}
    value = data.get("capacity")

    if isinstance(value, bool):
        return jsonify(
            error="valid_capacity_required"
        ), 400

    try:
        capacity = int(value)
    except (TypeError, ValueError):
        return jsonify(
            error="valid_capacity_required"
        ), 400

    if capacity < 1 or capacity > 1000:
        return jsonify(
            error="capacity_must_be_between_1_and_1000"
        ), 400

    worker = (
        Agent.query
        .filter_by(agent_id=worker_id)
        .with_for_update()
        .first()
    )

    if worker is None:
        return jsonify(
            error="execution_worker_not_found"
        ), 404

    worker.capacity = capacity

    audit(
        "admin.execution_worker.capacity_changed",
        "execution_worker",
        worker.agent_id,
        {"capacity": capacity},
    )

    db.session.commit()

    return jsonify(
        ok=True,
        worker_id=worker.agent_id,
        capacity=worker.capacity,
    )


# =========================================================
# VIP licences
# =========================================================

@bp.post("/vip/assign")
@admin_required
def assign_vip_to_customer():
    data = request.get_json(silent=True) or {}

    email = str(
        data.get("email", "")
    ).strip().lower()

    code = str(
        data.get("code", "")
    ).strip().upper()

    if not email or code not in VIP_CODES:
        return jsonify(
            error="valid_customer_email_and_vip_code_required"
        ), 400

    user = (
        User.query
        .filter_by(email=email)
        .with_for_update()
        .first()
    )

    if user is None:
        return jsonify(
            error="customer_not_found"
        ), 404

    try:
        entitlement = assign_vip(
            user.id,
            code,
            commit=False,
        )

        audit(
            "admin.vip.assigned",
            "user",
            user.id,
            {"code": code},
        )

        db.session.commit()

        return jsonify(
            ok=True,
            user_id=user.id,
            email=user.email,
            code=entitlement.code,
            status=entitlement.status,
        ), 201

    except ValueError as exc:
        db.session.rollback()

        return jsonify(
            error=str(exc)
        ), 409

    except Exception:
        db.session.rollback()

        current_app.logger.exception(
            "VIP assignment failed"
        )

        return jsonify(
            error="vip_assignment_failed"
        ), 500


@bp.post("/vip/revoke")
@admin_required
def revoke_vip():
    data = request.get_json(silent=True) or {}

    try:
        user_id = int(data.get("user_id"))
    except (TypeError, ValueError):
        return jsonify(
            error="valid_user_id_required"
        ), 400

    code = str(
        data.get("code", "")
    ).strip().upper()

    if code not in VIP_CODES:
        return jsonify(
            error="invalid_vip_code"
        ), 400

    entitlement = (
        Entitlement.query
        .filter_by(
            user_id=user_id,
            code=code,
            status="ACTIVE",
        )
        .with_for_update()
        .order_by(Entitlement.id.desc())
        .first()
    )

    if entitlement is None:
        return jsonify(
            error="active_vip_entitlement_not_found"
        ), 404

    entitlement.status = "REVOKED"

    audit(
        "admin.vip.revoked",
        "user",
        user_id,
        {
            "code": code,
            "existing_positions_remain_managed": True,
        },
    )

    db.session.commit()

    return jsonify(
        ok=True,
        revoked=True,
        existing_positions_remain_managed=True,
    )


# =========================================================
# Audit records
# =========================================================

@bp.get("/audit")
@admin_required
def audit_logs():
    result = paginated(
        AuditLog.query.order_by(
            AuditLog.created_at.desc()
        )
    )

    return jsonify(
        items=[
            {
                "id": item.id,
                "actor_user_id": item.actor_user_id,
                "action": item.action,
                "target_type": item.target_type,
                "target_id": item.target_id,
                "details": safe_json(item.details),
                "remote_addr": item.remote_addr,
                "created_at": (
                    item.created_at.isoformat()
                    if item.created_at else None
                ),
            }
            for item in result["items"]
        ],
        page=result["page"],
        per_page=result["per_page"],
        total=result["total"],
        pages=result["pages"],
    )
