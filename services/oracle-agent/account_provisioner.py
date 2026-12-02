
"""Create isolated, permission-restricted workspaces for MT5 accounts."""

import json
import math
import os
import re
import tempfile
from pathlib import Path


SENSITIVE_KEYS = {
    "password",
    "mt5_password",
    "trading_password",
    "secret",
    "token",
    "ea_token",
    "agent_secret",
    "access_token",
    "refresh_token",
    "api_key",
    "private_key",
    "credential",
    "credentials",
    "authorization",
    "password_ciphertext",
    "token_ciphertext",
    "ea_token_ciphertext",
}

ACCOUNT_ID_PATTERN = re.compile(r"[0-9]{1,20}")


def _is_sensitive(key):
    """Detect common secret-bearing configuration keys."""
    normalized = str(key).strip().lower()
    normalized = normalized.replace("-", "_").replace(" ", "_")

    if normalized in SENSITIVE_KEYS:
        return True

    # Avoid leaking secrets under variants such as customer_password,
    # encrypted_ea_token, or broker_api_key.
    secret_terms = (
        "password",
        "passwd",
        "secret",
        "token",
        "credential",
        "authorization",
        "private_key",
        "api_key",
    )

    return any(term in normalized for term in secret_terms)


def _safe_config(value, depth=0):
    """Return JSON-safe metadata with secret fields removed."""
    if depth > 12:
        raise ValueError("account_configuration_too_deep")

    if isinstance(value, dict):
        result = {}

        for key, item in value.items():
            if not isinstance(key, (str, int, float, bool)):
                raise ValueError(
                    "account_configuration_contains_invalid_key"
                )

            safe_key = str(key)

            if _is_sensitive(safe_key):
                continue

            result[safe_key] = _safe_config(item, depth + 1)

        return result

    if isinstance(value, (list, tuple)):
        return [
            _safe_config(item, depth + 1)
            for item in value
        ]

    if value is None or isinstance(value, (str, bool, int)):
        return value

    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(
                "account_configuration_contains_non_finite_number"
            )
        return value

    raise ValueError(
        "account_configuration_contains_unsupported_value"
    )


def _ensure_private_directory(path, boundary):
    """Create a private directory without following symlink components."""
    path = Path(os.path.abspath(path))
    boundary = Path(os.path.abspath(boundary))

    try:
        relative = path.relative_to(boundary)
    except ValueError as exc:
        raise ValueError("workspace_path_escape") from exc

    if boundary.is_symlink():
        raise ValueError("workspace_root_must_not_be_a_symlink")

    if not boundary.exists():
        boundary.mkdir(parents=True, mode=0o700)

    if not boundary.is_dir():
        raise NotADirectoryError("workspace_root_invalid")

    os.chmod(boundary, 0o700)

    current = boundary

    for component in relative.parts:
        current = current / component

        if current.is_symlink():
            raise ValueError("workspace_directory_must_not_be_a_symlink")

        if not current.exists():
            current.mkdir(mode=0o700)

        if not current.is_dir():
            raise NotADirectoryError("workspace_directory_invalid")

        os.chmod(current, 0o700)

    return current


def provision(workspace, account_id, config=None):
    """Create an isolated account workspace and save safe metadata."""
    if isinstance(account_id, bool):
        raise ValueError("invalid_account_id")

    account_id = str(account_id).strip()

    if not ACCOUNT_ID_PATTERN.fullmatch(account_id):
        raise ValueError("invalid_account_id")

    if int(account_id) <= 0:
        raise ValueError("invalid_account_id")

    # Canonicalize so values like "000123" cannot create a second
    # workspace for the same account.
    account_id = str(int(account_id))

    if config is None:
        config = {}

    if not isinstance(config, dict):
        raise ValueError("account_configuration_must_be_an_object")

    root = Path(workspace).expanduser().absolute()

    if root.is_symlink():
        raise ValueError("workspace_root_must_not_be_a_symlink")

    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(root, 0o700)

    account_path = _ensure_private_directory(
        root / account_id,
        root,
    )

    safe = _safe_config(config)

    destination = account_path / "account.json"

    if destination.is_symlink():
        raise ValueError("account_metadata_must_not_be_a_symlink")

    descriptor, temporary_path = tempfile.mkstemp(
        prefix=".account-",
        suffix=".tmp",
        dir=str(account_path),
    )

    try:
        os.fchmod(descriptor, 0o600)

        with os.fdopen(
            descriptor,
            "w",
            encoding="utf-8",
        ) as handle:
            json.dump(
                safe,
                handle,
                indent=2,
                ensure_ascii=False,
                allow_nan=False,
            )

            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())

        if destination.is_symlink():
            raise ValueError(
                "account_metadata_must_not_be_a_symlink"
            )

        os.replace(temporary_path, destination)
        os.chmod(destination, 0o600)

        # Persist the directory entry where supported.
        directory_fd = os.open(
            account_path,
            os.O_RDONLY,
        )

        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)

    except Exception:
        try:
            os.close(descriptor)
        except OSError:
            pass

        try:
            os.unlink(temporary_path)
        except OSError:
            pass

        raise

    return str(account_path)
