
"""Authenticated Oracle agent assignment and credential delivery."""

import hashlib
import hmac
import math
import re
import secrets
from datetime import datetime, timedelta, timezone

from flask import Blueprint, request, jsonify, current_app

from ..extensions import db
from ..models import (
    Agent,
    TradingAccount,
    AccountCredential,
    AccountTelemetry,
)

bp = Blueprint("agent_control", __name__, url_prefix="/api/agent")

MAX_AGENT_ID_LENGTH = 80
MAX_CAPACITY = 1000
TELEMETRY_MAX_AGE_SECONDS = 90


def utcnow():
    return datetime.now(timezone.utc)


def _normalize_agent_id(value):
    if not isinstance(value, str):
        return ""

    value = value.strip()

    if not re.fullmatch(
        rf"[A-Za-z0-9._-]{{1,{MAX_AGENT_ID_LENGTH}}}",
        value,
    ):
        return ""

    return value


def _bootstrap_authorized():
    supplied = request.headers.get("X-Agent-Secret", "")
    expected = str(
        current_app.config.get("AGENT_SHARED_SECRET", "")
    )

    return bool(
        expected
        and supplied
        and hmac.compare_digest(supplied, expected)
    )


def _authorized():
    agent_id = _normalize_agent_id(
        request.headers.get("X-Agent-ID", "")
    )
    supplied = request.headers.get("X-Agent-Secret", "")

    if not agent_id or not supplied:
        return False

    agent = Agent.query.filter_by(
        agent_id=agent_id
    ).first()

    if not agent or not agent.secret_hash:
        return False

    candidate = hashlib.sha256(
        supplied.encode("utf-8")
    ).hexdigest()

    return hmac.compare_digest(
        candidate,
        agent.secret_hash,
    )


@bp.before_request
def require_agent_secret():
    if request.endpoint == "agent_control.register_agent":
        if not _bootstrap_authorized():
            return jsonify(
                error="agent_bootstrap_unauthorized"
            ), 401

        return None

    if not _authorized():
        return jsonify(error="agent_unauthorized"), 401


def _json_object():
    data = request.get_json(silent=True)

    if not isinstance(data, dict):
        return None

    return data


def _safe_text(value, max_length):
    if not isinstance(value, str):
        return ""

    return value.strip()[:max_length]


def _telemetry_is_recent(telemetry, now=None):
    if telemetry is None or telemetry.updated_at is None:
        return False

    now = now or utcnow()
    updated = telemetry.updated_at

    if updated.tzinfo is None:
        updated = updated.replace(tzinfo=timezone.utc)

    age = (now - updated).total_seconds()

    return 0 <= age <= TELEMETRY_MAX_AGE_SECONDS


def _metric_number(value, integer=False):
    if isinstance(value, bool):
        raise ValueError("invalid_agent_metric")

    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("invalid_agent_metric") from exc

    if not math.isfinite(number) or number < 0:
        raise ValueError("invalid_agent_metric")

    if integer and number != int(number):
        raise ValueError("invalid_agent_metric")

    return int(number) if integer else number


@bp.post("/register")
def register_agent():
    data = _json_object()

    if data is None:
        return jsonify(error="invalid_json_object"), 400

    agent_id = _normalize_agent_id(data.get("agent_id", ""))

    if not agent_id:
        return jsonify(error="valid_agent_id_required"), 400

    row = Agent.query.filter_by(
        agent_id=agent_id
    ).first()

    if row and row.secret_hash:
        return jsonify(
            error="agent_already_enrolled_contact_admin_for_rotation"
        ), 409

    if row is None:
        row = Agent(agent_id=agent_id)

    secret = secrets.token_urlsafe(48)

    row.secret_hash = hashlib.sha256(
        secret.encode("utf-8")
    ).hexdigest()

    row.hostname = _safe_text(
        data.get("hostname", ""),
        120,
    )

    row.status = "ONLINE"
    row.last_seen = utcnow()

    db.session.add(row)

    try:
        db.session.commit()
    except Exception:
        db.session.rollback()
        current_app.logger.exception(
            "Oracle agent enrollment failed"
        )
        return jsonify(error="agent_registration_failed"), 500

    return jsonify(
        agent_id=agent_id,
        agent_secret=secret,
        notice="Store this secret securely; it is shown only once.",
    ), 201


@bp.post("/heartbeat")
def heartbeat():
    data = _json_object()

    if data is None:
        return jsonify(error="invalid_json_object"), 400

    agent_id = _normalize_agent_id(
        data.get("agent_id", "")
    )

    header_agent_id = _normalize_agent_id(
        request.headers.get("X-Agent-ID", "")
    )

    if not agent_id:
        return jsonify(error="agent_id_required"), 400

    if agent_id != header_agent_id:
        return jsonify(
            error="agent_identity_mismatch"
        ), 403

    row = Agent.query.filter_by(
        agent_id=agent_id
    ).first()

    if row is None:
        return jsonify(
            error="agent_not_registered"
        ), 404

    metrics = data.get("metrics") or {}

    if not isinstance(metrics, dict):
        return jsonify(
            error="metrics_must_be_object"
        ), 400

    allowed = {
        "cpu_count",
        "cpu_percent",
        "memory_total_bytes",
        "memory_available_bytes",
        "memory_percent",
        "process_count",
        "disk_free_bytes",
        "recommended_capacity",
        "mt5_terminal_processes",
    }

    integer_keys = {
        "cpu_count",
        "memory_total_bytes",
        "memory_available_bytes",
        "process_count",
        "disk_free_bytes",
        "recommended_capacity",
        "mt5_terminal_processes",
    }

    safe = {}

    try:
        for key, value in metrics.items():
            if key not in allowed:
                continue

            number = _metric_number(
                value,
                integer=(key in integer_keys),
            )

            if key in {
                "cpu_percent",
                "memory_percent",
            } and number > 100:
                raise ValueError("invalid_agent_metric")

            if key == "recommended_capacity":
                if number > MAX_CAPACITY:
                    raise ValueError("invalid_agent_metric")

            safe[key] = number

    except ValueError:
        return jsonify(
            error="invalid_agent_metric"
        ), 400

    row.hostname = _safe_text(
        data.get("hostname", ""),
        120,
    )

    row.metrics = safe
    row.status = "ONLINE"
    row.last_seen = utcnow()

    db.session.add(row)

    try:
        db.session.commit()
    except Exception:
        db.session.rollback()
        current_app.logger.exception(
            "Oracle agent heartbeat persistence failed"
        )
        return jsonify(error="heartbeat_failed"), 500

    return jsonify(
        ok=True,
        agent_id=agent_id,
    ), 200


@bp.get("/accounts")
def assigned_accounts():
    agent_id = _normalize_agent_id(
        request.args.get("agent_id", "")
    )

    header_agent_id = _normalize_agent_id(
        request.headers.get("X-Agent-ID", "")
    )

    if not agent_id:
        return jsonify(error="agent_id_required"), 400

    if agent_id != header_agent_id:
        return jsonify(
            error="agent_identity_mismatch"
        ), 403

    agent = (
        Agent.query
        .filter_by(
            agent_id=agent_id,
            status="ONLINE",
        )
        .with_for_update()
        .first()
    )

    if agent is None:
        return jsonify(
            error="agent_not_registered"
        ), 409

    now = utcnow()

    assigned_rows = TradingAccount.query.filter_by(
        agent_id=agent_id
    ).all()

    rows = []
    cleanup_ids = []

    # Deleted accounts remain assigned until fresh broker telemetry
    # proves that the account is connected and flat.
    for account in assigned_rows:
        if account.is_deleted:
            telemetry = AccountTelemetry.query.filter_by(
                account_id=account.id
            ).first()

            if (
                telemetry
                and _telemetry_is_recent(telemetry, now)
                and telemetry.connected_to_broker
                and telemetry.open_positions_count == 0
                and not telemetry.entries_enabled
            ):
                account.agent_id = None
                account.actual_state = "REMOVED"
                cleanup_ids.append(account.id)

                credential = AccountCredential.query.filter_by(
                    account_id=account.id
                ).first()

                if credential:
                    credential.revoked = True
                    credential.version += 1

                account.ea_token_hash = hashlib.sha256(
                    secrets.token_urlsafe(32).encode("utf-8")
                ).hexdigest()

                account.ea_token_ciphertext = None
                account.ea_token_version += 1

                continue

        rows.append(account)

    if cleanup_ids:
        from ..security.audit_service import record_audit

        for removed_id in cleanup_ids:
            record_audit(
                "account.removal.completed",
                None,
                "account",
                removed_id,
                {"agent_id": agent_id},
                None,
            )

    configured_capacity = max(
        1,
        min(
            MAX_CAPACITY,
            int(agent.capacity or 20),
        ),
    )

    metrics = agent.metrics or {}

    has_resource_capacity = (
        "recommended_capacity" in metrics
    )

    resource_capacity = 0

    if has_resource_capacity:
        try:
            resource_capacity = _metric_number(
                metrics["recommended_capacity"],
                integer=True,
            )

            resource_capacity = min(
                MAX_CAPACITY,
                resource_capacity,
            )

        except ValueError:
            resource_capacity = 0

    effective_capacity = (
        min(
            configured_capacity,
            resource_capacity,
        )
        if has_resource_capacity
        else configured_capacity
    )

    available = max(
        0,
        effective_capacity - len(rows),
    )

    pending = []

    if available > 0:
        pending = (
            TradingAccount.query
            .filter(
                TradingAccount.agent_id.is_(None),
                TradingAccount.is_deleted.is_(False),
            )
            .order_by(TradingAccount.id)
            .with_for_update(skip_locked=True)
            .limit(min(10, available))
            .all()
        )

        for account in pending:
            account.agent_id = agent_id

        if pending:
            db.session.flush()

    try:
        db.session.commit()
    except Exception:
        db.session.rollback()
        current_app.logger.exception(
            "Oracle account assignment failed"
        )
        return jsonify(error="account_assignment_failed"), 500

    rows.extend(pending)
    assigned_count = len(rows)

    accounts = []

    for account in rows:
        credential = AccountCredential.query.filter_by(
            account_id=account.id
        ).first()

        telemetry = AccountTelemetry.query.filter_by(
            account_id=account.id
        ).first()

        recent = _telemetry_is_recent(
            telemetry,
            now,
        )

        broker_connected = bool(
            telemetry
            and recent
            and telemetry.connected_to_broker
        )

        accounts.append({
            "id": account.id,
            "login": account.login,
            "server": account.server,
            "broker": account.broker,
            "mode": account.mode,
            "symbol": account.symbol,
            "desired_state": account.desired_state,
            "ea_token_hash": account.ea_token_hash,
            "ea_token_version": account.ea_token_version,
            "credential_version": (
                credential.version
                if credential
                else 0
            ),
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
            "telemetry_recent": recent,
            "broker_connected": broker_connected,
            "entries_enabled": (
                bool(telemetry.entries_enabled)
                if broker_connected
                else None
            ),
            "credential_ready": bool(
                credential
                and not credential.revoked
            ),
            "is_deleted": account.is_deleted,
            "agent_capacity": effective_capacity,
            "agent_assigned_count": assigned_count,
        })

    return jsonify(accounts=accounts), 200


@bp.get("/accounts/<int:account_id>/credentials")
def account_credentials(account_id):
    agent_id = _normalize_agent_id(
        request.headers.get("X-Agent-ID", "")
    )

    requested_agent_id = request.args.get("agent_id")

    if (
        requested_agent_id
        and _normalize_agent_id(requested_agent_id) != agent_id
    ):
        return jsonify(
            error="agent_identity_mismatch"
        ), 403

    account = TradingAccount.query.filter_by(
        id=account_id,
        agent_id=agent_id,
    ).first()

    if account is None:
        return jsonify(
            error="account_not_assigned_to_agent"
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
            # Upgrade legacy unbound ciphertext after authenticated access.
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

    # Never log this secret-bearing response.
    return jsonify(
        account_id=account.id,
        login=account.login,
        server=account.server,
        password=password,
        ea_token=ea_token,
        credential_version=credential.version,
    ), 200
