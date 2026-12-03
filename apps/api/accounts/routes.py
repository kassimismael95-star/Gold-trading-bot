
import hashlib
import json
import re
import secrets

from datetime import datetime, timezone, timedelta

from flask import Blueprint, request, jsonify, current_app
from flask_jwt_extended import jwt_required

from ..extensions import db
from ..models import (
    TradingAccount,
    Command,
    AccountEvent,
    AccountCredential,
    AccountTelemetry,
)
from ..security import current_user, owner_account
from ..licences.service import can_start_new_entries


bp = Blueprint("accounts", __name__, url_prefix="/api/accounts")

SUPPORTED_PLATFORMS = {"MT4", "MT5", "EXNESS_API"}
EA_PLATFORMS = {"MT4", "MT5"}
MAX_CREDENTIAL_LENGTH = 2048


# ============================================================
# GENERAL HELPERS
# ============================================================

def live_trading_allowed():
    return bool(current_app.config.get("ALLOW_LIVE_TRADING", False))


def normalize_platform(value):
    value = str(value or "MT5").strip().upper()

    aliases = {
        "EXNESS": "EXNESS_API",
        "EXNESS API": "EXNESS_API",
        "EXNESS-API": "EXNESS_API",
        "METATRADER 4": "MT4",
        "METATRADER4": "MT4",
        "METATRADER 5": "MT5",
        "METATRADER5": "MT5",
    }

    return aliases.get(value, value)


def validate_label(value):
    value = str(value or "").strip()
    return value if 1 <= len(value) <= 80 else None


def validate_symbol(value):
    value = str(value or "AUTO").strip()

    if not re.fullmatch(r"AUTO|[A-Za-z0-9._-]{1,40}", value):
        return None

    return value


def validate_mode(value):
    value = str(value or "demo").strip().lower()

    if value not in ("demo", "live"):
        return None

    return value


def validate_login(value):
    value = str(value or "").strip()

    if not value or len(value) > 40:
        return None

    if not value.isdigit():
        return None

    return value


def validate_server(value):
    value = str(value or "").strip()

    if not re.fullmatch(r"[A-Za-z0-9 ._-]{1,120}", value):
        return None

    return value


def validate_password(value):
    if not isinstance(value, str):
        return None

    if (
        not value
        or len(value) > 512
        or "\r" in value
        or "\n" in value
    ):
        return None

    return value


def get_encrypted_credential(platform, credential_data, account_id):
    """
    Encrypt credentials using the platform-specific vault.

    MT4/MT5:
        Store the terminal trading password.

    EXNESS_API:
        Store a JSON credential bundle for the dedicated API
        connector. Its exact fields must be validated by that
        connector before it can authenticate.
    """

    from ..security.credential_vault import seal_credential

    serialized = json.dumps(
        credential_data,
        separators=(",", ":"),
        sort_keys=True,
    )

    if not serialized or len(serialized) > MAX_CREDENTIAL_LENGTH:
        raise ValueError("credential_payload_invalid")

    ciphertext = seal_credential(
        serialized,
        platform,
        account_id,
    )

    if not ciphertext:
        raise RuntimeError("credential_encryption_failed")

    return ciphertext


def preflight_encryption(platform, credential_data):
    """
    Test that the configured encryption key is usable before
    creating the account.

    This preflight ciphertext is discarded.
    """

    from ..security.credential_vault import seal_credential

    serialized = json.dumps(
        credential_data,
        separators=(",", ":"),
        sort_keys=True,
    )

    seal_credential(
        serialized,
        platform,
        None,
    )


def create_ea_token():
    token = secrets.token_urlsafe(32)

    return (
        token,
        hashlib.sha256(token.encode()).hexdigest(),
    )


def _fresh_broker_flat(account_id, now=None):
    """Require recent connected telemetry proving no open positions."""

    now = now or datetime.now(timezone.utc)

    telemetry = AccountTelemetry.query.filter_by(
        account_id=account_id
    ).first()

    if telemetry is None or telemetry.updated_at is None:
        return False

    updated = telemetry.updated_at

    if updated.tzinfo is None:
        updated = updated.replace(tzinfo=timezone.utc)

    age = now - updated

    return bool(
        timedelta(0) <= age <= timedelta(seconds=90)
        and telemetry.connected_to_broker
        and telemetry.open_positions_count == 0
        and not telemetry.entries_enabled
    )


def record_account_audit(action, user_id, account_id, details=None):
    from ..security.audit_service import record_audit

    record_audit(
        action,
        user_id,
        "account",
        account_id,
        details or {},
        request.remote_addr,
    )


def encryption_error_response():
    current_app.logger.error(
        "Account credential encryption is unavailable"
    )

    return jsonify(
        error="credential_encryption_not_configured",
        message=(
            "Configure CREDENTIAL_ENCRYPTION_KEY as a URL-safe "
            "base64-encoded 32-byte key in the API environment."
        ),
    ), 503


# ============================================================
# LIST ACCOUNTS
# ============================================================

@bp.get("")
@jwt_required()
def list_accounts():
    user = current_user()

    rows = TradingAccount.query.filter_by(
        owner_id=user.id,
        is_deleted=False,
    ).order_by(
        TradingAccount.id.desc()
    ).all()

    telemetry = {}

    if rows:
        telemetry = {
            item.account_id: item
            for item in AccountTelemetry.query.filter(
                AccountTelemetry.account_id.in_(
                    [account.id for account in rows]
                )
            ).all()
        }

    return jsonify(
        accounts=[
            serialize(account, telemetry.get(account.id))
            for account in rows
        ]
    )


# ============================================================
# CREATE ACCOUNT
# ============================================================

@bp.post("")
@jwt_required()
def create_account():
    """
    Create an account for MT4, MT5 or an eligible Exness API
    integration.

    MT4/MT5:
        label, login, server, password

    EXNESS_API:
        label, api_credentials object

    API credentials are encrypted before database storage.
    Plaintext credentials are never returned.
    """

    user = current_user()
    data = request.get_json(silent=True) or {}

    if not isinstance(data, dict):
        return jsonify(error="invalid_request_body"), 400

    platform = normalize_platform(data.get("platform"))

    if platform not in SUPPORTED_PLATFORMS:
        return jsonify(
            error="unsupported_platform",
            supported=sorted(SUPPORTED_PLATFORMS),
        ), 400

    label = validate_label(data.get("label"))

    if not label:
        return jsonify(error="valid_account_label_required"), 400

    broker = str(data.get("broker", "Exness")).strip()

    if not broker or len(broker) > 80:
        return jsonify(error="valid_broker_required"), 400

    mode = validate_mode(data.get("mode"))

    if mode is None:
        return jsonify(error="mode_must_be_demo_or_live"), 400

    if mode == "live" and not live_trading_allowed():
        return jsonify(error="live_trading_disabled_by_server"), 403

    symbol = validate_symbol(data.get("symbol", "AUTO"))

    if symbol is None:
        return jsonify(error="valid_symbol_required"), 400

    login = None
    server = None
    credential_data = {}
    credential_type = None

    # --------------------------------------------------------
    # MT4 / MT5 credentials
    # --------------------------------------------------------

    if platform in EA_PLATFORMS:
        login = validate_login(data.get("login"))
        server = validate_server(data.get("server"))

        password_key = (
            "mt4_password" if platform == "MT4"
            else "mt5_password"
        )

        password = validate_password(
            data.get(password_key, data.get("password"))
        )

        if not login:
            return jsonify(
                error=f"{platform.lower()}_login_must_be_numeric"
            ), 400

        if not server:
            return jsonify(
                error=f"valid_{platform.lower()}_server_required"
            ), 400

        if not password:
            return jsonify(
                error=f"valid_{platform.lower()}_password_required"
            ), 400

        credential_data = {
            "password": password,
        }

        credential_type = "PASSWORD"

    # --------------------------------------------------------
    # Exness API credentials
    # --------------------------------------------------------

    elif platform == "EXNESS_API":
        if broker.lower() != "exness":
            return jsonify(
                error="exness_api_requires_exness_broker"
            ), 400

        api_credentials = data.get("api_credentials")

        if not isinstance(api_credentials, dict) or not api_credentials:
            return jsonify(
                error="api_credentials_object_required"
            ), 400

        if len(api_credentials) > 20:
            return jsonify(error="too_many_api_credential_fields"), 400

        for key, value in api_credentials.items():
            if (
                not isinstance(key, str)
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,60}", key)
                or not isinstance(value, str)
                or not value
                or len(value) > 512
                or "\r" in value
                or "\n" in value
            ):
                return jsonify(
                    error="invalid_api_credential_field",
                    field=key if isinstance(key, str) else None,
                ), 400

        credential_data = api_credentials
        credential_type = "API_BUNDLE"

        # API accounts may not have a MetaTrader login/server.
        # The dedicated API connector must resolve and validate
        # the actual account identity during connection setup.

    # --------------------------------------------------------
    # Encryption preflight
    # --------------------------------------------------------

    try:
        preflight_encryption(platform, credential_data)

    except Exception:
        return encryption_error_response()

    ea_token = None
    ea_token_hash = None

    if platform in EA_PLATFORMS:
        ea_token, ea_token_hash = create_ea_token()

    # --------------------------------------------------------
    # Save account and encrypted credentials
    # --------------------------------------------------------

    try:
        account = TradingAccount(
            owner_id=user.id,
            label=label,
            broker=broker,
            platform=platform,
            login=login,
            server=server,
            mode=mode,
            symbol=symbol,
            agent_id=None,
            desired_state="STOPPED",
            actual_state="UNKNOWN",
            ea_token_hash=ea_token_hash,
        )

        db.session.add(account)
        db.session.flush()

        encrypted_credentials = get_encrypted_credential(
            platform,
            credential_data,
            account.id,
        )

        if ea_token:
            from ..security.encryption import encrypt_secret

            account.ea_token_ciphertext = encrypt_secret(
                ea_token,
                f"ea-token:{account.id}",
            )

        credential = AccountCredential(
            account_id=account.id,
            password_ciphertext=encrypted_credentials,
            credential_type=credential_type,
        )

        db.session.add(credential)

        record_account_audit(
            "account.created",
            user.id,
            account.id,
            {
                "platform": platform,
                "mode": mode,
                "broker": broker,
            },
        )

        db.session.commit()

        response = {
            "account": serialize(account),
            "credential_saved": True,
        }

        if ea_token:
            response["ea_token"] = ea_token
            response["ea_token_notice"] = (
                "Copy this token into the matching MT4 or MT5 EA. "
                "It is shown only once."
            )

        return jsonify(response), 201

    except Exception:
        db.session.rollback()

        current_app.logger.exception(
            "Trading account creation failed"
        )

        return jsonify(
            error="account_creation_failed",
            message=(
                "The account could not be saved. "
                "Check server logs for the cause. "
                "Credentials were not returned."
            ),
        ), 500


# ============================================================
# GET ONE ACCOUNT
# ============================================================

@bp.get("/<int:account_id>")
@jwt_required()
@owner_account
def get_account(account):
    telemetry = AccountTelemetry.query.filter_by(
        account_id=account.id
    ).first()

    return jsonify(
        account=serialize(account, telemetry)
    ), 200


# ============================================================
# ACCOUNT STATUS
# ============================================================

@bp.get("/<int:account_id>/status")
@jwt_required()
@owner_account
def status(account):
    events = (
        AccountEvent.query
        .filter_by(account_id=account.id)
        .order_by(AccountEvent.id.desc())
        .limit(10)
        .all()
    )

    return jsonify(
        account=serialize(account),
        events=[
            {
                "type": event.event_type,
                "payload": event.payload,
                "at": event.created_at.isoformat(),
            }
            for event in events
        ],
    )


# ============================================================
# REGENERATE EA TOKEN
# ============================================================

@bp.post("/<int:account_id>/ea-token/regenerate")
@jwt_required()
@owner_account
def regenerate_ea_token(account):
    platform = normalize_platform(account.platform)

    if platform not in EA_PLATFORMS:
        return jsonify(
            error="ea_token_not_used_by_this_platform"
        ), 409

    if account.agent_id and (
        account.desired_state != "STOPPED"
        or not _fresh_broker_flat(account.id)
    ):
        return jsonify(
            error=(
                "stop_entries_and_wait_for_fresh_flat_telemetry_"
                "before_token_rotation"
            ),
            existing_positions_remain_managed=True,
        ), 409

    ea_token, token_hash = create_ea_token()

    try:
        from ..security.encryption import encrypt_secret

        account.ea_token_hash = token_hash

        account.ea_token_ciphertext = encrypt_secret(
            ea_token,
            f"ea-token:{account.id}",
        )

        account.ea_token_version = (
            account.ea_token_version or 0
        ) + 1

        account.desired_state = "STOPPED"

        record_account_audit(
            "account.ea_token.rotated",
            current_user().id,
            account.id,
            {"platform": platform},
        )

        db.session.commit()

        return jsonify(
            ea_token=ea_token,
            notice=(
                "The previous token is invalid. "
                "Copy the new token into the matching EA."
            ),
        ), 200

    except Exception:
        db.session.rollback()

        current_app.logger.exception(
            "EA token rotation failed"
        )

        return jsonify(error="ea_token_rotation_failed"), 500


# ============================================================
# ACCOUNT COMMANDS
# ============================================================

@bp.post("/<int:account_id>/commands")
@jwt_required()
@owner_account
def command(account):
    data = request.get_json(silent=True) or {}

    if not isinstance(data, dict):
        return jsonify(error="invalid_request_body"), 400

    name = str(data.get("command", "")).strip().upper()

    supported_commands = {
        "START",
        "STOP",
        "CLOSE_ALL",
        "SETTINGS",
        "EMERGENCY_STOP",
        "EMERGENCY_RESET",
    }

    if name not in supported_commands:
        return jsonify(error="unsupported_command"), 400

    if account.is_deleted:
        return jsonify(error="account_is_being_removed"), 409

    payload = data.get("payload") or {}

    if not isinstance(payload, dict):
        return jsonify(error="command_payload_must_be_object"), 400

    if name == "START":
        if account.mode == "live" and not live_trading_allowed():
            return jsonify(error="live_trading_disabled_by_server"), 403

        if not can_start_new_entries(account.owner_id):
            return jsonify(
                error="active_licence_or_subscription_required"
            ), 403

        credential = AccountCredential.query.filter_by(
            account_id=account.id,
            revoked=False,
        ).first()

        if not credential:
            return jsonify(
                error="active_account_credentials_required"
            ), 409

    if name == "EMERGENCY_RESET":
        pending_close = Command.query.filter(
            Command.account_id == account.id,
            Command.command == "CLOSE_ALL",
            Command.status.in_(("PENDING", "CLAIMED")),
        ).first()

        if pending_close:
            return jsonify(
                error="close_all_command_still_pending"
            ), 409

        account.desired_state = "STOPPED"

    if name == "SETTINGS":
        allowed = {
            "max_positions",
            "one_entry_per_m1_bar",
        }

        unsupported = set(payload.keys()) - allowed

        if unsupported:
            return jsonify(
                error="unsupported_setting_for_current_ea",
                keys=sorted(unsupported),
                supported=sorted(allowed),
            ), 400

        current = {
            "max_positions": 0,
            "one_entry_per_m1_bar": False,
        }

        previous = account.risk_settings or {}

        if isinstance(previous, dict):
            for key in current:
                if key in previous:
                    current[key] = previous[key]

        if "max_positions" in payload:
            value = payload["max_positions"]

            if isinstance(value, bool):
                return jsonify(
                    error="integer_setting_required",
                    key="max_positions",
                ), 400

            try:
                number = float(value)
            except (TypeError, ValueError):
                return jsonify(
                    error="invalid_setting_value",
                    key="max_positions",
                ), 400

            if not number.is_integer() or number < 0 or number > 18:
                return jsonify(
                    error="setting_out_of_range",
                    key="max_positions",
                    min=0,
                    max=18,
                ), 400

            current["max_positions"] = int(number)

        if "one_entry_per_m1_bar" in payload:
            value = payload["one_entry_per_m1_bar"]

            if not isinstance(value, bool):
                return jsonify(
                    error="boolean_setting_required",
                    key="one_entry_per_m1_bar",
                ), 400

            current["one_entry_per_m1_bar"] = value

        account.risk_settings = current
        payload = current

    if name == "START":
        account.desired_state = "RUNNING"

    elif name in (
        "STOP",
        "CLOSE_ALL",
        "EMERGENCY_STOP",
        "EMERGENCY_RESET",
    ):
        account.desired_state = "STOPPED"

    if name == "EMERGENCY_STOP":
        payload = {
            **payload,
            "policy": "STOP_NEW_ENTRIES_MANAGE_EXISTING",
        }

    row = Command(
        account_id=account.id,
        command=name,
        payload=payload,
    )

    db.session.add(row)

    record_account_audit(
        "account.command.queued",
        current_user().id,
        account.id,
        {"command": name},
    )

    db.session.commit()

    return jsonify(
        command_id=row.id,
        status=row.status,
        desired_state=account.desired_state,
    ), 202


# ============================================================
# UPDATE CREDENTIALS
# ============================================================

@bp.put("/<int:account_id>/credentials")
@jwt_required()
@owner_account
def update_credentials(account):
    platform = normalize_platform(account.platform)
    data = request.get_json(silent=True) or {}

    if not isinstance(data, dict):
        return jsonify(error="invalid_request_body"), 400

    if platform in EA_PLATFORMS:
        password_key = (
            "mt4_password" if platform == "MT4"
            else "mt5_password"
        )

        password = validate_password(
            data.get(password_key, data.get("password"))
        )

        if not password:
            return jsonify(
                error=f"valid_{platform.lower()}_password_required"
            ), 400

        credential_data = {"password": password}
        credential_type = "PASSWORD"

    elif platform == "EXNESS_API":
        api_credentials = data.get("api_credentials")

        if not isinstance(api_credentials, dict) or not api_credentials:
            return jsonify(
                error="api_credentials_object_required"
            ), 400

        if len(api_credentials) > 20:
            return jsonify(error="too_many_api_credential_fields"), 400

        for key, value in api_credentials.items():
            if (
                not isinstance(key, str)
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,60}", key)
                or not isinstance(value, str)
                or not value
                or len(value) > 512
                or "\r" in value
                or "\n" in value
            ):
                return jsonify(
                    error="invalid_api_credential_field"
                ), 400

        credential_data = api_credentials
        credential_type = "API_BUNDLE"

    else:
        return jsonify(error="unsupported_platform"), 400

    try:
        preflight_encryption(platform, credential_data)

    except Exception:
        return encryption_error_response()

    try:
        row = AccountCredential.query.filter_by(
            account_id=account.id
        ).first()

        ciphertext = get_encrypted_credential(
            platform,
            credential_data,
            account.id,
        )

        if row is None:
            row = AccountCredential(
                account_id=account.id,
                password_ciphertext=ciphertext,
                credential_type=credential_type,
            )
        else:
            row.password_ciphertext = ciphertext
            row.credential_type = credential_type
            row.version += 1
            row.revoked = False

        account.desired_state = "STOPPED"

        db.session.add(row)

        record_account_audit(
            "account.credentials.updated",
            current_user().id,
            account.id,
            {
                "platform": platform,
                "credential_version": row.version,
            },
        )

        db.session.commit()

        return jsonify(
            ok=True,
            credential_version=row.version,
        )

    except Exception:
        db.session.rollback()

        current_app.logger.exception(
            "Account credential update failed"
        )

        return jsonify(
            error="credential_update_failed"
        ), 500


# ============================================================
# REVOKE CREDENTIALS
# ============================================================

@bp.delete("/<int:account_id>/credentials")
@jwt_required()
@owner_account
def revoke_credentials(account):
    row = AccountCredential.query.filter_by(
        account_id=account.id
    ).first()

    if row:
        row.revoked = True
        row.version += 1
        account.desired_state = "STOPPED"

        record_account_audit(
            "account.credentials.revoked",
            current_user().id,
            account.id,
            {},
        )

        db.session.commit()

    return jsonify(
        ok=True,
        revoked=True,
    )


# ============================================================
# DELETE ACCOUNT
# ============================================================

@bp.delete("/<int:account_id>")
@jwt_required()
def delete_account(account_id):
    user = current_user()

    account = TradingAccount.query.filter_by(
        id=account_id,
        owner_id=user.id,
    ).with_for_update().first()

    if not account:
        return jsonify(error="account_not_found"), 404

    if account.is_deleted:
        return jsonify(
            ok=True,
            removal_pending=bool(account.agent_id),
            status=(
                "REMOVING"
                if account.agent_id
                else "REMOVED"
            ),
        ), 200

    if account.agent_id:
        from ..models import Agent

        Agent.query.filter_by(
            agent_id=account.agent_id
        ).with_for_update().first()

    telemetry = AccountTelemetry.query.filter_by(
        account_id=account.id
    ).first()

    recent = False

    if telemetry and telemetry.updated_at:
        updated = telemetry.updated_at

        if updated.tzinfo is None:
            updated = updated.replace(tzinfo=timezone.utc)

        age = datetime.now(timezone.utc) - updated

        recent = (
            timedelta(0) <= age <= timedelta(seconds=90)
        )

    can_detach = (
        account.agent_id is None
        or (
            telemetry is not None
            and recent
            and telemetry.connected_to_broker
            and telemetry.open_positions_count == 0
            and not telemetry.entries_enabled
        )
    )

    account.is_deleted = True
    account.desired_state = "STOPPED"

    if can_detach:
        account.agent_id = None
        account.actual_state = "REMOVED"

        credential = AccountCredential.query.filter_by(
            account_id=account.id
        ).first()

        if credential:
            credential.revoked = True
            credential.version += 1

        account.ea_token_hash = None
        account.ea_token_ciphertext = None
        account.ea_token_version = (
            account.ea_token_version or 0
        ) + 1

    record_account_audit(
        "account.removal.requested",
        user.id,
        account.id,
        {
            "detached": bool(can_detach),
            "open_positions": (
                telemetry.open_positions_count
                if telemetry
                else None
            ),
        },
    )

    if can_detach:
        record_account_audit(
            "account.removal.completed",
            user.id,
            account.id,
            {},
        )

    db.session.commit()

    return jsonify(
        ok=True,
        removal_pending=bool(account.agent_id),
        status=(
            "REMOVING"
            if account.agent_id
            else "REMOVED"
        ),
        open_positions=(
            telemetry.open_positions_count
            if telemetry
            else None
        ),
    ), 202


# ============================================================
# ACCOUNT SERIALIZATION
# ============================================================

def serialize(account, telemetry=None):
    platform = normalize_platform(
        getattr(account, "platform", "MT5")
    )

    actual = (
        "REMOVED"
        if account.is_deleted and account.agent_id is None
        else account.actual_state
    )

    if (
        account.last_seen
        and not (
            account.is_deleted
            and account.agent_id is None
        )
    ):
        seen = account.last_seen

        if seen.tzinfo is None:
            seen = seen.replace(tzinfo=timezone.utc)

        if (
            datetime.now(timezone.utc) - seen
            > timedelta(seconds=90)
        ):
            actual = "STALE"

    live = None

    if telemetry:
        live = {
            "balance": str(telemetry.balance),
            "equity": str(telemetry.equity),
            "free_margin": str(telemetry.free_margin),
            "floating_pnl": str(telemetry.floating_pnl),
            "open_positions_count": telemetry.open_positions_count,
            "active_symbol": telemetry.active_symbol,
            "entries_enabled": telemetry.entries_enabled,
            "connected_to_broker": telemetry.connected_to_broker,
            "updated_at": (
                telemetry.updated_at.isoformat()
                if telemetry.updated_at
                else None
            ),
        }

    return {
        "id": account.id,
        "label": account.label,
        "platform": platform,
        "broker": account.broker,
        "login": account.login,
        "server": account.server,
        "mode": account.mode,
        "symbol": account.symbol,
        "desired_state": account.desired_state,
        "actual_state": actual,
        "worker_id": account.agent_id,
        "agent_id": account.agent_id,
        "is_deleted": account.is_deleted,
        "risk_settings": account.risk_settings or {},
        "telemetry": live,
        "last_seen": (
            account.last_seen.isoformat()
            if account.last_seen
            else None
        ),
    }
