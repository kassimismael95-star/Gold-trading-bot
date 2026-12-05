
"""
Gold Scalper AI — Authenticated MT5 Execution Worker API

Render:
- Authenticates Windows workers.
- Assigns MT5 accounts to individual workers.
- Delivers encrypted-at-rest broker credentials to the assigned worker.
- Reports worker and account status.

Windows worker:
- Runs isolated MT5 terminal sessions.
- Handles broker connections and execution.
- Runs the trading strategy and position management.

This API does not execute trades or implement the original MQL5 strategy.

Security:
- Individual worker secrets are stored as SHA-256 hashes.
- Broker passwords remain encrypted in the database.
- Credentials are delivered only to the assigned worker.
- Credential responses use no-store headers.
- Licence failures disable new entries, not position management.
"""

import hashlib
import hmac
import math
import re
import secrets

from datetime import datetime, timezone

from flask import (
    Blueprint,
    current_app,
    jsonify,
    request,
)

from sqlalchemy.exc import SQLAlchemyError

from ..extensions import db
from ..models import (
    Agent,
    TradingAccount,
    AccountCredential,
    AccountTelemetry,
)


bp = Blueprint(
    "agent_control",
    __name__,
    url_prefix="/api/agent",
)


MAX_WORKER_ID_LENGTH = 80
MAX_WORKER_CAPACITY = 1000
MAX_ASSIGNMENT_BATCH = 10

WORKER_HEARTBEAT_TIMEOUT_SECONDS = 90
TELEMETRY_MAX_AGE_SECONDS = 90

SUPPORTED_PLATFORM = "MT5"
SUPPORTED_MODES = {"demo", "live"}


ALLOWED_METRICS = {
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

INTEGER_METRICS = {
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


# ============================================================
# TIME AND INPUT HELPERS
# ============================================================

def utcnow():
    return datetime.now(timezone.utc)


def _normalize_datetime(value):
    if value is None:
        return None

    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)

    return value.astimezone(timezone.utc)


def _is_recent(timestamp, timeout_seconds):
    timestamp = _normalize_datetime(timestamp)

    if timestamp is None:
        return False

    age = (utcnow() - timestamp).total_seconds()

    return 0 <= age <= timeout_seconds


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

    return data if isinstance(data, dict) else None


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
    """
    Return:
      None  -> no worker ID was supplied
      ""    -> an invalid worker ID was supplied
      str   -> a valid worker ID was supplied
    """

    value = request.args.get(
        "worker_id",
        request.args.get("agent_id"),
    )

    if value is None:
        return None

    return _normalize_worker_id(value)


def _no_store(response):
    response.headers["Cache-Control"] = (
        "no-store, no-cache, must-revalidate, private"
    )
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"

    return response


def _database_error_response(error_code):
    db.session.rollback()

    current_app.logger.exception(
        "Worker API database operation failed"
    )

    return jsonify(error=error_code), 500


# ============================================================
# WORKER AUTHENTICATION
# ============================================================

def _bootstrap_authorized():
    supplied = request.headers.get(
        "X-Worker-Enrollment-Secret",
        "",
    )

    expected = str(
        current_app.config.get(
            "AGENT_SHARED_SECRET",
            "",
        )
    )

    return bool(
        expected
        and supplied
        and hmac.compare_digest(
            supplied,
            expected,
        )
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


def _worker_is_online(worker):
    return bool(
        worker
        and str(worker.status or "").upper() == "ONLINE"
        and _is_recent(
            worker.last_seen,
            WORKER_HEARTBEAT_TIMEOUT_SECONDS,
        )
    )


def _require_online_worker(worker):
    if not _worker_is_online(worker):
        return jsonify(
            error="worker_heartbeat_required",
            message=(
                "Send a successful heartbeat before requesting "
                "account assignments or credentials."
            ),
        ), 409

    return None


def _validate_requested_worker_id(worker):
    requested_id = _requested_worker_id()

    if requested_id == "":
        return jsonify(
            error="invalid_worker_id"
        ), 400

    if (
        requested_id is not None
        and requested_id != worker.agent_id
    ):
        return jsonify(
            error="worker_identity_mismatch"
        ), 403

    return None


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

    safe_metrics = {}

    for key, value in metrics.items():

        if key not in ALLOWED_METRICS:
            continue

        number = _metric_number(
            value,
            integer=(key in INTEGER_METRICS),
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
# ACCOUNT VALIDATION
# ============================================================

def _account_validation_error(account):
    if account.is_deleted:
        return "account_is_deleted"

    platform = str(
        account.platform or ""
    ).strip().upper()

    if platform != SUPPORTED_PLATFORM:
        return "unsupported_account_platform"

    mode = str(
        account.mode or ""
    ).strip().lower()

    if mode not in SUPPORTED_MODES:
        return "invalid_account_mode"

    login = str(
        account.login or ""
    ).strip()

    if not login or not login.isdigit():
        return "valid_mt5_login_required"

    if not str(account.server or "").strip():
        return "mt5_server_required"

    if not str(account.broker or "").strip():
        return "broker_required"

    return None


# ============================================================
# CREDENTIAL HELPERS
# ============================================================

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
    ).strip().upper()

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


# ============================================================
# LICENCE AUTHORIZATION
# ============================================================

def _new_entries_authorized(owner_id):
    """
    Licence authorization applies only to NEW entries.

    A licence lookup failure fails closed for new entries,
    but does not prevent credential delivery or position
    management.
    """

    try:
        from ..licences.service import can_start_new_entries

        return bool(
            can_start_new_entries(owner_id)
        )

    except Exception:
        db.session.rollback()

        current_app.logger.exception(
            "Licence authorization check failed; "
            "new entries will remain disabled"
        )

        return False


# ============================================================
# TELEMETRY HELPERS
# ============================================================

def _get_account_telemetry(account_id):
    return AccountTelemetry.query.filter_by(
        account_id=account_id
    ).first()


def _telemetry_is_recent(telemetry, now=None):
    if telemetry is None or telemetry.updated_at is None:
        return False

    now = now or utcnow()

    updated = _normalize_datetime(
        telemetry.updated_at
    )

    age = (now - updated).total_seconds()

    return 0 <= age <= TELEMETRY_MAX_AGE_SECONDS


def _live_trading_allowed(account):
    """
    REAL account mode alone must not enable live execution.

    The global backend switch must also explicitly allow it.
    """

    mode = str(
        account.mode or ""
    ).strip().lower()

    return (
        mode == "live"
        and bool(
            current_app.config.get(
                "ALLOW_LIVE_TRADING",
                False,
            )
        )
    )


def _account_public_data(
    account,
    worker_capacity,
    worker_assigned_count,
    now,
):
    credential_info = _credential_status(account)

    telemetry = _get_account_telemetry(account.id)

    telemetry_recent = _telemetry_is_recent(
        telemetry,
        now,
    )

    broker_connected = bool(
        telemetry
        and telemetry_recent
        and telemetry.connected_to_broker
    )

    mode = str(
        account.mode or ""
    ).strip().lower()

    return {
        "id": account.id,
        "platform": SUPPORTED_PLATFORM,
        "login": account.login,
        "server": account.server,
        "broker": account.broker,
        "mode": mode,
        "symbol": account.symbol,
        "desired_state": account.desired_state,
        "risk_settings": account.risk_settings or {},

        "credential_ready": credential_info[
            "credential_ready"
        ],

        "credential_version": credential_info[
            "credential_version"
        ],

        "live_trading_allowed": _live_trading_allowed(
            account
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
    """
    Enroll a Windows worker.

    Requires the backend enrollment secret.
    The generated individual worker secret is returned once.
    """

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

    try:
        worker = Agent.query.filter_by(
            agent_id=worker_id
        ).with_for_update().first()

        if worker and worker.secret_hash:
            return jsonify(
                error=(
                    "worker_already_enrolled_"
                    "contact_admin_for_rotation"
                )
            ), 409

        if worker is None:
            worker = Agent(
                agent_id=worker_id
            )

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
        db.session.commit()

    except SQLAlchemyError:
        return _database_error_response(
            "worker_registration_failed"
        )

    response = jsonify(
        worker_id=worker_id,
        agent_id=worker_id,
        worker_secret=generated_secret,
        notice=(
            "Store this secret securely. "
            "It will not be displayed again."
        ),
    )

    return _no_store(response), 201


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

    try:
        worker.hostname = _safe_text(
            data.get("hostname", worker.hostname or ""),
            120,
        )

        worker.metrics = safe_metrics
        worker.status = "ONLINE"
        worker.last_seen = utcnow()

        db.session.add(worker)
        db.session.commit()

    except SQLAlchemyError:
        return _database_error_response(
            "heartbeat_failed"
        )

    return jsonify(
        ok=True,
        worker_id=worker.agent_id,
        status="ONLINE",
        server_time=utcnow().isoformat(),
        capacity=_get_worker_capacity(worker),
    ), 200


# ============================================================
# ASSIGNED ACCOUNTS
# ============================================================

@bp.get("/accounts")
def assigned_accounts():
    """
    Return accounts assigned to this authenticated worker.

    Eligible unassigned accounts can be assigned automatically
    while respecting the worker's configured capacity.
    """

    worker = request.execution_worker

    identity_error = _validate_requested_worker_id(
        worker
    )

    if identity_error:
        return identity_error

    online_error = _require_online_worker(worker)

    if online_error:
        return online_error

    worker_id = worker.agent_id

    try:
        # Lock this worker while calculating and consuming capacity.
        worker = (
            Agent.query
            .filter_by(
                agent_id=worker_id,
                status="ONLINE",
            )
            .with_for_update()
            .first()
        )

        if worker is None or not _worker_is_online(worker):
            db.session.rollback()

            return jsonify(
                error="worker_not_online"
            ), 409

        now = utcnow()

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
            if str(
                account.platform or ""
            ).strip().upper() == SUPPORTED_PLATFORM
        ]

        capacity = _get_worker_capacity(worker)

        available = max(
            0,
            capacity - len(active_rows),
        )

        pending_accounts = []

        if available > 0:
            candidates = (
                TradingAccount.query
                .filter(
                    TradingAccount.agent_id.is_(None),
                    TradingAccount.is_deleted.is_(False),
                    TradingAccount.platform == SUPPORTED_PLATFORM,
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

            for account in candidates:
                if _account_validation_error(account):
                    continue

                credential_info = _credential_status(
                    account
                )

                if not credential_info["credential_ready"]:
                    continue

                account.agent_id = worker_id
                pending_accounts.append(account)

            if pending_accounts:
                db.session.flush()

        db.session.commit()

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

    except SQLAlchemyError:
        return _database_error_response(
            "account_assignment_failed"
        )


# ============================================================
# ACCOUNT CREDENTIAL DELIVERY
# ============================================================

@bp.get("/accounts/<int:account_id>/credentials")
def account_credentials(account_id):
    """
    Deliver broker credentials only to the authenticated,
    online worker currently assigned to the account.

    Licence expiry or licence-service failure must not prevent
    management of already-open positions.
    """

    worker = request.execution_worker

    identity_error = _validate_requested_worker_id(
        worker
    )

    if identity_error:
        return identity_error

    online_error = _require_online_worker(worker)

    if online_error:
        return online_error

    worker_id = worker.agent_id

    try:
        account = TradingAccount.query.filter_by(
            id=account_id,
            agent_id=worker_id,
            is_deleted=False,
        ).first()

        if account is None:
            return jsonify(
                error="account_not_assigned_to_worker"
            ), 403

        validation_error = _account_validation_error(
            account
        )

        if validation_error:
            return jsonify(
                error=validation_error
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
        ).strip().upper()

        if credential_type != "PASSWORD":
            return jsonify(
                error="invalid_mt5_credential_type"
            ), 409

        if not credential.password_ciphertext:
            return jsonify(
                error="credential_ciphertext_missing"
            ), 404

        # Decrypt only after verifying worker identity,
        # worker status, account assignment and credential status.
        from ..security.credential_vault import open_credential

        password = open_credential(
            credential.password_ciphertext,
            SUPPORTED_PLATFORM,
            account.id,
        )

        if not isinstance(password, str) or not password:
            return jsonify(
                error="credential_decryption_failed"
            ), 503

        # A failed licence check disables new entries only.
        # It does not prevent delivery of credentials needed
        # to manage positions that already exist.
        new_entries_authorized = _new_entries_authorized(
            account.owner_id
        )

        mode = str(
            account.mode or ""
        ).strip().lower()

        response_data = {
            "account_id": account.id,
            "platform": SUPPORTED_PLATFORM,
            "broker": account.broker,
            "mode": mode,
            "symbol": account.symbol,
            "login": account.login,
            "server": account.server,
            "password": password,

            "credential_version": int(
                credential.version or 0
            ),

            "desired_state": account.desired_state,
            "risk_settings": account.risk_settings or {},

            "live_trading_allowed": _live_trading_allowed(
                account
            ),

            "new_entries_authorized": (
                new_entries_authorized
            ),

            "ea_token_required": False,

            # This field is deliberately explicit:
            # the worker must continue managing existing positions
            # even when new_entries_authorized is false.
            "manage_existing_positions": True,
        }

        response = jsonify(response_data)

        return _no_store(response), 200

    except Exception:
        db.session.rollback()

        current_app.logger.exception(
            "MT5 credential retrieval failed for account_id=%s",
            account_id,
        )

        return jsonify(
            error="credential_unavailable"
        ), 503


# ============================================================
# WORKER STATUS
# ============================================================

@bp.get("/status")
def worker_status():
    worker = request.execution_worker

    identity_error = _validate_requested_worker_id(
        worker
    )

    if identity_error:
        return identity_error

    online = _worker_is_online(worker)

    return jsonify({
        "worker_id": worker.agent_id,
        "status": "ONLINE" if online else "OFFLINE",
        "hostname": worker.hostname,
        "last_seen": (
            worker.last_seen.isoformat()
            if worker.last_seen else None
        ),
        "capacity": _get_worker_capacity(worker),
        "metrics": worker.metrics or {},
    }), 200
