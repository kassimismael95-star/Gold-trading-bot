
"""Authenticated API client for the Gold Scalper Oracle execution agent."""

import math
import os
import re
import socket
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

import requests


AGENT_ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,80}")


class APIClient:
    def __init__(self, base_url, bootstrap_secret="", timeout=15):
        base_url = str(base_url or "").strip().rstrip("/")
        parsed = urlsplit(base_url)

        if parsed.scheme not in ("https", "http") or not parsed.netloc:
            raise ValueError("A valid HTTP or HTTPS API_BASE_URL is required")

        if parsed.username or parsed.password:
            raise ValueError("API_BASE_URL_must_not_contain_credentials")

        if parsed.query or parsed.fragment:
            raise ValueError("API_BASE_URL_must_not_contain_query_or_fragment")

        # Permit HTTP only for local development.
        hostname = (parsed.hostname or "").lower()
        local_hosts = {"localhost", "127.0.0.1", "::1"}

        if parsed.scheme == "http" and hostname not in local_hosts:
            raise ValueError("HTTPS_required_for_remote_API")

        try:
            timeout = float(timeout)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("invalid_API_timeout") from exc

        if not math.isfinite(timeout) or not 1 <= timeout <= 120:
            raise ValueError("API_timeout_must_be_between_1_and_120_seconds")

        self.base_url = base_url
        self.timeout = timeout
        self.agent_id = None
        self.bootstrap_secret = str(bootstrap_secret or "").strip()

        self.session = requests.Session()
        self.session.headers.update({
            "Accept": "application/json",
            "Content-Type": "application/json",
        })

    @staticmethod
    def _validate_agent_id(agent_id):
        agent_id = str(agent_id or "").strip()

        if not AGENT_ID_PATTERN.fullmatch(agent_id):
            raise ValueError("invalid_agent_id")

        return agent_id

    @staticmethod
    def _validate_account_id(account_id):
        if isinstance(account_id, bool):
            raise ValueError("invalid_account_id")

        try:
            numeric = int(account_id)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("invalid_account_id") from exc

        try:
            if float(account_id) != numeric:
                raise ValueError("invalid_account_id")
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("invalid_account_id") from exc

        if numeric <= 0:
            raise ValueError("invalid_account_id")

        return numeric

    def _request(self, method, path, **kwargs):
        """Send an authenticated request and require a JSON object."""
        if not isinstance(path, str) or not path.startswith("/"):
            raise ValueError("API_path_must_start_with_slash")

        if (
            "://" in path
            or path.startswith("//")
            or "\\" in path
            or "\r" in path
            or "\n" in path
        ):
            raise ValueError("invalid_API_path")

        if ".." in path.split("/"):
            raise ValueError("API_path_traversal_not_allowed")

        kwargs.setdefault("timeout", self.timeout)

        try:
            response = self.session.request(
                method,
                self.base_url + path,
                allow_redirects=False,
                **kwargs,
            )
        except requests.Timeout as exc:
            raise RuntimeError("API_request_timed_out") from exc
        except requests.RequestException as exc:
            raise RuntimeError("API_connection_failed") from exc

        if 300 <= response.status_code < 400:
            raise RuntimeError("unexpected_API_redirect")

        try:
            response.raise_for_status()
        except requests.HTTPError as exc:
            raise RuntimeError(
                f"API_request_failed_status_{response.status_code}"
            ) from exc

        try:
            result = response.json()
        except ValueError as exc:
            raise RuntimeError("API_returned_invalid_JSON") from exc

        if not isinstance(result, dict):
            raise RuntimeError("API_returned_unexpected_response_format")

        return result

    @staticmethod
    def _write_secret_atomically(secret_path, secret):
        """Write the agent secret with private permissions and atomic replace."""
        secret_path = Path(secret_path)

        if secret_path.is_symlink():
            raise ValueError("agent_secret_file_must_not_be_a_symlink")

        parent = secret_path.parent

        if parent.is_symlink():
            raise ValueError("agent_secret_directory_must_not_be_a_symlink")

        parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(parent, 0o700)

        descriptor, temporary_path = tempfile.mkstemp(
            prefix=".agent-secret-",
            suffix=".tmp",
            dir=str(parent),
        )

        try:
            os.fchmod(descriptor, 0o600)

            with os.fdopen(
                descriptor,
                "w",
                encoding="utf-8",
            ) as handle:
                handle.write(secret)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())

            if secret_path.is_symlink():
                raise ValueError(
                    "agent_secret_file_must_not_be_a_symlink"
                )

            os.replace(temporary_path, secret_path)
            os.chmod(secret_path, 0o600)

            directory_fd = os.open(parent, os.O_RDONLY)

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

    def ensure_agent_secret(
        self,
        agent_id,
        workspace,
        bootstrap_secret,
        configured_secret="",
    ):
        """Load an enrolled agent secret or securely enroll a new agent."""
        agent_id = self._validate_agent_id(agent_id)

        self.agent_id = agent_id

        secret = str(configured_secret or "").strip()

        workspace_path = Path(workspace).expanduser().absolute()

        if workspace_path.is_symlink():
            raise ValueError("agent_workspace_must_not_be_a_symlink")

        workspace_path.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(workspace_path, 0o700)

        secret_path = workspace_path / ".agent-secret"

        if not secret and secret_path.exists():
            if secret_path.is_symlink() or not secret_path.is_file():
                raise ValueError("agent_secret_file_invalid")

            secret_stat = secret_path.stat()

            if secret_stat.st_mode & 0o077:
                raise PermissionError(
                    "agent_secret_file_permissions_are_not_private"
                )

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

            try:
                response = enrollment_session.post(
                    self.base_url + "/api/agent/register",
                    json={
                        "agent_id": agent_id,
                        "hostname": socket.gethostname()[:120],
                    },
                    timeout=self.timeout,
                    allow_redirects=False,
                )
            except requests.Timeout as exc:
                raise RuntimeError(
                    "agent_enrollment_timed_out"
                ) from exc
            except requests.RequestException as exc:
                raise RuntimeError(
                    "agent_enrollment_connection_failed"
                ) from exc
            finally:
                enrollment_session.close()

            if 300 <= response.status_code < 400:
                raise RuntimeError("unexpected_agent_enrollment_redirect")

            try:
                response.raise_for_status()
            except requests.HTTPError as exc:
                raise RuntimeError(
                    f"agent_enrollment_failed_status_{response.status_code}"
                ) from exc

            try:
                result = response.json()
            except ValueError as exc:
                raise RuntimeError(
                    "agent_enrollment_returned_invalid_JSON"
                ) from exc

            if not isinstance(result, dict):
                raise RuntimeError(
                    "agent_enrollment_returned_invalid_response"
                )

            secret = str(result.get("agent_secret") or "").strip()

            if not secret:
                raise RuntimeError(
                    "agent_enrollment_did_not_return_secret"
                )

            self._write_secret_atomically(secret_path, secret)

        if not secret:
            raise RuntimeError("agent_secret_missing")

        self.session.headers.update({
            "X-Agent-ID": agent_id,
            "X-Agent-Secret": secret,
        })

        return True

    def heartbeat(self, agent_id, hostname, metrics=None):
        """Report agent health and available execution capacity."""
        agent_id = self._validate_agent_id(agent_id)

        if agent_id != self.agent_id:
            raise ValueError("agent_identity_mismatch")

        if metrics is not None and not isinstance(metrics, dict):
            raise ValueError("agent_metrics_must_be_an_object")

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
        agent_id = self._validate_agent_id(agent_id)

        if agent_id != self.agent_id:
            raise ValueError("agent_identity_mismatch")

        result = self._request(
            "GET",
            "/api/agent/accounts",
            params={"agent_id": agent_id},
        )

        accounts = result.get("accounts", [])

        if not isinstance(accounts, list):
            raise RuntimeError("API_returned_invalid_accounts_list")

        return accounts

    def credentials(self, agent_id, account_id):
        """Retrieve credentials for an account assigned to this agent."""
        agent_id = self._validate_agent_id(agent_id)

        if agent_id != self.agent_id:
            raise ValueError("agent_identity_mismatch")

        account_id = self._validate_account_id(account_id)

        result = self._request(
            "GET",
            f"/api/agent/accounts/{account_id}/credentials",
            params={"agent_id": agent_id},
        )

        if not isinstance(result, dict):
            raise RuntimeError("API_returned_invalid_credentials_response")

        return result

    def close(self):
        """Close the underlying HTTP connection pool."""
        self.session.close()
