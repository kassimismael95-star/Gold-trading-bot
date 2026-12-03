
"""Opaque, high-entropy tokens for isolated account workers.

Only SHA-256 token hashes should be stored in the database.
The original token must be delivered securely to its intended worker.
"""

import hashlib
import hmac
import secrets


TOKEN_BYTES = 40
HASH_LENGTH = 64


def issue_token():
    """Generate a cryptographically secure, high-entropy token."""
    return secrets.token_urlsafe(TOKEN_BYTES)


def token_hash(token):
    """Return the SHA-256 hexadecimal digest of a valid token."""
    if not isinstance(token, str) or not token:
        raise ValueError("invalid_token")

    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def token_matches(token, stored_hash):
    """Compare a supplied token against its stored SHA-256 hash."""
    if not isinstance(token, str) or not token:
        return False

    if not isinstance(stored_hash, str):
        return False

    if len(stored_hash) != HASH_LENGTH:
        return False

    try:
        expected_hash = token_hash(token)
    except (TypeError, ValueError):
        return False

    return hmac.compare_digest(expected_hash, stored_hash)
