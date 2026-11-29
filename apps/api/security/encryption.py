
"""Authenticated encryption for stored broker credentials.

Uses AES-256-GCM with a fresh 96-bit nonce for every encryption.
Supports optional associated data to bind ciphertext to an account.
"""

import base64
import binascii
import os

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


_NONCE_LENGTH = 12
_TAG_LENGTH = 16
_KEY_LENGTH = 32


def _key():
    """Load and validate the 32-byte URL-safe Base64 encryption key."""
    raw = os.environ.get("CREDENTIAL_ENCRYPTION_KEY", "").strip()

    if not raw:
        raise RuntimeError("CREDENTIAL_ENCRYPTION_KEY_not_configured")

    try:
        encoded = raw.encode("ascii")
        encoded += b"=" * ((4 - len(encoded) % 4) % 4)

        key = base64.b64decode(
            encoded,
            altchars=b"-_",
            validate=True,
        )
    except (UnicodeEncodeError, ValueError, binascii.Error) as exc:
        raise RuntimeError("invalid_encryption_key") from exc

    if len(key) != _KEY_LENGTH:
        raise RuntimeError(
            "CREDENTIAL_ENCRYPTION_KEY_must_be_base64_32_bytes"
        )

    return key


def _associated_data(value):
    """Normalize associated data without changing its meaning."""
    if value is None:
        return None

    if isinstance(value, str):
        return value.encode("utf-8")

    if isinstance(value, bytes):
        return value

    raise TypeError("associated_data_must_be_string_or_bytes")


def encrypt_secret(value, associated_data=None):
    """Encrypt a secret and return URL-safe Base64 ciphertext."""
    if value is None:
        raise ValueError("secret_required")

    plaintext = str(value).encode("utf-8")

    if not plaintext:
        raise ValueError("secret_required")

    if len(plaintext) > 16384:
        raise ValueError("secret_too_large")

    nonce = os.urandom(_NONCE_LENGTH)
    aad = _associated_data(associated_data)

    encrypted = AESGCM(_key()).encrypt(
        nonce,
        plaintext,
        aad,
    )

    return base64.urlsafe_b64encode(
        nonce + encrypted
    ).decode("ascii")


def decrypt_secret(value, associated_data=None):
    """Authenticate and decrypt a previously encrypted secret."""
    if not isinstance(value, str) or not value:
        raise ValueError("invalid_ciphertext")

    try:
        encoded = value.encode("ascii")
        encoded += b"=" * ((4 - len(encoded) % 4) % 4)

        raw = base64.b64decode(
            encoded,
            altchars=b"-_",
            validate=True,
        )
    except (UnicodeEncodeError, ValueError, binascii.Error) as exc:
        raise ValueError("invalid_ciphertext") from exc

    minimum_length = _NONCE_LENGTH + _TAG_LENGTH

    if len(raw) < minimum_length:
        raise ValueError("invalid_ciphertext")

    nonce = raw[:_NONCE_LENGTH]
    encrypted = raw[_NONCE_LENGTH:]
    aad = _associated_data(associated_data)

    return AESGCM(_key()).decrypt(
        nonce,
        encrypted,
        aad,
    ).decode("utf-8")
