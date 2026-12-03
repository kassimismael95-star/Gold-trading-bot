
"""
Gold Scalper AI — authenticated encryption.

AES-256-GCM encryption for stored broker credentials and
application secrets.

Compatibility:
- Preserves the existing nonce + ciphertext + tag format.
- Preserves URL-safe Base64 encoding.
- Preserves associated-data behavior.
- Keeps existing ciphertext decryptable with the same key.

Never log plaintext secrets or encryption keys.
"""

import base64
import binascii
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM


NONCE_LENGTH = 12
TAG_LENGTH = 16
KEY_LENGTH = 32
MAX_SECRET_BYTES = 16384


def _key():
    """Load the existing URL-safe Base64-encoded 32-byte key."""

    raw = os.environ.get(
        "CREDENTIAL_ENCRYPTION_KEY",
        "",
    ).strip()

    if not raw:
        raise RuntimeError(
            "CREDENTIAL_ENCRYPTION_KEY_not_configured"
        )

    try:
        encoded = raw.encode("ascii")
        encoded += b"=" * ((4 - len(encoded) % 4) % 4)

        key = base64.b64decode(
            encoded,
            altchars=b"-_",
            validate=True,
        )

    except (
        UnicodeEncodeError,
        ValueError,
        binascii.Error,
    ) as exc:
        raise RuntimeError(
            "invalid_encryption_key"
        ) from exc

    if len(key) != KEY_LENGTH:
        raise RuntimeError(
            "CREDENTIAL_ENCRYPTION_KEY_must_be_base64_32_bytes"
        )

    return key


def _associated_data(value):
    """Preserve the exact existing associated-data bytes."""

    if value is None:
        return None

    if isinstance(value, str):
        return value.encode("utf-8")

    if isinstance(value, bytes):
        return value

    raise TypeError(
        "associated_data_must_be_string_or_bytes"
    )


def encrypt_secret(value, associated_data=None):
    """Encrypt a secret using AES-256-GCM."""

    if value is None:
        raise ValueError("secret_required")

    if not isinstance(value, (str, bytes)):
        raise TypeError("secret_must_be_string_or_bytes")

    plaintext = (
        value if isinstance(value, bytes)
        else value.encode("utf-8")
    )

    if not plaintext:
        raise ValueError("secret_required")

    if len(plaintext) > MAX_SECRET_BYTES:
        raise ValueError("secret_too_large")

    nonce = os.urandom(NONCE_LENGTH)

    encrypted = AESGCM(_key()).encrypt(
        nonce,
        plaintext,
        _associated_data(associated_data),
    )

    return base64.urlsafe_b64encode(
        nonce + encrypted
    ).decode("ascii")


def _decode_ciphertext(value):
    """Decode and validate URL-safe Base64 ciphertext."""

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

    except (
        UnicodeEncodeError,
        ValueError,
        binascii.Error,
    ) as exc:
        raise ValueError(
            "invalid_ciphertext"
        ) from exc

    if len(raw) < NONCE_LENGTH + TAG_LENGTH:
        raise ValueError("invalid_ciphertext")

    return raw


def decrypt_secret(value, associated_data=None):
    """Authenticate and decrypt a stored secret."""

    raw = _decode_ciphertext(value)

    nonce = raw[:NONCE_LENGTH]
    encrypted = raw[NONCE_LENGTH:]

    try:
        plaintext = AESGCM(_key()).decrypt(
            nonce,
            encrypted,
            _associated_data(associated_data),
        )

    except InvalidTag as exc:
        raise ValueError(
            "credential_authentication_failed"
        ) from exc

    try:
        return plaintext.decode("utf-8")

    except UnicodeDecodeError as exc:
        raise ValueError(
            "invalid_decrypted_secret"
        ) from exc
