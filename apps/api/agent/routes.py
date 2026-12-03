
"""Authenticated Exness MT5 execution-worker registration and coordination."""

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
TELEMETRY_MAX_AGE_SECONDS = 90


def utcnow():
    return datetime.now(timezone.utc)


def _normalize_worker_id(value):
    if not isinstance(value, str):
        return ""
    value = value.strip()
    if not re.fullmatch(rf"[A-Za-z0-9._-]{{1,{MAX_WORKER_ID_LENGTH}}}", value):
        return ""
    return value


def _safe_text(value, max_length):
    return value.strip()[:max_length] if isinstance(value, str) else ""


def _json_object():
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else None


def _is_exness_mt5(account):
    platform = str(getattr(account, "platform", "") or "").strip().upper()
    broker = str(getattr(account, "broker", "") or "").strip().upper()

    return (
        platform == "MT5"
        and "EXNESS" in broker
    )


def _bootstrap_authorized():
    supplied = request.headers.get(
        "X-Worker-Enrollment-Secret",
        request.headers.get("X-Agent-Secret", ""),
    )
    expected = str(current_app.config.get("AGENT_SHARED_SECRET", ""))

    return bool(
        expected
        and supplied
        and hmac.compare_digest(supplied, expected)
    )


def _request_worker_id():
    return _normalize_worker_id(
        request.headers.get(
            "X-Worker-ID",
            request.headers.get("X-Agent-ID", ""),
        )
    )


def _get_authenticated_worker():
    worker_id = _request_worker_id()
    supplied = request.headers.get(
        "X-Worker-Secret",
        request.headers.get("X-Agent-Secret", ""),
    )

    if not worker_id or not supplied:
        return None

    worker = Agent.query.filter_by(agent_id=worker_id).first()

    if worker is None or not worker.secret_hash:
        return None

    candidate = hashlib.sha256(
        supplied.encode("utf-8")
    ).hexdigest()

    if not hmac.compare_digest(candidate, worker.secret_hash):
        return None

    return worker


@bp.before_request
def require_worker_authentication():
    if request.endpoint == "agent_control.register_agent":
        if not _bootstrap_authorized():
            return jsonify(error="worker_bootstrap_unauthorized"), 401
        return None

    worker = _get_authenticated_worker()

    if worker is None:
        return jsonify(error="worker_unauthorized"), 401

    request.execution_worker = worker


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


def _telemetry_is_recent(telemetry, now=None):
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


def _credential_status(account):
    credential = AccountCredential.query.filter_by(
        account_id=account.id
    ).first()

    if credential is None:
        return {"credential_ready": False, "credential_version": 0}

    credential_type = str(
        getattr(credential, "credential_type", "PASSWORD") or "PASSWORD"
    ).upper()

    ready = (
        not bool(credential.revoked)
        and credential_type == "PASSWORD"
        and bool(credential.password_ciphertext)
    )

    return {
        "credential_ready": ready,
        "credential_version": int(credential.version or 0),
    }


def _get_worker_capacity(worker):
    try:
        configured = int(worker.capacity or 20)
    except (TypeError, ValueError):
        configured = 20

    configured = max(1, min(MAX_WORKER_CAPACITY, configured))
    metrics = worker.metrics or {}

    if "recommended_capacity" not in metrics:
        return configured

    try:
        recommended = _metric_number(
            metrics["recommended_capacity"],
            integer=True,
        )
    except ValueError:
        return 0

    recommended = min(MAX_WORKER_CAPACITY, recommended)
    return min(configured, recommended)


@bp.post("/register")
def register_agent():
    data = _json_object()

    if data is None:
        return jsonify(error="invalid_json_object"), 400

    worker_id = _normalize_worker_id(
        data.get("worker_id", data.get("agent_id", ""))
    )

    if not worker_id:
        return jsonify(error="valid_worker_id_required"), 400

    worker = Agent.query.filter_by(agent_id=worker_id).first()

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

    worker.hostname = _safe_text(data.get("hostname", ""), 120)
    worker.status = "ONLINE"
    worker.last_seen = utcnow()

    db.session.add(worker)

    try:
        db.session.commit()
    except Exception:
        db.session.rollback()
        current_app.logger.exception("Execution-worker enrollment failed")
        return jsonify(error="worker_registration_failed"), 500

    return jsonify(
        worker_id=worker_id,
        agent_id=worker_id,
        worker_secret=generated_secret,
        notice="Store this secret securely. It is displayed only once.",
    ), 201


@bp.post("/heartbeat")
def heartbeat():
    data = _json_object()

    if data is None:
        return jsonify(error="invalid_json_object"), 400

    worker = request.execution_worker

    supplied_id = _normalize_worker_id(
        data.get("worker_id", data.get("agent_id", ""))
    )

    if not supplied_id:
        return jsonify(error="worker_id_required"), 400

    if supplied_id != worker.agent_id:
        return jsonify(error="worker_identity_mismatch"), 403

    metrics = data.get("metrics") or {}

    if not isinstance(metrics, dict):
        return jsonify(error="metrics_must_be_object"), 400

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

    try:
        for key, value in metrics.items():
            if key not in allowed_metrics:
                continue

            number = _metric_number(
                value,
                integer=(key in integer_metrics),
            )

            if key in {"cpu_percent", "memory_percent"} and number > 100:
                raise ValueError("invalid_worker_metric")

            if key == "recommended_capacity" and number > MAX_WORKER_CAPACITY:
                raise ValueError("invalid_worker_metric")

            safe_metrics[key] = number

    except ValueError:
        return jsonify(error="invalid_worker_metric"), 400

    worker.hostname = _safe_text(data.get("hostname", ""), 120)
    worker.metrics = safe_metrics
    worker.status = "ONLINE"
    worker.last_seen = utcnow()

    db.session.add(worker)

    try:
        db.session.commit()
    except Exception:
        db.session.rollback()
        current_app.logger.exception("Worker heartbeat persistence failed")
        return jsonify(error="heartbeat_failed"), 500

    return jsonify(
        ok=True,
        worker_id=worker.agent_id,
        status="ONLINE",
        server_time=utcnow().isoformat(),
    ), 200


@bp.get("/accounts")
def assigned_accounts():
    worker = request.execution_worker
    worker_id = worker.agent_id

    requested_id = request.args.get(
        "worker_id",
        request.args.get("agent_id"),
    )

    if requested_id and _normalize_worker_id(requested_id) != worker_id:
        return jsonify(error="worker_identity_mismatch"), 403

    worker = Agent.query.filter_by(
        agent_id=worker_id,
        status="ONLINE",
    ).with_for_update().first()

    if worker is None:
        return jsonify(error="worker_not_registered"), 409

    now = utcnow()

    assigned_rows = TradingAccount.query.filter_by(
        agent_id=worker_id,
        is_deleted=False,
    ).all()

    # Do not expose or execute accounts outside the supported platform.
    active_rows = [
        account for account in assigned_rows
        if _is_exness_mt5(account)
    ]

    capacity = _get_worker_capacity(worker)
    available = max(0, capacity - len(active_rows))

    pending_accounts = []

    if available > 0:
        pending_accounts = (
            TradingAccount.query
            .filter(
                TradingAccount.agent_id.is_(None),
                TradingAccount.is_deleted.is_(False),
                TradingAccount.platform == "MT5",
            )
            .order_by(TradingAccount.id)
            .with_for_update(skip_locked=True)
            .limit(min(10, available))
            .all()
        )

        # Confirm the broker before assigning the account.
        pending_accounts = [
            account for account in pending_accounts
            if _is_exness_mt5(account)
        ]

        for account in pending_accounts:
            account.agent_id = worker_id

        if pending_accounts:
            db.session.flush()

    try:
        db.session.commit()
    except Exception:
        db.session.rollback()
        current_app.logger.exception("Worker account assignment failed")
        return jsonify(error="account_assignment_failed"), 500

    active_rows.extend(pending_accounts)
    assigned_count = len(active_rows)

    response_accounts = []

    for account in active_rows:
        credential_info = _credential_status(account)

        telemetry = AccountTelemetry.query.filter_by(
            account_id=account.id
        ).first()

        telemetry_recent = _telemetry_is_recent(telemetry, now)

        broker_connected = bool(
            telemetry
            and telemetry_recent
            and telemetry.connected_to_broker
        )

        response_accounts.append({
            "id": account.id,
            "platform": "MT5",
            "login": account.login,
            "server": account.server,
            "broker": account.broker,
            "mode": account.mode,
            "symbol": account.symbol,
            "desired_state": account.desired_state,
            "ea_token_version": account.ea_token_version,
            "credential_version": credential_info["credential_version"],
            "risk_settings": account.risk_settings or {},
            "live_trading_allowed": bool(
                account.mode == "live"
                and current_app.config.get("ALLOW_LIVE_TRADING", False)
            ),
            "open_positions_count": (
                telemetry.open_positions_count if broker_connected else None
            ),
            "telemetry_recent": telemetry_recent,
            "broker_connected": broker_connected,
            "entries_enabled": (
                bool(telemetry.entries_enabled) if broker_connected else None
            ),
            "credential_ready": credential_info["credential_ready"],
            "is_deleted": account.is_deleted,
            "worker_capacity": capacity,
            "worker_assigned_count": assigned_count,
        })

    return jsonify(
        worker_id=worker_id,
        accounts=response_accounts,
    ), 200


@bp.get("/accounts/<int:account_id>/credentials")
def account_credentials(account_id):
    worker = request.execution_worker
    worker_id = worker.agent_id

    requested_id = request.args.get(
        "worker_id",
        request.args.get("agent_id"),
    )

    if requested_id and _normalize_worker_id(requested_id) != worker_id:
        return jsonify(error="worker_identity_mismatch"), 403

    account = TradingAccount.query.filter_by(
        id=account_id,
        agent_id=worker_id,
        is_deleted=False,
    ).first()

    if account is None or not _is_exness_mt5(account):
        return jsonify(error="account_not_assigned_to_exness_mt5_worker"), 403

    credential = AccountCredential.query.filter_by(
        account_id=account_id,
        revoked=False,
    ).first()

    if credential is None:
        return jsonify(error="credential_missing_or_revoked"), 404

    credential_type = str(
        getattr(credential, "credential_type", "PASSWORD") or "PASSWORD"
    ).upper()

    if credential_type != "PASSWORD":
        return jsonify(error="invalid_mt5_credential_type"), 409

    from ..security.credential_vault import open_credential, seal_credential
    from ..security.encryption import decrypt_secret, encrypt_secret

    try:
        try:
            password = open_credential(
                credential.password_ciphertext,
                "MT5",
                account.id,
            )
        except Exception as primary_error:
            from cryptography.exceptions import InvalidTag

            if not isinstance(primary_error, InvalidTag):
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

        ea_token = None

        if account.ea_token_ciphertext:
            try:
                ea_token = decrypt_secret(
                    account.ea_token_ciphertext,
                    f"ea-token:{account.id}",
                )
            except Exception as token_error:
                from cryptography.exceptions import InvalidTag

                if not isinstance(token_error, InvalidTag):
                    raise

                ea_token = decrypt_secret(account.ea_token_ciphertext)

                account.ea_token_ciphertext = encrypt_secret(
                    ea_token,
                    f"ea-token:{account.id}",
                )

        if not ea_token:
            db.session.rollback()
            return jsonify(error="ea_token_unavailable"), 503

        response_data = {
            "account_id": account.id,
            "platform": "MT5",
            "broker": account.broker,
            "mode": account.mode,
            "symbol": account.symbol,
            "login": account.login,
            "server": account.server,
            "password": password,
            "ea_token": ea_token,
            "credential_version": credential.version,
        }

        db.session.commit()

    except Exception:
        db.session.rollback()
        current_app.logger.exception(
            "MT5 credential retrieval failed for account_id=%s",
            account_id,
        )
        return jsonify(error="credential_unavailable"), 503

    response = jsonify(response_data)
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"

    return response, 200
