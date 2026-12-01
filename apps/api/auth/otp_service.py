
"""Secure one-time email codes stored as peppered HMAC digests.

Compatible with the authentication routes:
- generate_otp()
- hash_otp(code, salt)
- verify_otp(code, salt, digest)

The current four-digit format is retained for compatibility.
"""

import hashlib
import hmac
import secrets
import re


OTP_DIGITS = 4
OTP_ALPHABET_SIZE = 10
OTP_SALT_MIN_LENGTH = 16


def generate_otp():
    """Generate a cryptographically random four-digit code."""

    return (
        f"{secrets.randbelow(OTP_ALPHABET_SIZE ** OTP_DIGITS):0"
        f"{OTP_DIGITS}d}"
    )


def _pepper():
    """Obtain the dedicated OTP pepper or fall back to SECRET_KEY."""

    try:
        from flask import current_app, has_app_context

        if not has_app_context():
            raise RuntimeError(
                "OTP application configuration is unavailable."
            )

        secret = (
            current_app.config.get("OTP_PEPPER")
            or current_app.config.get("SECRET_KEY")
        )

        if not secret:
            raise RuntimeError(
                "OTP_PEPPER or SECRET_KEY must be configured."
            )

        if isinstance(secret, bytes):
            pepper = secret
        else:
            pepper = str(secret).encode("utf-8")

        if len(pepper) < 32:
            raise RuntimeError(
                "OTP pepper must contain at least 32 bytes."
            )

        return pepper

    except (ImportError, RuntimeError):
        raise RuntimeError(
            "A valid application OTP pepper is required."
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
