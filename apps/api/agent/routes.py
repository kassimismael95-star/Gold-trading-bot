
"""Authenticated MT5 execution-worker registration and coordination.

This module is the control-plane API for the self-hosted MT5 gateway.

Architecture:
- Each Windows computer registers as an independent worker.
- Each worker authenticates using its own secret.
- MT5 accounts are assigned to one worker at a time.
- Workers receive account metadata separately from credentials.
- Broker passwords are decrypted only for the authenticated,
  assigned worker.
- No EA token is required by the Python MT5 gateway.

Important:
The Windows worker must use the matching API contract before this
replacement is deployed to production.
"""

import hashlib
import hmac
import math
import re
import secrets

from datetime import datetime, timezone

from flask import Blueprint, request, jsonify, current_app

from ..extensions import db
from ..models import (
    Agent,
    TradingAccount,
    AccountCredential,
    AccountTelemetry,
)

bp = Blueprint("agent_control", __name__, url_prefix="/api/agent")

MAX_WORKER_ID_LENGTH = 80
MAX_WORKER_CAPACITY = 1000
MAX_ASSIGNMENT_BATCH = 10
TELEMETRY_MAX_AGE_SECONDS = 90

ALLOWED_WORKER_STATUSES = {"ONLINE", "OFFLINE"}
ALLOWED_ACCOUNT_PLATFORM = "MT5"


# ============================================================
# TIME AND INPUT HELPERS
# ============================================================

def utcnow():
    return datetime.now(timezone.utc)


def _normalize_worker_id(value):
    if not isinstance(value, str):
        return ""

    value = value.strip()

    if not re.fullmatch(
        rf"[A-Za-z0-9._-]{{1,{MAX_WORKER_ID_LENGTH}}}",
        value,
    ):
        return ""

    return value


def _safe_text(value, max_length):
    if not isinstance(value, str):
        return ""

    return value.strip()[:max_length]


def _json_object():
    data = request.get_json(silent=True)

    if not isinstance(data, dict):
        return None

    return data


def _request_worker_id():
    return _normalize_worker_id(
        request.headers.get(
            "X-Worker-ID",
            request.headers.get("X-Agent-ID", ""),
        )
    )


def _request_worker_secret():
    return request.headers.get(
        "X-Worker-Secret",
        request.headers.get("X-Agent-Secret", ""),
    )


def _requested_worker_id():
    value = request.args.get(
        "worker_id",
        request.args.get("agent_id"),
    )

    if value is None:
        return None

    return _normalize_worker_id(value)


# ============================================================
# WORKER AUTHENTICATION
# ============================================================

def _bootstrap_authorized():
    supplied = request.headers.get(
        "X-Worker-Enrollment-Secret",
        request.headers.get("X-Agent-Secret", ""),
    )

    expected = str(
        current_app.config.get("AGENT_SHARED_SECRET", "")
    )

    return bool(
        expected
        and supplied
        and hmac.compare_digest(supplied, expected)
    )


def _get_authenticated_worker():
    worker_id = _request_worker_id()
    supplied = _request_worker_secret()

    if not worker_id or not supplied:
        return None

    worker = Agent.query.filter_by(
        agent_id=worker_id
    ).first()

    if worker is None or not worker.secret_hash:
        return None

    candidate = hashlib.sha256(
        supplied.encode("utf-8")
    ).hexdigest()

    if not hmac.compare_digest(
        candidate,
        worker.secret_hash,
    ):
        return None

    return worker


@bp.before_request
def require_worker_authentication():
    endpoint = request.endpoint or ""

    # Enrollment is authenticated using the server-side
    # enrollment secret rather than an existing worker secret.
    if endpoint.endswith(".register_agent"):
        if not _bootstrap_authorized():
            return jsonify(
                error="worker_bootstrap_unauthorized"
            ), 401

        return None

    worker = _get_authenticated_worker()

    if worker is None:
        return jsonify(
            error="worker_unauthorized"
        ), 401

    request.execution_worker = worker


# ============================================================
# METRIC VALIDATION
# ============================================================

def _metric_number(value, integer=False):
    if isinstance(value, bool):
        raise ValueError("invalid_worker_metric")

    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("invalid_worker_metric") from exc

    if not math.isfinite(number) or number < 0:
        raise ValueError("invalid_worker_metric")

    if integer and number != int(number):
        raise ValueError("invalid_worker_metric")

    return int(number) if integer else number


def _validate_worker_metrics(metrics):
    if not isinstance(metrics, dict):
        raise ValueError("metrics_must_be_object")

    allowed_metrics = {
        "cpu_count",
        "cpu_percent",
        "memory_total_bytes",
        "memory_available_bytes",
        "memory_percent",
        "process_count",
        "disk_free_bytes",
        "recommended_capacity",
        "mt5_terminal_processes",
        "active_account_count",
        "connected_account_count",
    }

    integer_metrics = {
        "cpu_count",
        "memory_total_bytes",
        "memory_available_bytes",
        "process_count",
        "disk_free_bytes",
        "recommended_capacity",
        "mt5_terminal_processes",
        "active_account_count",
        "connected_account_count",
    }

    safe_metrics = {}

    for key, value in metrics.items():
        if key not in allowed_metrics:
            continue

        number = _metric_number(
            value,
            integer=(key in integer_metrics),
        )

        if key in {"cpu_percent", "memory_percent"}:
            if number > 100:
                raise ValueError("invalid_worker_metric")

        if key == "recommended_capacity":
            if number > MAX_WORKER_CAPACITY:
                raise ValueError("invalid_worker_metric")

        safe_metrics[key] = number

    return safe_metrics


def _get_worker_capacity(worker):
    try:
        configured = int(worker.capacity or 20)
    except (TypeError, ValueError, OverflowError):
        configured = 20

    configured = max(
        1,
        min(MAX_WORKER_CAPACITY, configured),
    )

    metrics = worker.metrics or {}

    if not isinstance(metrics, dict):
        return configured

    if "recommended_capacity" not in metrics:
        return configured

    try:
        recommended = _metric_number(
            metrics["recommended_capacity"],
            integer=True,
        )
    except ValueError:
        return 0

    recommended = min(
        MAX_WORKER_CAPACITY,
        recommended,
    )

    return min(configured, recommended)


# ============================================================
# ACCOUNT HELPERS
# ============================================================

def _is_supported_mt5_account(account):
    platform = str(
        getattr(account, "platform", "") or ""
    ).strip().upper()

    return platform == ALLOWED_ACCOUNT_PLATFORM


def _get_account_credential(account_id):
    return AccountCredential.query.filter_by(
        account_id=account_id,
        revoked=False,
    ).first()


def _credential_status(account):
    credential = _get_account_credential(account.id)

    if credential is None:
        return {
            "credential_ready": False,
            "credential_version": 0,
        }

    credential_type = str(
        getattr(
            credential,
            "credential_type",
            "PASSWORD",
        ) or "PASSWORD"
    ).upper()

    ready = (
        credential_type == "PASSWORD"
        and bool(credential.password_ciphertext)
    )

    return {
        "credential_ready": ready,
        "credential_version": int(
            credential.version or 0
        ),
    }


def _telemetry_is_recent(telemetry, now=None):
    if telemetry is None:
        return False

    if telemetry.updated_at is None:
        return False

    now = now or utcnow()
    updated = telemetry.updated_at

    if updated.tzinfo is None:
        updated = updated.replace(
            tzinfo=timezone.utc
        )
    else:
        updated = updated.astimezone(
            timezone.utc
        )

    age = (now - updated).total_seconds()

    return 0 <= age <= TELEMETRY_MAX_AGE_SECONDS


def _account_public_data(
    account,
    worker_capacity,
    worker_assigned_count,
    now,
):
    credential_info = _credential_status(account)

    telemetry = AccountTelemetry.query.filter_by(
        account_id=account.id
    ).first()

    telemetry_recent = _telemetry_is_recent(
        telemetry,
        now,
    )

    broker_connected = bool(
        telemetry
        and telemetry_recent
        and telemetry.connected_to_broker
    )

    return {
        "id": account.id,
        "platform": "MT5",
        "login": account.login,
        "server": account.server,
        "broker": account.broker,
        "mode": account.mode,
        "symbol": account.symbol,
        "desired_state": account.desired_state,
        "risk_settings": account.risk_settings or {},
        "credential_ready": credential_info[
            "credential_ready"
        ],
        "credential_version": credential_info[
            "credential_version"
        ],
        "live_trading_allowed": bool(
            account.mode == "live"
            and current_app.config.get(
                "ALLOW_LIVE_TRADING",
                False,
            )
        ),
        "open_positions_count": (
            telemetry.open_positions_count
            if broker_connected
            else None
        ),
        "telemetry_recent": telemetry_recent,
        "broker_connected": broker_connected,
        "entries_enabled": (
            bool(telemetry.entries_enabled)
            if broker_connected
            else None
        ),
        "worker_capacity": worker_capacity,
        "worker_assigned_count": worker_assigned_count,
    }


# ============================================================
# WORKER REGISTRATION
# ============================================================

@bp.post("/register")
def register_agent():
    data = _json_object()

    if data is None:
        return jsonify(
            error="invalid_json_object"
        ), 400

    worker_id = _normalize_worker_id(
        data.get(
            "worker_id",
            data.get("agent_id", ""),
        )
    )

    if not worker_id:
        return jsonify(
            error="valid_worker_id_required"
        ), 400

    worker = Agent.query.filter_by(
        agent_id=worker_id
    ).first()

    # An already-enrolled worker cannot replace its own
    # authentication secret through public enrollment.
    if worker and worker.secret_hash:
        return jsonify(
            error=(
                "worker_already_enrolled_"
                "contact_admin_for_rotation"
            )
        ), 409

    if worker is None:
        worker = Agent(agent_id=worker_id)

    generated_secret = secrets.token_urlsafe(48)

    worker.secret_hash = hashlib.sha256(
        generated_secret.encode("utf-8")
    ).hexdigest()

    worker.hostname = _safe_text(
        data.get("hostname", ""),
        120,
    )

    worker.status = "ONLINE"
    worker.last_seen = utcnow()

    db.session.add(worker)

    try:
        db.session.commit()

    except Exception:
        db.session.rollback()

        current_app.logger.exception(
            "Execution-worker enrollment failed"
        )

        return jsonify(
            error="worker_registration_failed"
        ), 500

    response = jsonify(
        worker_id=worker_id,
        agent_id=worker_id,
        worker_secret=generated_secret,
        notice=(
            "Store this secret securely. "
            "It is displayed only once."
        ),
    )

    response.headers["Cache-Control"] = "no-store"

    return response, 201


# ============================================================
# WORKER HEARTBEAT
# ============================================================

@bp.post("/heartbeat")
def heartbeat():
    data = _json_object()

    if data is None:
        return jsonify(
            error="invalid_json_object"
        ), 400

    worker = request.execution_worker

    supplied_id = _normalize_worker_id(
        data.get(
            "worker_id",
            data.get("agent_id", ""),
        )
    )

    if not supplied_id:
        return jsonify(
            error="worker_id_required"
        ), 400

    if supplied_id != worker.agent_id:
        return jsonify(
            error="worker_identity_mismatch"
        ), 403

    metrics = data.get("metrics", {})

    if metrics is None:
        metrics = {}

    try:
        safe_metrics = _validate_worker_metrics(
            metrics
        )

    except ValueError as exc:
        return jsonify(
            error=str(exc)
        ), 400

    worker.hostname = _safe_text(
        data.get("hostname", worker.hostname or ""),
        120,
    )

    worker.metrics = safe_metrics
    worker.status = "ONLINE"
    worker.last_seen = utcnow()

    db.session.add(worker)

    try:
        db.session.commit()

    except Exception:
        db.session.rollback()

        current_app.logger.exception(
            "Worker heartbeat persistence failed"
        )

        return jsonify(
            error="heartbeat_failed"
        ), 500

    return jsonify(
        ok=True,
        worker_id=worker.agent_id,
        status="ONLINE",
        server_time=utcnow().isoformat(),
        capacity=_get_worker_capacity(worker),
    ), 200


# ============================================================
# ACCOUNT ASSIGNMENT
# ============================================================

@bp.get("/accounts")
def assigned_accounts():
    worker = request.execution_worker
    worker_id = worker.agent_id

    requested_id = _requested_worker_id()

    if requested_id is not None:
        if requested_id != worker_id:
            return jsonify(
                error="worker_identity_mismatch"
            ), 403

    worker = Agent.query.filter_by(
        agent_id=worker_id,
        status="ONLINE",
    ).first()

    if worker is None:
        return jsonify(
            error="worker_not_registered"
        ), 409

    now = utcnow()

    # Existing assignments remain assigned to their worker.
    assigned_rows = (
        TradingAccount.query
        .filter_by(
            agent_id=worker_id,
            is_deleted=False,
        )
        .order_by(TradingAccount.id)
        .all()
    )

    active_rows = [
        account
        for account in assigned_rows
        if _is_supported_mt5_account(account)
    ]

    capacity = _get_worker_capacity(worker)

    available = max(
        0,
        capacity - len(active_rows),
    )

    pending_accounts = []

    # Assignment is performed in a database transaction.
    # Rows locked by another worker request are skipped.
    if available > 0:
        candidates = (
            TradingAccount.query
            .filter(
                TradingAccount.agent_id.is_(None),
                TradingAccount.is_deleted.is_(False),
                TradingAccount.platform == "MT5",
            )
            .order_by(TradingAccount.id)
            .with_for_update(skip_locked=True)
            .limit(
                min(
                    MAX_ASSIGNMENT_BATCH,
                    available,
                )
            )
            .all()
        )

        # Do not allocate accounts without usable credentials.
        # Do not allocate unsupported credential types.
        for account in candidates:
            if not _is_supported_mt5_account(account):
                continue

            credential_info = _credential_status(account)

            if not credential_info["credential_ready"]:
                continue

            account.agent_id = worker_id
            pending_accounts.append(account)

        if pending_accounts:
            db.session.flush()

    try:
        db.session.commit()

    except Exception:
        db.session.rollback()

        current_app.logger.exception(
            "Worker account assignment failed"
        )

        return jsonify(
            error="account_assignment_failed"
        ), 500

    active_rows.extend(pending_accounts)

    assigned_count = len(active_rows)

    response_accounts = [
        _account_public_data(
            account,
            capacity,
            assigned_count,
            now,
        )
        for account in active_rows
    ]

    return jsonify(
        worker_id=worker_id,
        accounts=response_accounts,
        capacity=capacity,
        assigned_count=assigned_count,
        available_capacity=max(
            0,
            capacity - assigned_count,
        ),
    ), 200


# ============================================================
# ACCOUNT CREDENTIAL DELIVERY
# ============================================================

@bp.get("/accounts/<int:account_id>/credentials")
def account_credentials(account_id):
    worker = request.execution_worker
    worker_id = worker.agent_id

    requested_id = _requested_worker_id()

    if requested_id is not None:
        if requested_id != worker_id:
            return jsonify(
                error="worker_identity_mismatch"
            ), 403

    # A worker can retrieve credentials only for an account
    # explicitly assigned to that worker.
    account = TradingAccount.query.filter_by(
        id=account_id,
        agent_id=worker_id,
        is_deleted=False,
    ).first()

    if account is None:
        return jsonify(
            error="account_not_assigned_to_worker"
        ), 403

    if not _is_supported_mt5_account(account):
        return jsonify(
            error="unsupported_account_platform"
        ), 409

    credential = _get_account_credential(
        account_id
    )

    if credential is None:
        return jsonify(
            error="credential_missing_or_revoked"
        ), 404

    credential_type = str(
        getattr(
            credential,
            "credential_type",
            "PASSWORD",
        ) or "PASSWORD"
    ).upper()

    if credential_type != "PASSWORD":
        return jsonify(
            error="invalid_mt5_credential_type"
        ), 409

    if not credential.password_ciphertext:
        return jsonify(
            error="credential_ciphertext_missing"
        ), 404

    # Decrypt only after authenticating the worker and
    # confirming the account assignment.
    from ..security.credential_vault import (
        open_credential,
        seal_credential,
    )

    try:
        try:
            password = open_credential(
                credential.password_ciphertext,
                "MT5",
                account.id,
            )

        except Exception as primary_error:
            # Support migration of older encrypted credentials.
            from cryptography.exceptions import InvalidTag

            if not isinstance(
                primary_error,
                InvalidTag,
            ):
                raise

            password = open_credential(
                credential.password_ciphertext,
                "MT5",
                None,
            )

            credential.password_ciphertext = seal_credential(
                password,
                "MT5",
                account.id,
            )

        response_data = {
            "account_id": account.id,
            "platform": "MT5",
            "broker": account.broker,
            "mode": account.mode,
            "symbol": account.symbol,
            "login": account.login,
            "server": account.server,
            "password": password,
            "credential_version": int(
                credential.version or 0
            ),
            "desired_state": account.desired_state,
            "risk_settings": account.risk_settings or {},
            "live_trading_allowed": bool(
                account.mode == "live"
                and current_app.config.get(
                    "ALLOW_LIVE_TRADING",
                    False,
                )
            ),
        }

        db.session.commit()

    except Exception:
        db.session.rollback()

        current_app.logger.exception(
            "MT5 credential retrieval failed "
            "for account_id=%s",
            account_id,
        )

        return jsonify(
            error="credential_unavailable"
        ), 503

    response = jsonify(response_data)

    response.headers["Cache-Control"] = (
        "no-store, no-cache, must-revalidate, private"
    )
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"

    return response, 200
