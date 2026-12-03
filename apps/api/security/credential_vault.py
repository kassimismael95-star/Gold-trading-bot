
"""
Gold Scalper AI — Exness MT5 credential vault.

Stores encrypted MT5 credentials only.
Never log, expose, or persist plaintext trading passwords.
"""

from .encryption import encrypt_secret, decrypt_secret


MAX_CREDENTIAL_LENGTH = 2048
SUPPORTED_PLATFORMS = {"MT5"}


def _validate_secret(secret):
    if not isinstance(secret, str):
        raise ValueError("invalid_credential")

    if not secret or len(secret) > MAX_CREDENTIAL_LENGTH:
        raise ValueError("invalid_credential")

    return secret


def _credential_aad(platform, account_id):
    platform = str(platform or "").strip().upper()

    if platform != "MT5":
        raise ValueError("unsupported_credential_platform")

    if account_id is None:
        raise ValueError("account_id_required")

    return f"mt5-account:{account_id}"


def seal_credential(secret, platform, account_id):
    """Encrypt an Exness MT5 trading password."""

    secret = _validate_secret(secret)
    aad = _credential_aad(platform, account_id)

    return encrypt_secret(secret, aad)


def open_credential(ciphertext, platform, account_id):
    """Decrypt an Exness MT5 trading password."""

    if not isinstance(ciphertext, str) or not ciphertext:
        raise ValueError("invalid_encrypted_credential")

    aad = _credential_aad(platform, account_id)

    return decrypt_secret(ciphertext, aad)


def seal_mt5_password(password, account_id):
    """Encrypt an MT5 password using account-specific encryption."""

    return seal_credential(password, "MT5", account_id)


def open_mt5_password(ciphertext, account_id):
    """Decrypt an MT5 password using account-specific encryption."""

    return open_credential(ciphertext, "MT5", account_id)
