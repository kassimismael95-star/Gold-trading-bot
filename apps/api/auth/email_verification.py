
"""Email verification challenge policy.

Creates short-lived, single-use verification codes and validates
challenge expiry and attempt limits.
"""

import re
from datetime import datetime, timezone, timedelta

from .otp_service import generate_otp, hash_otp, verify_otp


TTL = timedelta(minutes=10)
RESEND_COOLDOWN = timedelta(seconds=60)
MAX_ATTEMPTS = 5


def _utc(value):
    """Normalize datetimes to timezone-aware UTC."""
    if value is None:
        return None

    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)

    return value.astimezone(timezone.utc)


def issue(salt):
    """Generate a four-digit OTP, its digest, and its expiry."""
    if not isinstance(salt, str) or not salt.strip():
        raise ValueError("challenge_salt_required")

    code = generate_otp()
    digest = hash_otp(code, salt)

    expires_at = datetime.now(timezone.utc) + TTL

    return code, digest, expires_at


def challenge_valid(expires_at, attempts):
    """Check whether a challenge is unexpired and has attempts remaining."""
    expiry = _utc(expires_at)

    if expiry is None:
        return False

    try:
        attempt_count = int(attempts)
    except (TypeError, ValueError, OverflowError):
        return False

    if attempt_count < 0 or attempt_count >= MAX_ATTEMPTS:
        return False

    return datetime.now(timezone.utc) < expiry


def verify(code, salt, digest, expires_at, attempts):
    """Validate challenge state and compare the supplied OTP securely."""
    if not challenge_valid(expires_at, attempts):
        return False

    supplied = str(code or "").strip()

    if not re.fullmatch(r"\d{4}", supplied):
        return False

    if not isinstance(salt, str) or not salt.strip():
        return False

    if not isinstance(digest, str) or not digest.strip():
        return False

    try:
        return verify_otp(supplied, salt, digest)
    except (TypeError, ValueError):
        return False
