
"""Safe audit logging for privileged and security-sensitive actions."""

import math

from ..extensions import db
from ..models import AuditLog


SENSITIVE_KEYS = {
    "password",
    "mt5_password",
    "trading_password",
    "password_ciphertext",
    "password_hash",
    "secret",
    "secret_hash",
    "worker_secret",
    "worker_secret_hash",
    "webhook_secret",
    "client_secret",
    "token",
    "access_token",
    "refresh_token",
    "ea_token",
    "ea_token_hash",
    "ea_token_ciphertext",
    "authorization",
    "api_key",
    "private_key",
    "credential",
    "credentials",
    "license_key",
    "licence_key",
}

MAX_DEPTH = 5
MAX_ITEMS = 100
MAX_STRING_LENGTH = 1000
MAX_KEY_LENGTH = 80


def _safe_key(value):
    """Normalize a key so common naming variations are recognized."""
    return (
        str(value)
        .strip()
        .lower()
        .replace("-", "_")
        .replace(" ", "_")
    )


def _is_sensitive_key(value):
    normalized = _safe_key(value)
    compact = normalized.replace("_", "")

    if normalized in SENSITIVE_KEYS:
        return True

    sensitive_fragments = (
        "password",
        "secret",
        "credential",
        "authorization",
        "privatekey",
        "apikey",
        "accesstoken",
        "refreshtoken",
        "licensekey",
        "licencekey",
        "e token",
    )

    return any(
        fragment.replace(" ", "") in compact
        for fragment in sensitive_fragments
    )


def _sanitize(value, depth=0):
    """Convert audit details to bounded, JSON-safe, redacted data."""

    if depth > MAX_DEPTH:
        return "[maximum depth reached]"

    if isinstance(value, dict):
        result = {}

        for index, (key, item) in enumerate(value.items()):
            if index >= MAX_ITEMS:
                result["_truncated"] = True
                break

            safe_key = str(key)[:MAX_KEY_LENGTH]

            if _is_sensitive_key(key):
                result[safe_key] = "[REDACTED]"
            else:
                result[safe_key] = _sanitize(item, depth + 1)

        return result

    if isinstance(value, (list, tuple)):
        result = [
            _sanitize(item, depth + 1)
            for item in value[:MAX_ITEMS]
        ]

        if len(value) > MAX_ITEMS:
            result.append("[truncated]")

        return result

    if isinstance(value, str):
        return value[:MAX_STRING_LENGTH]

    if value is None or isinstance(value, (bool, int)):
        return value

    if isinstance(value, float):
        return value if math.isfinite(value) else None

    # Never store arbitrary object representations.
    return str(type(value).__name__)


def record_audit(
    action,
    actor_user_id=None,
    target_type=None,
    target_id=None,
    details=None,
    remote_addr=None,
):
    """Add a sanitized audit record to the current database transaction.

    The caller remains responsible for committing or rolling back the
    surrounding transaction.
    """

    if not isinstance(action, str) or not action.strip():
        raise ValueError("audit_action_required")

    safe_details = (
        _sanitize(details)
        if isinstance(details, dict)
        else {}
    )

    row = AuditLog(
        actor_user_id=actor_user_id,
        action=action.strip()[:80],
        target_type=(
            str(target_type)[:40]
            if target_type is not None
            else None
        ),
        target_id=(
            str(target_id)[:80]
            if target_id is not None
            else None
        ),
        details=safe_details,
        remote_addr=(
            str(remote_addr)[:64]
            if remote_addr
            else None
        ),
    )

    db.session.add(row)
    return row
