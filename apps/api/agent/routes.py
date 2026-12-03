
"""Authenticated execution-worker registration and account coordination.

This module provides the central control-plane endpoints used by
persistent MT4 and MT5 execution workers.

The API coordinates accounts, credentials and worker health.
It must not process every market tick or make trading-entry decisions.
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


bp = Blueprint(
    "agent_control",
    __name__,
    url_prefix="/api/agent",
)

MAX_WORKER_ID_LENGTH = 80
MAX_WORKER_CAPACITY = 1000
TELEMETRY_MAX_AGE_SECONDS = 90


def utcnow():
    """Return the current timezone-aware UTC time."""
    return datetime.now(timezone.utc)


def _normalize_worker_id(value):
    """Validate an execution-worker identifier."""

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
    """Return bounded text suitable for storing as metadata."""

    if not isinstance(value, str):
        return ""

    return value.strip()[:max_length]


def _json_object():
    """Read a JSON object from the request."""

    data = request.get_json(silent=True)

    if not isinstance(data, dict):
        return None

    return data


def _bootstrap_authorized():
    """Validate the initial worker-enrollment secret."""

    supplied = request.headers.get("X-Agent-Secret", "")

    expected = str(
        current_app.config.get("AGENT_SHARED_SECRET", "")
    )

    return bool(
        expected
        and supplied
        and hmac.compare_digest(supplied, expected)
    )


def _get_authenticated_worker():
    """Authenticate a registered execution worker."""

    worker_id = _normalize_worker_id(
        request.headers.get("X-Agent-ID", "")
    )

    supplied_secret = request.headers.get(
        "X-Agent-Secret",
        "",
    )

    if not worker_id or not supplied_secret:
        return None

    worker = Agent.query.filter_by(
        agent_id=worker_id
    ).first()

    if worker is None or not worker.secret_hash:
        return None

    candidate_hash = hashlib.sha256(
        supplied_secret.encode("utf-8")
    ).hexdigest()

    if not hmac.compare_digest(
        candidate_hash,
        worker.secret_hash,
    ):
        return None

    return worker


@bp.before_request
def require_worker_authentication():
    """Protect all worker endpoints."""

    if request.endpoint == "agent_control.register_agent":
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

    # Reuse the authenticated object within this request.
    request.execution_worker = worker

    return None


def _metric_number(value, integer=False):
    """Validate a non-negative finite worker metric."""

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


def _telemetry_is_recent(telemetry, now=None):
    """Check whether account telemetry is recent enough to trust."""

    if telemetry is None or telemetry.updated_at is None:
        return False

    now = now or utcnow()
    updated = telemetry.updated_at

    if updated.tzinfo is None:
        updated = updated.replace(tzinfo=timezone.utc)
    else:
        updated = updated.astimezone(timezone.utc)

    age = (now - updated).total_seconds()

    return 0 <= age <= TELEMETRY_MAX_AGE_SECONDS


def _credential_status(account_id):
    """Return credential metadata without exposing the password."""

    credential = AccountCredential.query.filter_by(
        account_id=account_id
    ).first()

    if credential is None:
        return {
            "credential_ready": False,
            "credential_version": 0,
        }

    return {
        "credential_ready": not bool(credential.revoked),
        "credential_version": int(credential.version or 0),
    }


def _release_removed_account(account, worker_id, now):
    """Release a deleted account only after fresh flat-account telemetry."""

    telemetry = AccountTelemetry.query.filter_by(
        account_id=account.id
    ).first()

    if not (
        telemetry
        and _telemetry_is_recent(telemetry, now)
        and telemetry.connected_to_broker
        and telemetry.open_positions_count == 0
        and not telemetry.entries_enabled
    ):
        return False

    account.agent_id = None
    account.actual_state = "REMOVED"

    credential = AccountCredential.query.filter_by(
        account_id=account.id
    ).first()

    if credential:
        credential.revoked = True
        credential.version += 1

    # Rotate the account's EA token hash and discard its encrypted
    # token so that a previously issued token cannot be reused.
    account.ea_token_hash = hashlib.sha256(
        secrets.token_urlsafe(32).encode("utf-8")
    ).hexdigest()

    account.ea_token_ciphertext = None
    account.ea_token_version += 1

    from ..security.audit_service import record_audit

    record_audit(
        "account.removal.completed",
        None,
        "account",
        account.id,
        {
            "worker_id": worker_id,
        },
        None,
    )

    return True


def _get_worker_capacity(worker):
    """Calculate the effective account capacity for a worker."""

    configured_capacity = max(
        1,
        min(
            MAX_WORKER_CAPACITY,
            int(worker.capacity or 20),
        ),
    )

    metrics = worker.metrics or {}

    if "recommended_capacity" not in metrics:
        return configured_capacity

    try:
        resource_capacity = _metric_number(
            metrics["recommended_capacity"],
            integer=True,
        )

        resource_capacity = min(
            MAX_WORKER_CAPACITY,
            resource_capacity,
        )

    except ValueError:
        return 0

    return min(
        configured_capacity,
        resource_capacity,
    )


@bp.post("/register")
def register_agent():
    """Enroll a new persistent execution worker."""

    data = _json_object()

    if data is None:
        return jsonify(
            error="invalid_json_object"
        ), 400

    worker_id = _normalize_worker_id(
        data.get("agent_id", data.get("worker_id", ""))
    )

    if not worker_id:
        return jsonify(
            error="valid_worker_id_required"
        ), 400

    worker = Agent.query.filter_by(
        agent_id=worker_id
    ).first()

    if worker and worker.secret_hash:
        return jsonify(
            error="worker_already_enrolled_contact_admin_for_rotation"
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

    # This is the only response containing the generated worker secret.
    # The worker must store it securely and never log it.
    return jsonify(
        worker_id=worker_id,
        agent_id=worker_id,
        worker_secret=generated_secret,
        notice="Store this secret securely. It is displayed only once.",
    ), 201


@bp.post("/heartbeat")
def heartbeat():
    """Receive health and resource metrics from a worker."""

    data = _json_object()

    if data is None:
        return jsonify(
            error="invalid_json_object"
        ), 400

    worker = request.execution_worker

    supplied_worker_id = _normalize_worker_id(
        data.get("worker_id", data.get("agent_id", ""))
    )

    authenticated_worker_id = _normalize_worker_id(
        request.headers.get("X-Agent-ID", "")
    )

    if not supplied_worker_id:
        return jsonify(
            error="worker_id_required"
        ), 400

    if supplied_worker_id != authenticated_worker_id:
        return jsonify(
            error="worker_identity_mismatch"
        ), 403

    metrics = data.get("metrics") or {}

    if not isinstance(metrics, dict):
        return jsonify(
            error="metrics_must_be_object"
        ), 400

    allowed_metrics = {
        "cpu_count",
        "cpu_percent",
        "memory_total_bytes",
        "memory_available_bytes",
        "memory_percent",
        "process_count",
        "disk_free_bytes",
        "recommended_capacity",
        "mt4_terminal_processes",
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
        "mt4_terminal_processes",
        "mt5_terminal_processes",
        "active_account_count",
        "connected_account_count",
    }

    safe_metrics = {}

    try:
        for key, value in metrics.items():
            if key not in allowed_metrics:
                continue

            number = _metric_number(
                value,
                integer=(key in integer_metrics),
            )

            if key in {
                "cpu_percent",
                "memory_percent",
            } and number > 100:
                raise ValueError("invalid_worker_metric")

            if (
                key == "recommended_capacity"
                and number > MAX_WORKER_CAPACITY
            ):
                raise ValueError("invalid_worker_metric")

            safe_metrics[key] = number

    except ValueError:
        return jsonify(
            error="invalid_worker_metric"
        ), 400

    worker.hostname = _safe_text(
        data.get("hostname", ""),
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
            "Execution-worker heartbeat persistence failed"
        )

        return jsonify(
            error="heartbeat_failed"
        ), 500

    return jsonify(
        ok=True,
        worker_id=worker.agent_id,
        status="ONLINE",
        server_time=utcnow().isoformat(),
    ), 200


@bp.get("/accounts")
def assigned_accounts():
    """Return accounts assigned to the authenticated worker."""

    worker = request.execution_worker
    worker_id = worker.agent_id

    requested_worker_id = request.args.get(
        "worker_id",
        request.args.get("agent_id"),
    )

    if requested_worker_id:
        if _normalize_worker_id(requested_worker_id) != worker_id:
            return jsonify(
                error="worker_identity_mismatch"
            ), 403

    worker = (
        Agent.query
        .filter_by(
            agent_id=worker_id,
            status="ONLINE",
        )
        .with_for_update()
        .first()
    )

    if worker is None:
        return jsonify(
            error="worker_not_registered"
        ), 409

    now = utcnow()

    assigned_rows = TradingAccount.query.filter_by(
        agent_id=worker_id
    ).all()

    active_rows = []

    for account in assigned_rows:
        if account.is_deleted:
            _release_removed_account(
                account,
                worker_id,
                now,
            )
            continue

        active_rows.append(account)

    effective_capacity = _get_worker_capacity(worker)

    available_capacity = max(
        0,
        effective_capacity - len(active_rows),
    )

    pending_accounts = []

    if available_capacity > 0:
        pending_accounts = (
            TradingAccount.query
            .filter(
                TradingAccount.agent_id.is_(None),
                TradingAccount.is_deleted.is_(False),
            )
            .order_by(TradingAccount.id)
            .with_for_update(skip_locked=True)
            .limit(min(10, available_capacity))
            .all()
        )

        for account in pending_accounts:
            account.agent_id = worker_id

        if pending_accounts:
            db.session.flush()

    try:
        db.session.commit()

    except Exception:
        db.session.rollback()

        current_app.logger.exception(
            "Execution-worker account assignment failed"
        )

        return jsonify(
            error="account_assignment_failed"
        ), 500

    active_rows.extend(pending_accounts)

    assigned_count = len(active_rows)

    response_accounts = []

    for account in active_rows:
        credential_info = _credential_status(account.id)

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

        response_accounts.append({
            "id": account.id,
            "login": account.login,
            "server": account.server,
            "broker": account.broker,
            "mode": account.mode,
            "symbol": account.symbol,
            "desired_state": account.desired_state,
            "ea_token_hash": account.ea_token_hash,
            "ea_token_version": account.ea_token_version,
            "credential_version": credential_info[
                "credential_version"
            ],
            "risk_settings": account.risk_settings or {},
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
            "credential_ready": credential_info[
                "credential_ready"
            ],
            "is_deleted": account.is_deleted,
            "worker_capacity": effective_capacity,
            "worker_assigned_count": assigned_count,
        })

    return jsonify(
        worker_id=worker_id,
        accounts=response_accounts,
    ), 200


@bp.get("/accounts/<int:account_id>/credentials")
def account_credentials(account_id):
    """Deliver credentials only to the worker assigned to the account."""

    worker = request.execution_worker
    worker_id = worker.agent_id

    requested_worker_id = request.args.get(
        "worker_id",
        request.args.get("agent_id"),
    )

    if requested_worker_id:
        if _normalize_worker_id(requested_worker_id) != worker_id:
            return jsonify(
                error="worker_identity_mismatch"
            ), 403

    account = TradingAccount.query.filter_by(
        id=account_id,
        agent_id=worker_id,
        is_deleted=False,
    ).first()

    if account is None:
        return jsonify(
            error="account_not_assigned_to_worker"
        ), 403

    credential = AccountCredential.query.filter_by(
        account_id=account_id,
        revoked=False,
    ).first()

    if credential is None:
        return jsonify(
            error="credential_missing_or_revoked"
        ), 404

    from ..security.credential_vault import (
        open_mt5_password,
        seal_mt5_password,
    )

    from ..security.encryption import (
        decrypt_secret,
        encrypt_secret,
    )

    try:
        from cryptography.exceptions import InvalidTag

        try:
            password = open_mt5_password(
                credential.password_ciphertext,
                account.id,
            )

        except InvalidTag:
            # Upgrade legacy ciphertext after authenticated access.
            password = open_mt5_password(
                credential.password_ciphertext
            )

            credential.password_ciphertext = seal_mt5_password(
                password,
                account.id,
            )

        try:
            ea_token = (
                decrypt_secret(
                    account.ea_token_ciphertext,
                    f"ea-token:{account.id}",
                )
                if account.ea_token_ciphertext
                else None
            )

        except InvalidTag:
            ea_token = decrypt_secret(
                account.ea_token_ciphertext
            )

            account.ea_token_ciphertext = encrypt_secret(
                ea_token,
                f"ea-token:{account.id}",
            )

        if not ea_token:
            db.session.rollback()

            return jsonify(
                error="ea_token_unavailable"
            ), 503

        db.session.commit()

    except Exception:
        db.session.rollback()

        current_app.logger.exception(
            "Credential decryption failed for account_id=%s",
            account_id,
        )

        return jsonify(
            error="credential_unavailable"
        ), 503

    # Credential responses contain secrets.
    # Never log, cache or expose these responses to browser clients.
    response = jsonify(
        account_id=account.id,
        login=account.login,
        server=account.server,
        broker=account.broker,
        mode=account.mode,
        symbol=account.symbol,
        password=password,
        ea_token=ea_token,
        credential_version=credential.version,
    )

    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"

    return response, 200
