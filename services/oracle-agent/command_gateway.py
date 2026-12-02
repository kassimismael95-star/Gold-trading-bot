
"""
GOLD SCALPER AI
File: services/oracle-agent/command_gateway.py

Oracle agent command communication.

Responsibilities:
    - Claim commands assigned to this agent.
    - Acknowledge command receipt.
    - Report command completion or failure.
    - Preserve account isolation.
    - Avoid silently retrying uncertain command submissions.

This module does not execute trading orders itself.
"""

from __future__ import annotations

import logging
import math
from urllib.parse import quote

import requests


log = logging.getLogger("gold-agent.command-gateway")


class CommandGatewayError(RuntimeError):
    pass


class CommandGateway:
    def __init__(
        self,
        api,
        secret,
        agent_id,
        timeout=15,
    ):
        api = str(api).strip().rstrip("/")
        secret = str(secret).strip()
        agent_id = str(agent_id).strip()

        if not api.startswith(("http://", "https://")):
            raise ValueError("API URL must use HTTP or HTTPS")

        if not secret:
            raise ValueError("Agent secret is required")

        if not agent_id:
            raise ValueError("Agent ID is required")

        try:
            timeout = float(timeout)
        except (TypeError, ValueError, OverflowError):
            raise ValueError("Timeout must be numeric")

        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("Timeout must be finite and positive")

        self.api = api
        self.agent_id = agent_id
        self.timeout = timeout

        self.headers = {
            "X-Agent-ID": agent_id,
            "X-Agent-Secret": secret,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

        self.session = requests.Session()
        self.session.headers.update(self.headers)

    # --------------------------------------------------------
    # RESPONSE VALIDATION
    # --------------------------------------------------------

    @staticmethod
    def _response_json(response, operation):
        try:
            data = response.json()
        except ValueError as exc:
            raise CommandGatewayError(
                f"{operation}: server returned invalid JSON"
            ) from exc

        if not isinstance(data, dict):
            raise CommandGatewayError(
                f"{operation}: server returned an invalid response"
            )

        return data

    def _request(self, method, path, payload=None):
        url = self.api + path

        try:
            response = self.session.request(
                method=method,
                url=url,
                json=payload,
                timeout=self.timeout,
            )

        except requests.Timeout as exc:
            raise CommandGatewayError(
                "Command request timed out; execution state may be unknown"
            ) from exc

        except requests.RequestException as exc:
            raise CommandGatewayError(
                f"Command API communication failed: {exc}"
            ) from exc

        try:
            response.raise_for_status()
        except requests.HTTPError as exc:
            raise CommandGatewayError(
                f"Command API returned HTTP {response.status_code}"
            ) from exc

        return self._response_json(
            response,
            f"{method} {path}",
        )

    # --------------------------------------------------------
    # CLAIM COMMAND
    # --------------------------------------------------------

    def claim(self, account_id=None):
        """
        Claim the next command for this agent.

        Returns the command dictionary, or None if no command
        is currently available.
        """

        if account_id is not None:
            account_id = str(account_id).strip()

            if not account_id:
                raise ValueError(
                    "account_id cannot be blank"
                )

        data = self._request(
            "POST",
            "/api/agent/commands/next",
            {
                "agent_id": self.agent_id,
                "account_id": account_id,
            },
        )

        command = data.get("command")

        if command is None:
            return None

        if not isinstance(command, dict):
            raise CommandGatewayError(
                "Server returned an invalid command"
            )

        command_id = command.get("id") or command.get("command_id")

        if command_id is None or not str(command_id).strip():
            raise CommandGatewayError(
                "Claimed command has no command ID"
            )

        command_account = command.get("account_id")

        if account_id is not None and str(command_account) != account_id:
            raise CommandGatewayError(
                "Claimed command belongs to a different account"
            )

        return command

    # --------------------------------------------------------
    # COMMAND ACKNOWLEDGEMENT
    # --------------------------------------------------------

    def acknowledge(self, command_id, account_id):
        """
        Acknowledge receipt of a claimed command.

        The backend must verify agent ownership and account scope.
        """

        return self._command_action(
            command_id,
            account_id,
            "acknowledge",
            {},
        )

    # --------------------------------------------------------
    # COMMAND COMPLETION
    # --------------------------------------------------------

    def complete(
        self,
        command_id,
        account_id,
        result=None,
    ):
        """
        Report successful command completion.

        This reports the result; it does not independently
        establish that a broker action succeeded.
        """

        if result is not None and not isinstance(result, dict):
            raise ValueError("result must be a dictionary")

        return self._command_action(
            command_id,
            account_id,
            "complete",
            {
                "result": result or {},
            },
        )

    # --------------------------------------------------------
    # COMMAND FAILURE
    # --------------------------------------------------------

    def fail(
        self,
        command_id,
        account_id,
        error,
        result=None,
    ):
        """
        Report a failed command.

        A failure report must not be treated as proof that
        an uncertain broker action was never executed.
        """

        error = str(error).strip()

        if not error:
            raise ValueError("An error description is required")

        if result is not None and not isinstance(result, dict):
            raise ValueError("result must be a dictionary")

        return self._command_action(
            command_id,
            account_id,
            "fail",
            {
                "error": error[:2000],
                "result": result or {},
            },
        )

    # --------------------------------------------------------
    # INTERNAL COMMAND ACTION
    # --------------------------------------------------------

    def _command_action(
        self,
        command_id,
        account_id,
        action,
        extra,
    ):
        command_id = str(command_id).strip()
        account_id = str(account_id).strip()

        if not command_id:
            raise ValueError("command_id is required")

        if not account_id:
            raise ValueError("account_id is required")

        if action not in {
            "acknowledge",
            "complete",
            "fail",
        }:
            raise ValueError("Unsupported command action")

        payload = {
            "agent_id": self.agent_id,
            "account_id": account_id,
            **extra,
        }

        encoded_id = quote(command_id, safe="")

        return self._request(
            "POST",
            f"/api/agent/commands/{encoded_id}/{action}",
            payload,
        )

    # --------------------------------------------------------
    # SESSION CLEANUP
    # --------------------------------------------------------

    def close(self):
        self.session.close()
