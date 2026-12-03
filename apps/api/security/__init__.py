
"""Security services for credentials, tokens and authorization.

Provides:
- JWT user lookup
- Trading-account ownership authorization
- Persistent execution-worker authentication

Legacy agent authentication remains available temporarily for compatibility.
"""

import hashlib
import hmac
from functools import wraps

from flask import g, jsonify, request
from flask_jwt_extended import get_jwt_identity


# =========================================================
# Authenticated user
# =========================================================

def current_user():
    """Return the user associated with the current JWT."""

    from ..extensions import db
    from ..models import User

    identity = get_jwt_identity()

    if identity is None:
        return None

    try:
        user_id = int(identity)
    except (TypeError, ValueError):
        return None

    return db.session.get(User, user_id)


# =========================================================
# Account ownership authorization
# =========================================================

def owner_account(view_function):
    """
    Load an account and authorize its owner or an administrator.

    The decorated route receives the authorized account as its first
    argument instead of receiving account_id.
    """

    @wraps(view_function)
    def decorated_function(*args, **kwargs):
        from ..extensions import db
        from ..models import TradingAccount
        from .permission_service import require_owner_or_admin

        account_id = kwargs.pop("account_id", None)

        if account_id is None:
            account_id = (request.view_args or {}).get("account_id")

        if account_id is None and args:
            account_id, *args = args

        if account_id is None:
            return jsonify(
                error="account_id_required"
            ), 400

        try:
            account_id = int(account_id)
        except (TypeError, ValueError):
            return jsonify(
                error="invalid_account_id"
            ), 400

        account = db.session.get(
            TradingAccount,
            account_id,
        )

        if account is None:
            return jsonify(
                error="account_not_found"
            ), 404

        user = current_user()

        if user is None:
            return jsonify(
                error="authentication_required"
            ), 401

        if not require_owner_or_admin(user, account):
            return jsonify(
                error="account_access_denied"
            ), 403

        return view_function(
            account,
            *args,
            **kwargs,
        )

    return decorated_function


# =========================================================
# Execution-worker authentication
# =========================================================

def _get_worker_credentials():
    """
    Read worker credentials.

    New header format:
        X-Worker-ID
        X-Worker-Secret

    Legacy compatibility:
        X-Agent-ID
        X-Agent-Secret
    """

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
    """
    Authenticate a registered persistent execution worker.

    Returns:
        (worker, None) on success
        (None, response) on failure
    """

    from ..models import Agent

    worker_id, supplied_secret = _get_worker_credentials()

    if not worker_id or not supplied_secret:
        return None, (
            jsonify(error="worker_unauthorized"),
            401,
        )

    worker = Agent.query.filter_by(
        agent_id=worker_id
    ).first()

    if worker is None or not worker.secret_hash:
        return None, (
            jsonify(error="worker_unauthorized"),
            401,
        )

    candidate_hash = hashlib.sha256(
        supplied_secret.encode("utf-8")
    ).hexdigest()

    if not hmac.compare_digest(
        candidate_hash,
        worker.secret_hash,
    ):
        return None, (
            jsonify(error="worker_unauthorized"),
            401,
        )

    return worker, None


def worker_required(view_function):
    """
    Require a valid registered execution-worker credential.

    The authenticated worker is stored in Flask's request-local `g`
    object so existing route signatures do not need to change.
    """

    @wraps(view_function)
    def decorated_function(*args, **kwargs):
        worker, error_response = _authenticate_worker()

        if error_response is not None:
            return error_response

        g.execution_worker = worker

        return view_function(
            *args,
            **kwargs,
        )

    return decorated_function


# =========================================================
# Legacy compatibility
# =========================================================

def agent_required(view_function):
    """
    Backwards-compatible alias for existing agent route imports.

    New code should use worker_required.
    """

    return worker_required(view_function)
