
"""Create isolated, permission-restricted workspaces for MT5 accounts."""

import json
import os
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


def _is_sensitive(key):
    normalized = str(key).strip().lower().replace("-", "_")
    return normalized in SENSITIVE_KEYS


def _safe_config(value, depth=0):
    """Recursively remove credentials from persisted account metadata."""

    if depth > 12:
        raise ValueError("account_configuration_too_deep")

    if isinstance(value, dict):
        return {
            str(key): _safe_config(item, depth + 1)
            for key, item in value.items()
            if not _is_sensitive(key)
        }

    if isinstance(value, (list, tuple)):
        return [
            _safe_config(item, depth + 1)
            for item in value
        ]

    if value is None or isinstance(value, (str, int, float, bool)):
        return value

    raise ValueError("account_configuration_contains_unsupported_value")


def provision(workspace, account_id, config):
    """Create an isolated account directory and safely persist its metadata.

    Broker passwords, EA tokens and other credentials must be retrieved
    through the authenticated credential endpoint, not stored in account.json.
    """

    if isinstance(account_id, bool):
        raise ValueError("invalid_account_id")

    account_id = str(account_id)

    if not account_id.isdigit() or int(account_id) <= 0:
        raise ValueError("invalid_account_id")

    if not isinstance(config, dict):
        raise ValueError("account_configuration_must_be_an_object")

    root = Path(workspace).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(root, 0o700)

    path = root / account_id

    # Refuse symlinks and paths that resolve outside the workspace.
    if path.is_symlink():
        raise ValueError("account_workspace_must_not_be_a_symlink")

    resolved_path = path.resolve()

    if resolved_path.parent != root:
        raise ValueError("workspace_path_escape")

    resolved_path.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(resolved_path, 0o700)

    safe = _safe_config(config)

    destination = resolved_path / "account.json"

    # Write to a private temporary file and atomically replace the snapshot.
    descriptor, temporary_path = tempfile.mkstemp(
        prefix=".account-",
        suffix=".tmp",
        dir=str(resolved_path),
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

        os.replace(temporary_path, destination)
        os.chmod(destination, 0o600)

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

    return str(resolved_path)
