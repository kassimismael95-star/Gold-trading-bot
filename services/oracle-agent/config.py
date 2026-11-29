
"""Validated configuration for the Gold Scalper Oracle execution agent."""

import os
from pathlib import Path
from urllib.parse import urlsplit


class Config:
    api_base_url = os.environ.get("API_BASE_URL", "").strip().rstrip("/")
    agent_id = os.environ.get("AGENT_ID", "").strip()
    secret = os.environ.get("AGENT_SHARED_SECRET", "")
    agent_secret = os.environ.get("AGENT_SECRET", "")
    workspace = os.path.abspath(
        os.environ.get(
            "AGENT_WORKSPACE",
            "/var/lib/gold-agent/accounts",
        )
    )

    @classmethod
    def _poll_interval(cls):
        raw = os.environ.get("POLL_SECONDS", "10").strip()

        try:
            interval = int(raw)
        except (TypeError, ValueError):
            raise RuntimeError("POLL_SECONDS_must_be_an_integer")

        if not 3 <= interval <= 300:
            raise RuntimeError("POLL_SECONDS_must_be_between_3_and_300")

        return interval

    @classmethod
    def validate(cls):
        """Validate required configuration before starting the agent."""

        if not cls.api_base_url:
            raise RuntimeError("API_BASE_URL_required")

        parsed = urlsplit(cls.api_base_url)

        if (
            parsed.scheme not in ("http", "https")
            or not parsed.netloc
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            raise RuntimeError("API_BASE_URL_invalid")

        environment = os.environ.get("APP_ENV", "").strip().lower()

        if environment == "production" and parsed.scheme != "https":
            raise RuntimeError("production_agent_requires_https")

        if not cls.workspace:
            raise RuntimeError("AGENT_WORKSPACE_required")

        workspace = Path(cls.workspace).expanduser().resolve()

        try:
            workspace.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise RuntimeError(
                "AGENT_WORKSPACE_not_accessible"
            ) from exc

        stored_secret = workspace / ".agent-secret"

        has_stored_secret = (
            stored_secret.is_file()
            and bool(stored_secret.read_text(encoding="utf-8").strip())
        )

        if not (
            cls.secret.strip()
            or cls.agent_secret.strip()
            or has_stored_secret
        ):
            raise RuntimeError(
                "AGENT_SECRET_or_AGENT_SHARED_SECRET_required"
            )

        cls.poll_seconds = cls._poll_interval()
        cls.workspace = str(workspace)

        if os.name != "nt" and not os.environ.get(
            "MT5_LAUNCH_COMMAND", ""
        ).strip():
            raise RuntimeError("MT5_LAUNCH_COMMAND_required_on_Linux")

        return cls
