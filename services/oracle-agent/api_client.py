
"""Authenticated API client for the Gold Scalper Oracle execution agent."""

import os
import requests

from pathlib import Path
from urllib.parse import urlsplit


class APIClient:
    def __init__(self, base_url, bootstrap_secret="", timeout=15):
        base_url = str(base_url or "").strip().rstrip("/")

        parsed = urlsplit(base_url)

        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError("A valid HTTP or HTTPS API_BASE_URL is required")

        if parsed.username or parsed.password:
            raise ValueError("API_BASE_URL must not contain credentials")

        try:
            timeout = float(timeout)
        except (TypeError, ValueError):
            raise ValueError("API timeout must be a positive number")

        if timeout <= 0 or timeout > 120:
            raise ValueError("API timeout must be between 0 and 120 seconds")

        self.base_url = base_url
        self.session = requests.Session()
        self.session.headers.update({
            "Accept": "application/json",
            "Content-Type": "application/json",
        })

        self.bootstrap_secret = str(bootstrap_secret or "")
        self.timeout = timeout
        self.agent_id = None

    def _request(self, method, path, **kwargs):
        """Send an authenticated API request and require a JSON response."""
        if not isinstance(path, str) or not path.startswith("/"):
            raise ValueError("API path must start with '/'")

        if "://" in path or path.startswith("//"):
            raise ValueError("Absolute API URLs are not permitted")

        kwargs.setdefault("timeout", self.timeout)

        response = self.session.request(
            method,
            self.base_url + path,
            allow_redirects=False,
            **kwargs,
        )

        if 300 <= response.status_code < 400:
            raise RuntimeError("Unexpected API redirect; check API_BASE_URL")

        response.raise_for_status()

        try:
            result = response.json()
        except ValueError as exc:
            raise RuntimeError("API returned an invalid JSON response") from exc

        if not isinstance(result, dict):
            raise RuntimeError("API returned an unexpected response format")

        return result

    def ensure_agent_secret(
        self,
        agent_id,
        workspace,
        bootstrap_secret,
        configured_secret="",
    ):
        """Load an enrolled agent secret or securely enroll a new agent."""
        agent_id = str(agent_id or "").strip()

        if not agent_id or len(agent_id) > 80:
            raise ValueError("A valid agent ID is required")

        self.agent_id = agent_id

        secret = str(configured_secret or "").strip()

        secret_path = (
            Path(workspace).resolve() / ".agent-secret"
        )

        if not secret and secret_path.is_file():
            secret = secret_path.read_text(
                encoding="utf-8"
            ).strip()

        if not secret:
            bootstrap = str(bootstrap_secret or "").strip()

            if not bootstrap:
                raise RuntimeError(
                    "AGENT_SECRET_or_bootstrap_AGENT_SHARED_SECRET_required"
                )

            enrollment_session = requests.Session()
            enrollment_session.headers.update({
                "X-Agent-Secret": bootstrap,
                "Accept": "application/json",
                "Content-Type": "application/json",
            })

            response = enrollment_session.post(
                self.base_url + "/api/agent/register",
                json={
                    "agent_id": agent_id,
                    "hostname": __import__("socket").gethostname(),
                },
                timeout=self.timeout,
                allow_redirects=False,
            )

            if 300 <= response.status_code < 400:
                raise RuntimeError("Unexpected agent enrollment redirect")

            response.raise_for_status()

            try:
                result = response.json()
            except ValueError as exc:
                raise RuntimeError(
                    "Agent enrollment returned invalid JSON"
                ) from exc

            if not isinstance(result, dict):
                raise RuntimeError(
                    "Agent enrollment returned an invalid response"
                )

            secret = str(result.get("agent_secret") or "").strip()

            if not secret:
                raise RuntimeError(
                    "agent_enrollment_did_not_return_secret"
                )

            secret_path.parent.mkdir(
                parents=True,
                exist_ok=True,
            )

            file_descriptor = os.open(
                str(secret_path),
                os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
                0o600,
            )

            try:
                with os.fdopen(
                    file_descriptor,
                    "w",
                    encoding="utf-8",
                ) as handle:
                    handle.write(secret)
            except Exception:
                try:
                    os.close(file_descriptor)
                except OSError:
                    pass
                raise

            try:
                os.chmod(secret_path, 0o600)
            except OSError:
                pass

        self.session.headers.update({
            "X-Agent-ID": agent_id,
            "X-Agent-Secret": secret,
        })

        return True

    def heartbeat(self, agent_id, hostname, metrics=None):
        """Report agent health and available execution capacity."""
        if agent_id != self.agent_id:
            raise ValueError("Agent identity mismatch")

        if metrics is not None and not isinstance(metrics, dict):
            raise ValueError("Agent metrics must be an object")

        return self._request(
            "POST",
            "/api/agent/heartbeat",
            json={
                "agent_id": agent_id,
                "hostname": str(hostname or "")[:120],
                "metrics": metrics or {},
            },
        )

    def accounts(self, agent_id):
        """Retrieve accounts currently assigned to this Oracle agent."""
        if agent_id != self.agent_id:
            raise ValueError("Agent identity mismatch")

        result = self._request(
            "GET",
            "/api/agent/accounts",
            params={"agent_id": agent_id},
        )

        accounts = result.get("accounts", [])

        if not isinstance(accounts, list):
            raise RuntimeError("API returned an invalid accounts list")

        return accounts

    def credentials(self, agent_id, account_id):
        """Retrieve credentials for an account assigned to this agent."""
        if agent_id != self.agent_id:
            raise ValueError("Agent identity mismatch")

        if isinstance(account_id, bool):
            raise ValueError("Invalid account ID")

        try:
            account_id = int(account_id)
        except (TypeError, ValueError, OverflowError):
            raise ValueError("Invalid account ID")

        if account_id <= 0:
            raise ValueError("Invalid account ID")

        return self._request(
            "GET",
            f"/api/agent/accounts/{account_id}/credentials",
            params={"agent_id": agent_id},
        )

    def close(self):
        """Close the underlying HTTP connection pool."""
        self.session.close()
