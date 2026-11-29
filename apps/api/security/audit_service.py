
"""Safe audit logging for privileged and security-sensitive actions."""

from ..extensions import db
from ..models import AuditLog


SENSITIVE_KEYS = {
    "password",
    "mt5_password",
    "trading_password",
    "secret",
    "token",
    "access_token",
    "refresh_token",
    "authorization",
    "api_key",
    "private_key",
    "credential",
    "credentials",
    "password_ciphertext",
    "ea_token",
    "ea_token_ciphertext",
}

MAX_DEPTH = 5
MAX_ITEMS = 100
MAX_STRING_LENGTH = 1000


def _safe_key(value):
    return str(value).strip().lower().replace("-", "_")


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

            safe_key = str(key)[:80]

            if _safe_key(key) in SENSITIVE_KEYS:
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

    if value is None or isinstance(value, (bool, int, float)):
        return value

    # Avoid storing arbitrary object representations.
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
