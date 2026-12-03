
"""
Gold Scalper AI — authenticated encryption.

AES-256-GCM encryption for stored broker credentials and application
secrets.

Compatibility requirements:
- Preserve the existing nonce + ciphertext + authentication-tag format.
- Preserve URL-safe Base64 encoding.
- Preserve existing associated-data behavior.
- Keep existing encrypted credentials decryptable with the same key.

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


# =========================================================
# Encryption key
# =========================================================

def _key():
    """
    Load the application encryption key.

    CREDENTIAL_ENCRYPTION_KEY must contain a URL-safe Base64-encoded
    32-byte key.
    """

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

        encoded += b"=" * (
            (4 - len(encoded) % 4) % 4
        )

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


# =========================================================
# Associated data
# =========================================================

def _associated_data(value):
    """
    Normalize optional authenticated associated data.

    This preserves the original AAD bytes exactly, which is essential
    for decrypting existing account-bound ciphertext.
    """

    if value is None:
        return None

    if isinstance(value, str):
        return value.encode("utf-8")

    if isinstance(value, bytes):
        return value

    raise TypeError(
        "associated_data_must_be_string_or_bytes"
    )


# =========================================================
# Encryption
# =========================================================

def encrypt_secret(value, associated_data=None):
    """
    Encrypt a secret using AES-256-GCM.

    Stored format:
        12-byte nonce + encrypted plaintext + 16-byte GCM tag

    The resulting bytes are encoded using URL-safe Base64.
    """

    if value is None:
        raise ValueError("secret_required")

    plaintext = str(value).encode("utf-8")

    if not plaintext:
        raise ValueError("secret_required")

    if len(plaintext) > MAX_SECRET_BYTES:
        raise ValueError("secret_too_large")

    nonce = os.urandom(NONCE_LENGTH)

    aad = _associated_data(
        associated_data
    )

    cipher = AESGCM(_key())

    encrypted = cipher.encrypt(
        nonce,
        plaintext,
        aad,
    )

    payload = nonce + encrypted

    return base64.urlsafe_b64encode(
        payload
    ).decode("ascii")


# =========================================================
# Ciphertext decoding
# =========================================================

def _decode_ciphertext(value):
    """Decode and validate existing URL-safe Base64 ciphertext."""

    if not isinstance(value, str) or not value:
        raise ValueError("invalid_ciphertext")

    try:
        encoded = value.encode("ascii")

        encoded += b"=" * (
            (4 - len(encoded) % 4) % 4
        )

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

    minimum_length = NONCE_LENGTH + TAG_LENGTH

    if len(raw) < minimum_length:
        raise ValueError("invalid_ciphertext")

    return raw


# =========================================================
# Decryption
# =========================================================

def decrypt_secret(value, associated_data=None):
    """
    Authenticate and decrypt a stored secret.

    Invalid ciphertext, an incorrect key, or incorrect associated data
    must never result in returning unverified plaintext.
    """

    raw = _decode_ciphertext(value)

    nonce = raw[:NONCE_LENGTH]
    encrypted = raw[NONCE_LENGTH:]

    aad = _associated_data(
        associated_data
    )

    cipher = AESGCM(_key())

    try:
        plaintext = cipher.decrypt(
            nonce,
            encrypted,
            aad,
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
