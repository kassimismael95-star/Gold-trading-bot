
"""
Gold Scalper AI - Cloud Execution API
File: apps/api/cloud_execution/routes.py

Purpose:
- Provision one Google Cloud Windows machine per Exness MT4/MT5 account.
- Keep machine records linked to the correct customer account.
- Report machine status.
- Request safe machine deletion.
- Never return broker passwords through customer-facing endpoints.

IMPORTANT:
The Windows guest agent still needs a separate secure enrollment and
credential-delivery implementation. Provisioning a VM does NOT mean the
Exness terminal is logged in or that the EA is running.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Any

from flask import Blueprint, current_app, jsonify, request
from flask_jwt_extended import jwt_required
from sqlalchemy.exc import IntegrityError

from ..extensions import db
from ..models import TradingAccount, AccountCredential
from ..security import current_user, owner_account
from ..licences.service import can_start_new_entries


logger = logging.getLogger(__name__)

bp = Blueprint(
    "cloud_execution",
    __name__,
    url_prefix="/api/cloud-execution",
)

SUPPORTED_PLATFORMS = {"MT4", "MT5"}
SUPPORTED_BROKERS = {"EXNESS", "EXNESS.COM"}

ACCOUNT_ID_PATTERN = re.compile(r"^[1-9][0-9]{0,17}$")


# ============================================================
# DATABASE MODEL
# ============================================================

class CloudExecutionMachine(db.Model):
    """
    One managed Google Cloud machine per TradingAccount.

    Add this table through a database migration before deploying
    this route to production. Do not rely on create_all() to update
    an existing production database.
    """

    __tablename__ = "cloud_execution_machines"

    id = db.Column(db.Integer, primary_key=True)

    account_id = db.Column(
        db.Integer,
        db.ForeignKey("trading_accounts.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True,
    )

    provider = db.Column(
        db.String(30),
        nullable=False,
        default="GOOGLE_CLOUD",
    )

    platform = db.Column(
        db.String(10),
        nullable=False,
    )

    instance_name = db.Column(
        db.String(120),
        nullable=True,
        unique=True,
    )

    project_id = db.Column(
        db.String(150),
        nullable=True,
    )

    zone = db.Column(
        db.String(100),
        nullable=True,
    )

    machine_type = db.Column(
        db.String(100),
        nullable=True,
    )

    status = db.Column(
        db.String(30),
        nullable=False,
        default="PENDING",
        index=True,
    )

    terminal_status = db.Column(
        db.String(30),
        nullable=False,
        default="NOT_INSTALLED",
    )

    broker_status = db.Column(
        db.String(30),
        nullable=False,
        default="NOT_CONNECTED",
    )

    last_error = db.Column(
        db.Text,
        nullable=True,
    )

    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )

    updated_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    last_heartbeat = db.Column(
        db.DateTime(timezone=True),
        nullable=True,
    )

    def to_public_dict(self):
        """
        Safe customer-facing representation.
        Never include credentials, tokens, passwords or secrets.
        """
        return {
            "id": self.id,
            "account_id": self.account_id,
            "provider": self.provider,
            "platform": self.platform,
            "instance_name": self.instance_name,
            "zone": self.zone,
            "machine_type": self.machine_type,
            "status": self.status,
            "terminal_status": self.terminal_status,
            "broker_status": self.broker_status,
            "last_error": self.last_error,
            "created_at": (
                self.created_at.isoformat()
                if self.created_at else None
            ),
            "updated_at": (
                self.updated_at.isoformat()
                if self.updated_at else None
            ),
            "last_heartbeat": (
                self.last_heartbeat.isoformat()
                if self.last_heartbeat else None
            ),
        }


# ============================================================
# GENERAL HELPERS
# ============================================================

def utc_now():
    return datetime.now(timezone.utc)


def error_response(message, status_code):
    return jsonify({
        "ok": False,
        "error": message,
    }), status_code


def normalize_platform(value):
    platform = str(value or "").strip().upper()

    aliases = {
        "METATRADER4": "MT4",
        "META TRADER 4": "MT4",
        "METATRADER5": "MT5",
        "META TRADER 5": "MT5",
    }

    platform = aliases.get(platform, platform)

    if platform not in SUPPORTED_PLATFORMS:
        raise ValueError("platform_must_be_MT4_or_MT5")

    return platform


def validate_exness_account(account):
    """
    Validate the selected account before provisioning.

    This application supports Exness MT4 and Exness MT5 terminals.
    It does not treat an MT4 account as an MT5 account.
    """

    platform = normalize_platform(account.platform)

    broker = str(account.broker or "").strip().upper()

    if broker not in SUPPORTED_BROKERS:
        raise ValueError("only_exness_accounts_are_supported")

    if not account.login or not str(account.login).isdigit():
        raise ValueError("valid_exness_login_required")

    if not account.server:
        raise ValueError("exact_exness_server_required")

    if account.is_deleted:
        raise ValueError("account_is_deleted")

    return platform


def get_active_credential(account_id):
    credential = AccountCredential.query.filter_by(
        account_id=account_id
    ).first()

    if credential is None:
        return None

    if getattr(credential, "revoked", False):
        return None

    if not getattr(credential, "password_ciphertext", None):
        return None

    return credential


def get_execution_manager():
    """
    Prefer an application-injected manager.

    The application factory should eventually initialize:
        app.extensions["cloud_execution_manager"]

    Fallback import expects the folder to be named:
        services/cloud_execution/worker.py

    Python package names cannot contain a hyphen. If your current
    folder is services/cloud-execution, rename it to
    services/cloud_execution before using this import.
    """

    manager = current_app.extensions.get(
        "cloud_execution_manager"
    )

    if manager is not None:
        return manager

    try:
        from services.cloud_execution.worker import (
            GoogleCloudExecutionManager,
        )

        manager = GoogleCloudExecutionManager()

        current_app.extensions[
            "cloud_execution_manager"
        ] = manager

        return manager

    except Exception:
        logger.exception(
            "Google Cloud execution manager could not be loaded"
        )
        raise RuntimeError(
            "cloud_execution_manager_not_configured"
        )


def extract_instance_value(instance, key, default=None):
    if isinstance(instance, dict):
        return instance.get(key, default)

    return getattr(instance, key, default)


def ensure_machine_record(account, platform):
    machine = CloudExecutionMachine.query.filter_by(
        account_id=account.id
    ).first()

    if machine is None:
        machine = CloudExecutionMachine(
            account_id=account.id,
            platform=platform,
            provider="GOOGLE_CLOUD",
            status="PENDING",
        )

        db.session.add(machine)
        db.session.flush()

    return machine


def audit_event(event_name, account, details=None):
    """
    Audit failures must not expose credentials.
    """

    try:
        from ..security.audit_service import record_audit

        user = current_user()

        record_audit(
            event_name,
            user.id,
            "account",
            account.id,
            details or {},
            request.remote_addr,
        )

    except Exception:
        logger.exception(
            "Could not write cloud execution audit event"
        )


# ============================================================
# PROVISION ACCOUNT MACHINE
# ============================================================

@bp.post("/accounts/<int:account_id>/provision")
@jwt_required()
@owner_account
def provision_account(account):
    """
    Provision a dedicated Google Cloud Windows VM for one account.

    The customer must already have registered the Exness account.
    The account's encrypted credential must exist.

    This endpoint does not return the trading password.
    """

    if not can_start_new_entries(account.owner_id):
        return error_response(
            "active_licence_or_subscription_required",
            403,
        )

    try:
        platform = validate_exness_account(account)
    except ValueError as exc:
        return error_response(str(exc), 400)

    credential = get_active_credential(account.id)

    if credential is None:
        return error_response(
            "active_encrypted_exness_credential_required",
            400,
        )

    existing = CloudExecutionMachine.query.filter_by(
        account_id=account.id
    ).first()

    if existing and existing.status in {
        "PROVISIONING",
        "RUNNING",
        "STOPPING",
    }:
        return jsonify({
            "ok": True,
            "message": "machine_already_exists",
            "machine": existing.to_public_dict(),
        }), 200

    try:
        manager = get_execution_manager()

        from services.cloud_execution.worker import (
            ExecutionMachineConfig,
        )

        config = ExecutionMachineConfig(
            account_id=str(account.id),
            platform=platform,
        )

        machine = ensure_machine_record(
            account,
            platform,
        )

        machine.platform = platform
        machine.status = "PROVISIONING"
        machine.last_error = None

        # Do not commit a fake RUNNING status.
        db.session.commit()

        # The manager creates the Windows VM.
        # It does not, by itself, prove terminal login or EA readiness.
        instance = manager.provision_account(config)

        instance_name = extract_instance_value(
            instance,
            "name",
        )

        instance_zone = extract_instance_value(
            instance,
            "zone",
        )

        instance_status = extract_instance_value(
            instance,
            "status",
            "PROVISIONING",
        )

        machine.instance_name = (
            str(instance_name)[:120]
            if instance_name else None
        )

        machine.zone = (
            str(instance_zone)
            if instance_zone else None
        )

        machine.status = (
            str(instance_status).upper()
            if instance_status else "PROVISIONING"
        )

        machine.terminal_status = "NOT_INSTALLED"
        machine.broker_status = "NOT_CONNECTED"

        machine.updated_at = utc_now()

        audit_event(
            "cloud_execution.machine.provision_requested",
            account,
            {
                "platform": platform,
                "provider": "GOOGLE_CLOUD",
            },
        )

        db.session.commit()

        return jsonify({
            "ok": True,
            "message": "cloud_machine_provisioning_started",
            "notice": (
                "The Windows machine is being provisioned. "
                "Exness terminal installation, broker login and "
                "EA verification are separate required steps."
            ),
            "machine": machine.to_public_dict(),
        }), 202

    except Exception as exc:
        db.session.rollback()

        logger.exception(
            "Cloud machine provisioning failed for account %s",
            account.id,
        )

        machine = CloudExecutionMachine.query.filter_by(
            account_id=account.id
        ).first()

        if machine:
            machine.status = "ERROR"
            machine.last_error = (
                "Cloud provisioning failed. Check server logs."
            )
            machine.updated_at = utc_now()

            try:
                db.session.commit()
            except Exception:
                db.session.rollback()

        # Do not return raw provider errors to customers.
        return error_response(
            "cloud_machine_provisioning_failed",
            502,
        )


# ============================================================
# MACHINE STATUS
# ============================================================

@bp.get("/accounts/<int:account_id>/status")
@jwt_required()
@owner_account
def account_machine_status(account):
    machine = CloudExecutionMachine.query.filter_by(
        account_id=account.id
    ).first()

    if machine is None:
        return jsonify({
            "ok": True,
            "provisioned": False,
            "status": "NOT_PROVISIONED",
            "account_id": account.id,
            "platform": account.platform,
        }), 200

    return jsonify({
        "ok": True,
        "provisioned": True,
        "machine": machine.to_public_dict(),
    }), 200


# ============================================================
# REFRESH PROVIDER STATUS
# ============================================================

@bp.post("/accounts/<int:account_id>/refresh-status")
@jwt_required()
@owner_account
def refresh_machine_status(account):
    machine = CloudExecutionMachine.query.filter_by(
        account_id=account.id
    ).first()

    if machine is None:
        return error_response(
            "cloud_machine_not_found",
            404,
        )

    try:
        manager = get_execution_manager()

        provider_status = manager.get_status(
            str(account.id)
        )

        if isinstance(provider_status, dict):
            status = provider_status.get("status")
        else:
            status = getattr(
                provider_status,
                "status",
                None,
            )

        if status:
            machine.status = str(status).upper()

        machine.updated_at = utc_now()

        db.session.commit()

        return jsonify({
            "ok": True,
            "machine": machine.to_public_dict(),
        }), 200

    except Exception:
        db.session.rollback()

        logger.exception(
            "Could not refresh cloud status for account %s",
            account.id,
        )

        return error_response(
            "cloud_status_refresh_failed",
            502,
        )


# ============================================================
# REQUEST MACHINE DELETION
# ============================================================

@bp.delete("/accounts/<int:account_id>/machine")
@jwt_required()
@owner_account
def delete_account_machine(account):
    """
    Requests deletion of the dedicated VM.

    A machine must not be deleted while the account has open
    positions or while the broker connection is required to
    manage existing positions.

    This endpoint deliberately requires an explicit confirmation.
    """

    data = request.get_json(silent=True) or {}

    if data.get("confirm") is not True:
        return error_response(
            "explicit_confirmation_required",
            400,
        )

    machine = CloudExecutionMachine.query.filter_by(
        account_id=account.id
    ).first()

    if machine is None:
        return jsonify({
            "ok": True,
            "message": "no_cloud_machine_exists",
        }), 200

    if account.agent_id is not None:
        return error_response(
            "account_is_still_assigned_to_an_execution_worker",
            409,
        )

    # Do not delete the only machine managing open positions.
    from ..models import AccountTelemetry

    telemetry = AccountTelemetry.query.filter_by(
        account_id=account.id
    ).first()

    if telemetry is None:
        return error_response(
            "recent_flat_account_telemetry_required_before_machine_deletion",
            409,
        )

    if telemetry.open_positions_count != 0:
        return error_response(
            "open_positions_must_be_closed_before_machine_deletion",
            409,
        )

    if not telemetry.connected_to_broker:
        return error_response(
            "broker_connection_must_be_verified_before_machine_deletion",
            409,
        )

    try:
        manager = get_execution_manager()

        machine.status = "STOPPING"
        machine.updated_at = utc_now()
        db.session.commit()

        manager.delete_account_machine(
            str(account.id),
            confirm=True,
        )

        machine.status = "DELETION_REQUESTED"
        machine.terminal_status = "STOPPED"
        machine.broker_status = "DISCONNECTED"
        machine.updated_at = utc_now()

        audit_event(
            "cloud_execution.machine.deletion_requested",
            account,
            {
                "provider": "GOOGLE_CLOUD",
            },
        )

        db.session.commit()

        return jsonify({
            "ok": True,
            "message": "machine_deletion_requested",
            "machine": machine.to_public_dict(),
        }), 202

    except Exception:
        db.session.rollback()

        logger.exception(
            "Machine deletion failed for account %s",
            account.id,
        )

        return error_response(
            "cloud_machine_deletion_failed",
            502,
        )


# ============================================================
# ADMIN / HEALTH ENDPOINT
# ============================================================

@bp.get("/health")
def cloud_execution_health():
    """
    Does not expose cloud credentials or project secrets.
    """

    configured = (
        "cloud_execution_manager"
        in current_app.extensions
    )

    return jsonify({
        "service": "gold-scalper-cloud-execution",
        "status": "online",
        "manager_initialized": configured,
        "supported_broker": "Exness",
        "supported_platforms": ["MT4", "MT5"],
        "one_machine_per_account": True,
    }), 200
