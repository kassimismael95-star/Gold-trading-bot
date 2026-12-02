
"""Secure one-time email codes stored as peppered HMAC digests.

Compatible with the authentication routes:
- generate_otp()
- hash_otp(code, salt)
- verify_otp(code, salt, digest)

The current four-digit format is retained for compatibility.
"""

import hashlib
import hmac
import os
import re
import secrets


OTP_DIGITS = 4
OTP_ALPHABET_SIZE = 10
OTP_SALT_MIN_LENGTH = 16


def generate_otp():
    """Generate a cryptographically random four-digit code."""

    number = secrets.randbelow(OTP_ALPHABET_SIZE ** OTP_DIGITS)
    return f"{number:0{OTP_DIGITS}d}"


def _pepper():
    """Obtain a valid OTP pepper from environment or Flask config."""

    candidates = []

    # Prefer the dedicated Render environment variable.
    candidates.append(os.environ.get("OTP_PEPPER"))

    # Also check Flask configuration and environment SECRET_KEY.
    try:
        from flask import current_app, has_app_context

        if has_app_context():
            candidates.append(current_app.config.get("OTP_PEPPER"))
            candidates.append(current_app.config.get("SECRET_KEY"))

    except ImportError:
        pass

    candidates.append(os.environ.get("SECRET_KEY"))

    # Select the first configured secret with at least 32 bytes.
    for secret in candidates:
        if secret is None:
            continue

        if isinstance(secret, bytes):
            pepper = secret
        else:
            pepper = str(secret).encode("utf-8")

        if len(pepper) >= 32:
            return pepper

    raise RuntimeError(
        "No valid OTP_PEPPER or SECRET_KEY of at least 32 bytes is configured."
    )


def _normalize_code(code):
    """Validate and normalize an OTP without changing leading zeros."""

    if not isinstance(code, str):
        code = str(code)

    if (
        len(code) != OTP_DIGITS
        or not code.isascii()
        or not code.isdigit()
    ):
        raise ValueError(
            "OTP must contain exactly four ASCII digits."
        )

    return code


def _normalize_salt(salt):
    """Validate the per-challenge random salt."""

    if not isinstance(salt, str):
        raise ValueError("Invalid OTP salt.")

    if (
        len(salt) < OTP_SALT_MIN_LENGTH
        or len(salt) > 256
        or not re.fullmatch(r"[A-Za-z0-9_-]+", salt)
    ):
        raise ValueError("Invalid OTP salt.")

    return salt


def hash_otp(code, salt):
    """Return an HMAC-SHA256 digest for a code and unique salt."""

    normalized_code = _normalize_code(code)
    normalized_salt = _normalize_salt(salt)

    message = (
        "gold-scalper-email-otp:v1:"
        + normalized_salt
        + ":"
        + normalized_code
    ).encode("utf-8")

    return hmac.new(
        _pepper(),
        message,
        hashlib.sha256,
    ).hexdigest()


def verify_otp(code, salt, digest):
    """Verify an OTP using a constant-time digest comparison."""

    if not isinstance(digest, str):
        return False

    if not re.fullmatch(r"[a-fA-F0-9]{64}", digest):
        return False

    try:
        candidate = hash_otp(code, salt)
    except (TypeError, ValueError, RuntimeError):
        return False

    return hmac.compare_digest(
        candidate,
        digest.lower(),
    )
