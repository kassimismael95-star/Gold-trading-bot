
"""Credential fetch client.

Credential responses are memory-only and must never be logged or persisted.
"""

import math

from api_client import APIClient


REQUIRED_CREDENTIAL_FIELDS = (
    "login",
    "password",
    "server",
    "ea_token",
)


def _validate_account_id(account_id):
    """Validate an account ID without silently truncating it."""
    if isinstance(account_id, bool):
        raise ValueError("invalid_account_id")

    try:
        numeric = float(account_id)
        integer = int(numeric)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("invalid_account_id") from exc

    if (
        not math.isfinite(numeric)
        or numeric <= 0
        or numeric != integer
    ):
        raise ValueError("invalid_account_id")

    return integer


def fetch_credentials(api, account_id, agent_id, secret=None):
    """
    Fetch credentials for an account assigned to the authenticated agent.

    Args:
        api: An authenticated APIClient instance.
        account_id: Assigned MT5 account ID.
        agent_id: Enrolled Oracle agent ID.
        secret: Optional enrolled agent secret. If supplied, it is
                applied to the client's authentication header.

    Returns:
        dict: Validated credentials held in memory only.
    """
    if not isinstance(api, APIClient):
        raise TypeError("authenticated_APIClient_required")

    if not isinstance(agent_id, str) or not agent_id.strip():
        raise ValueError("invalid_agent_id")

    agent_id = agent_id.strip()

    if api.agent_id != agent_id:
        raise ValueError("agent_identity_mismatch")

    account_id = _validate_account_id(account_id)

    if secret is not None:
        secret = str(secret).strip()

        if not secret:
            raise ValueError("invalid_agent_secret")

        # This must be the enrolled agent secret, not the bootstrap
        # shared secret used during initial enrollment.
        api.session.headers.update({
            "X-Agent-ID": agent_id,
            "X-Agent-Secret": secret,
        })

    if not api.session.headers.get("X-Agent-Secret"):
        raise RuntimeError("agent_authentication_secret_missing")

    body = api.credentials(agent_id, account_id)

    if not isinstance(body, dict):
        raise ValueError("invalid_account_credentials_response")

    missing = [
        field
        for field in REQUIRED_CREDENTIAL_FIELDS
        if not body.get(field)
    ]

    if missing:
        # Never include returned credential values in error messages.
        raise ValueError("incomplete_account_credentials")

    return body
