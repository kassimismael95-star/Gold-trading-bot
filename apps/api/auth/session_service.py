
"""JWT session lifecycle with access/refresh tokens and revocation versions."""

from datetime import timedelta

from flask_jwt_extended import (
    create_access_token,
    create_refresh_token,
)


ACCESS_TOKEN_MINUTES = 30
REFRESH_TOKEN_DAYS = 14


def token_identity(user):
    """Return a validated database user ID as a JWT-compatible string."""

    user_id = getattr(user, "id", None)

    if isinstance(user_id, bool) or user_id is None:
        raise ValueError("user_id_required")

    try:
        numeric_id = int(user_id)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("invalid_user_id") from exc

    if numeric_id <= 0:
        raise ValueError("invalid_user_id")

    # Do not silently accept values such as 12.5 or "12abc".
    if isinstance(user_id, float) and not user_id.is_integer():
        raise ValueError("invalid_user_id")

    if isinstance(user_id, str) and user_id.strip() != str(numeric_id):
        raise ValueError("invalid_user_id")

    return str(numeric_id)


def _session_claims(user):
    """Build claims used to invalidate old sessions after security changes."""

    version = getattr(user, "session_version", 0)

    if isinstance(version, bool):
        raise ValueError("invalid_session_version")

    try:
        numeric_version = int(version or 0)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("invalid_session_version") from exc

    if isinstance(version, float) and not version.is_integer():
        raise ValueError("invalid_session_version")

    if isinstance(version, str):
        if version.strip() != str(numeric_version):
            raise ValueError("invalid_session_version")

    if numeric_version < 0:
        raise ValueError("invalid_session_version")

    return {
        "session_version": numeric_version,
    }


def create_user_tokens(user):
    """
    Create an access token and refresh token for an authenticated user.

    Both tokens carry the current session version. The application's
    JWT blocklist callback checks this version against the database,
    allowing password changes and other security events to invalidate
    older tokens.
    """

    identity = token_identity(user)
    claims = _session_claims(user)

    access_token = create_access_token(
        identity=identity,
        additional_claims=claims,
        expires_delta=timedelta(
            minutes=ACCESS_TOKEN_MINUTES
        ),
    )

    refresh_token = create_refresh_token(
        identity=identity,
        additional_claims=claims,
        expires_delta=timedelta(
            days=REFRESH_TOKEN_DAYS
        ),
    )

    return {
        "access_token": access_token,
        "refresh_token": refresh_token,
    }
