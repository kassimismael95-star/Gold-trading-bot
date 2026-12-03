
"""Gold Scalper AI — security and authorization services."""

import hashlib
import hmac
from functools import wraps

from flask import g, jsonify, request
from flask_jwt_extended import get_jwt_identity


# =========================================================
# AUTHENTICATED USER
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
# ACCOUNT OWNERSHIP
# =========================================================

def owner_account(view_function):
    """Authorize the account owner or an administrator."""

    @wraps(view_function)
    def decorated_function(*args, **kwargs):
        from ..extensions import db
        from ..models import TradingAccount
        from .permission_service import require_owner_or_admin

        account_id = kwargs.pop("account_id", None)

        if account_id is None:
            account_id = (request.view_args or {}).get(
                "account_id"
            )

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

        if account_id <= 0:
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
# EXECUTION WORKER AUTHENTICATION
# =========================================================

def _get_worker_credentials():
    """Read current worker headers with legacy header support."""

    worker_id = (
        request.headers.get("X-Worker-ID")
        or request.headers.get("X-Agent-ID")
        or ""
    ).strip()

    supplied_secret = (
        request.headers.get("X-Worker-Secret")
        or request.headers.get("X-Agent-Secret")
        or ""
    )

    if (
        not worker_id
        or len(worker_id) > 80
        or not supplied_secret
        or len(supplied_secret) > 4096
    ):
        return None, None

    return worker_id, supplied_secret


def _authenticate_worker():
    """Authenticate a registered persistent execution worker."""

    from ..models import Agent

    worker_id, supplied_secret = _get_worker_credentials()

    if worker_id is None:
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
        str(worker.secret_hash),
    ):
        return None, (
            jsonify(error="worker_unauthorized"),
            401,
        )

    return worker, None


def worker_required(view_function):
    """Require an authenticated registered execution worker."""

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
# LEGACY ROUTE COMPATIBILITY
# =========================================================

def agent_required(view_function):
    """
    Preserve existing imports while using worker authentication.

    New routes should use worker_required.
    """

    return worker_required(view_function)
