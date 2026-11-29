"""Secure four-digit one-time email codes stored as peppered HMAC digests."""

import hashlib
import hmac
import secrets


OTP_DIGITS = 4


def generate_otp():
    """Generate a cryptographically random four-digit code."""
    return f"{secrets.randbelow(10 ** OTP_DIGITS):0{OTP_DIGITS}d}"


def _pepper():
    """Use the application's secret key as the HMAC pepper."""
    try:
        from flask import current_app, has_app_context

        if has_app_context():
            secret = current_app.config.get("SECRET_KEY", "")
            if secret:
                return str(secret).encode("utf-8")
    except (ImportError, RuntimeError):
        pass

    raise RuntimeError(
        "Application SECRET_KEY is required to hash OTP codes."
    )


def hash_otp(code, salt):
    """Return an HMAC-SHA256 digest of the salt and code."""
    normalized_code = str(code)

    if (
        len(normalized_code) != OTP_DIGITS
        or not normalized_code.isdigit()
    ):
        raise ValueError("OTP must contain exactly four digits.")

    message = (str(salt) + normalized_code).encode("utf-8")

    return hmac.new(
        _pepper(),
        message,
        hashlib.sha256
    ).hexdigest()


def verify_otp(code, salt, digest):
    """Verify an OTP without leaking comparison timing."""
    try:
        candidate = hash_otp(code, salt)
    except (TypeError, ValueError, RuntimeError):
        return False

    return secrets.compare_digest(
        candidate,
        str(digest)
    )
