
"""Authentication and authorization helpers for Gold Scalper AI."""

import hashlib
import hmac
from functools import wraps

from flask import g, jsonify, request
from flask_jwt_extended import (
    verify_jwt_in_request,
    get_jwt_identity,
)


# =========================================================
# User authentication
# =========================================================

def current_user():
    """Return the authenticated user associated with the current JWT."""

    from .models import User

    verify_jwt_in_request()

    identity = get_jwt_identity()

    if identity is None:
        return None

    try:
        user_id = int(identity)
    except (TypeError, ValueError):
        return None

    return User.query.filter_by(id=user_id).first()


# =========================================================
# Account authorization
# =========================================================

def owner_account(fn):
    """
    Load an account and authorize its owner or an administrator.

    The wrapped route receives the authorized account as its first
    argument, preserving the existing route convention.
    """

    @wraps(fn)
    def wrapper(account_id=None, *args, **kwargs):
        from .models import TradingAccount

        if account_id is None:
            account_id = (request.view_args or {}).get("account_id")

        if account_id is None:
            return jsonify(error="account_id_required"), 400

        try:
            account_id = int(account_id)
        except (TypeError, ValueError):
            return jsonify(error="invalid_account_id"), 400

        user = current_user()

        if user is None:
            return jsonify(error="authentication_required"), 401

        account = TradingAccount.query.filter_by(
            id=account_id
        ).first()

        if account is None:
            return jsonify(error="account_not_found"), 404

        is_admin = str(user.role).lower() == "admin"
        is_owner = account.owner_id == user.id

        if not (is_admin or is_owner):
            return jsonify(error="account_access_denied"), 403

        return fn(account, *args, **kwargs)

    return wrapper


# =========================================================
# Execution-worker authentication
# =========================================================

def _worker_credentials():
    """Read new worker headers, with legacy agent-header support."""

    worker_id = (
        request.headers.get("X-Worker-ID")
        or request.headers.get("X-Agent-ID")
        or ""
    ).strip()[:80]

    supplied_secret = (
        request.headers.get("X-Worker-Secret")
        or request.headers.get("X-Agent-Secret")
        or ""
    )

    return worker_id, supplied_secret


def _authenticate_worker():
    """Validate a worker's registered secret."""

    from .models import Agent

    worker_id, supplied_secret = _worker_credentials()

    if not worker_id or not supplied_secret:
        return None

    worker = Agent.query.filter_by(
        agent_id=worker_id
    ).first()

    if worker is None or not worker.secret_hash:
        return None

    candidate = hashlib.sha256(
        supplied_secret.encode("utf-8")
    ).hexdigest()

    if not hmac.compare_digest(
        candidate,
        worker.secret_hash,
    ):
        return None

    return worker


def worker_required(fn):
    """Require an authenticated persistent execution worker."""

    @wraps(fn)
    def wrapper(*args, **kwargs):
        worker = _authenticate_worker()

        if worker is None:
            return jsonify(error="worker_unauthorized"), 401

        g.execution_worker = worker

        return fn(*args, **kwargs)

    return wrapper


# =========================================================
# Legacy compatibility
# =========================================================

def agent_required(fn):
    """Compatibility alias for existing agent route imports."""
    return worker_required(fn)
