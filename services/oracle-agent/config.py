
"""Validated configuration for the Gold Scalper Oracle execution agent."""

import os
import math
from pathlib import Path
from urllib.parse import urlsplit


class Config:
    api_base_url = ""
    agent_id = ""
    secret = ""
    agent_secret = ""
    workspace = ""
    poll_seconds = 10

    @classmethod
    def _load_environment(cls):
        cls.api_base_url = (
            os.environ.get("API_BASE_URL", "").strip().rstrip("/")
        )
        cls.agent_id = os.environ.get("AGENT_ID", "").strip()
        cls.secret = os.environ.get("AGENT_SHARED_SECRET", "").strip()
        cls.agent_secret = os.environ.get("AGENT_SECRET", "").strip()

        workspace_value = os.environ.get(
            "AGENT_WORKSPACE",
            "/var/lib/gold-agent/accounts",
        ).strip()

        if not workspace_value:
            raise RuntimeError("AGENT_WORKSPACE_required")

        cls.workspace = os.path.abspath(
            os.path.expanduser(workspace_value)
        )

    @classmethod
    def _poll_interval(cls):
        raw = os.environ.get("POLL_SECONDS", "10").strip()

        try:
            interval = int(raw)
        except (TypeError, ValueError, OverflowError) as exc:
            raise RuntimeError(
                "POLL_SECONDS_must_be_an_integer"
            ) from exc

        if not 3 <= interval <= 300:
            raise RuntimeError(
                "POLL_SECONDS_must_be_between_3_and_300"
            )

        return interval

    @classmethod
    def _validate_api_url(cls):
        if not cls.api_base_url:
            raise RuntimeError("API_BASE_URL_required")

        try:
            parsed = urlsplit(cls.api_base_url)
            hostname = parsed.hostname
            port = parsed.port
        except ValueError as exc:
            raise RuntimeError("API_BASE_URL_invalid") from exc

        if (
            parsed.scheme not in ("http", "https")
            or not parsed.netloc
            or not hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            raise RuntimeError("API_BASE_URL_invalid")

        if port is not None and not 1 <= port <= 65535:
            raise RuntimeError("API_BASE_URL_invalid_port")

        environment = (
            os.environ.get("APP_ENV", "").strip().lower()
        )

        if environment == "production" and parsed.scheme != "https":
            raise RuntimeError(
                "production_agent_requires_https"
            )

        local_hosts = {
            "localhost",
            "127.0.0.1",
            "::1",
        }

        if parsed.scheme == "http" and hostname.lower() not in local_hosts:
            raise RuntimeError(
                "http_allowed_only_for_local_api"
            )

    @classmethod
    def _prepare_workspace(cls):
        workspace = Path(cls.workspace).expanduser()

        try:
            workspace.mkdir(
                parents=True,
                exist_ok=True,
                mode=0o700,
            )

            workspace = workspace.resolve(strict=True)

            if not workspace.is_dir():
                raise RuntimeError(
                    "AGENT_WORKSPACE_not_a_directory"
                )

            if os.name != "nt":
                os.chmod(workspace, 0o700)

        except RuntimeError:
            raise
        except OSError as exc:
            raise RuntimeError(
                "AGENT_WORKSPACE_not_accessible"
            ) from exc

        cls.workspace = str(workspace)

        return workspace

    @classmethod
    def _validate_stored_secret(cls, workspace):
        secret_path = workspace / ".agent-secret"

        if secret_path.is_symlink():
            raise RuntimeError(
                "AGENT_SECRET_FILE_must_not_be_symlink"
            )

        if not secret_path.exists():
            return False

        if not secret_path.is_file():
            raise RuntimeError(
                "AGENT_SECRET_FILE_invalid"
            )

        try:
            secret_value = secret_path.read_text(
                encoding="utf-8"
            ).strip()

            if os.name != "nt":
                mode = secret_path.stat().st_mode & 0o777

                if mode & 0o077:
                    raise RuntimeError(
                        "AGENT_SECRET_FILE_permissions_too_open"
                    )

        except RuntimeError:
            raise
        except OSError as exc:
            raise RuntimeError(
                "AGENT_SECRET_FILE_unreadable"
            ) from exc

        return bool(secret_value)

    @classmethod
    def validate(cls):
        """Validate required configuration before starting the agent."""
        cls._load_environment()
        cls._validate_api_url()

        if not cls.agent_id:
            raise RuntimeError("AGENT_ID_required")

        if len(cls.agent_id) > 256:
            raise RuntimeError("AGENT_ID_invalid")

        cls.poll_seconds = cls._poll_interval()

        workspace = cls._prepare_workspace()

        has_stored_secret = cls._validate_stored_secret(
            workspace
        )

        if not (
            cls.secret
            or cls.agent_secret
            or has_stored_secret
        ):
            raise RuntimeError(
                "AGENT_SECRET_or_AGENT_SHARED_SECRET_required"
            )

        if os.name != "nt":
            launch_command = os.environ.get(
                "MT5_LAUNCH_COMMAND",
                "",
            ).strip()

            if not launch_command:
                raise RuntimeError(
                    "MT5_LAUNCH_COMMAND_required_on_Linux"
                )

        return cls
