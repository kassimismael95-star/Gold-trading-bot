
"""
Gold Scalper AI — credential vault.

Persist encrypted credentials only.
Never log, expose, or store plaintext trading passwords.

Credentials are encrypted using the application's encryption service.
"""

from .encryption import encrypt_secret, decrypt_secret


MAX_CREDENTIAL_LENGTH = 2048
SUPPORTED_PLATFORMS = {
    "MT4",
    "MT5",
    "EXNESS_API",
}


def _validate_secret(secret):
    if not isinstance(secret, str):
        raise ValueError("invalid_credential")

    if not secret or len(secret) > MAX_CREDENTIAL_LENGTH:
        raise ValueError("invalid_credential")

    return secret


def _credential_aad(platform, account_id):
    """
    Build platform-specific authenticated encryption context.

    The same account ID cannot silently reuse credentials belonging
    to another platform.
    """

    platform = str(platform).strip().upper()

    if platform not in SUPPORTED_PLATFORMS:
        raise ValueError("unsupported_credential_platform")

    if account_id is None:
        raise ValueError("account_id_required")

    return f"{platform.lower()}-account:{account_id}"


def seal_credential(secret, platform, account_id):
    """Encrypt a trading-account credential."""

    secret = _validate_secret(secret)
    aad = _credential_aad(platform, account_id)

    return encrypt_secret(secret, aad)


def open_credential(ciphertext, platform, account_id):
    """Decrypt a trading-account credential."""

    if not isinstance(ciphertext, str) or not ciphertext:
        raise ValueError("invalid_encrypted_credential")

    aad = _credential_aad(platform, account_id)

    return decrypt_secret(ciphertext, aad)


# =========================================================
# Platform-specific convenience functions
# =========================================================

def seal_mt4_password(password, account_id=None):
    """Encrypt an MT4 account password."""

    password = _validate_secret(password)

    if account_id is None:
        # Retain compatibility with the original legacy format.
        return encrypt_secret(password)

    return seal_credential(
        password,
        "MT4",
        account_id,
    )


def open_mt4_password(ciphertext, account_id=None):
    """Decrypt an MT4 account password."""

    if account_id is None:
        return decrypt_secret(ciphertext)

    return open_credential(
        ciphertext,
        "MT4",
        account_id,
    )


def seal_mt5_password(password, account_id=None):
    """Encrypt an MT5 account password."""

    password = _validate_secret(password)

    if account_id is None:
        # Preserve the original legacy format.
        return encrypt_secret(password)

    return seal_credential(
        password,
        "MT5",
        account_id,
    )


def open_mt5_password(ciphertext, account_id=None):
    """Decrypt an MT5 account password."""

    if account_id is None:
        return decrypt_secret(ciphertext)

    return open_credential(
        ciphertext,
        "MT5",
        account_id,
    )


def seal_exness_api_secret(secret, account_id):
    """Encrypt an eligible Exness API credential."""

    return seal_credential(
        secret,
        "EXNESS_API",
        account_id,
    )


def open_exness_api_secret(ciphertext, account_id):
    """Decrypt an eligible Exness API credential."""

    return open_credential(
        ciphertext,
        "EXNESS_API",
        account_id,
    )
