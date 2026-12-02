
"""Reconcile assigned accounts into isolated MT5 terminal workers."""

import logging
import math
import os
from pathlib import Path

from account_provisioner import provision
from terminal_config import write_config, write_ea_set

log = logging.getLogger(__name__)


class AccountScheduler:
    """Provision and supervise isolated MT5 terminals for assigned accounts."""

    CONFIGURATION_FIELDS = (
        "credential_version",
        "ea_token_version",
        "mode",
        "symbol",
        "live_trading_allowed",
    )

    def __init__(
        self,
        api,
        agent_id,
        workspace,
        terminal_manager,
        terminal_binary,
        ea_source=None,
    ):
        if api is None:
            raise ValueError("scheduler_api_required")

        if not isinstance(agent_id, str) or not agent_id.strip():
            raise ValueError("invalid_agent_id")

        if terminal_manager is None:
            raise ValueError("terminal_manager_required")

        self.api = api
        self.agent_id = agent_id.strip()
        self.workspace = Path(workspace).expanduser().resolve()
        self.terminals = terminal_manager
        self.terminal_binary = terminal_binary
        self.ea_source = (
            Path(ea_source).expanduser().resolve()
            if ea_source
            else None
        )

        self.accounts = {}

    @staticmethod
    def _account_id(value):
        """Normalize a positive MT5 login/account identifier."""
        if isinstance(value, bool):
            raise ValueError("invalid_account_id")

        try:
            account_id = int(value)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("invalid_account_id") from exc

        if account_id <= 0:
            raise ValueError("invalid_account_id")

        if str(value).strip() != str(account_id):
            # Accept numeric JSON values such as 12345.0 only if integral.
            try:
                numeric = float(value)
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError("invalid_account_id") from exc

            if not math.isfinite(numeric) or numeric != account_id:
                raise ValueError("invalid_account_id")

        return account_id

    @staticmethod
    def _terminal_status(status):
        """Normalize terminal status strings, enums, or status dictionaries."""
        if isinstance(status, dict):
            status = status.get("status")

        status = getattr(status, "value", status)

        if status is None:
            return "UNKNOWN"

        return str(status).strip().upper()

    @staticmethod
    def _read_previous(profile_path):
        """Read the last persisted non-secret account configuration."""
        try:
            import json

            data = json.loads(
                (profile_path / "account.json").read_text(
                    encoding="utf-8"
                )
            )

            return data if isinstance(data, dict) else {}

        except (OSError, ValueError, TypeError):
            return {}

    @classmethod
    def _configuration_changed(cls, previous, account):
        if not isinstance(previous, dict):
            previous = {}

        return any(
            previous.get(field) != account.get(field)
            for field in cls.CONFIGURATION_FIELDS
        )

    @staticmethod
    def _telemetry_positions(account):
        """Return a verified position count, or None if telemetry is unsafe."""
        if not (
            account.get("telemetry_recent") is True
            and account.get("broker_connected") is True
        ):
            return None

        raw_positions = account.get("open_positions_count")

        if isinstance(raw_positions, bool):
            return None

        try:
            numeric = float(raw_positions)
        except (TypeError, ValueError, OverflowError):
            return None

        if (
            not math.isfinite(numeric)
            or numeric < 0
            or not numeric.is_integer()
        ):
            return None

        return int(numeric)

    def _status(self, account_id):
        status = self.terminals.status(account_id)
        normalized = self._terminal_status(status)

        if normalized not in {
            "RUNNING",
            "STOPPED",
            "NOT_FOUND",
            "MISSING",
        }:
            raise RuntimeError(
                "terminal_state_unknown_refusing_reconfiguration"
            )

        return normalized

    def _install_and_compile_ea(self, terminal_root):
        """Install and compile the managed EA before terminal startup."""
        if self.ea_source is None:
            raise RuntimeError(
                "EA_SOURCE_DIR_required_refusing_terminal_launch"
            )

        if not self.ea_source.is_dir():
            raise FileNotFoundError("EA_SOURCE_DIR_not_found")

        metaeditor = os.environ.get("METAEDITOR_COMMAND", "").strip()

        if not metaeditor:
            raise RuntimeError(
                "METAEDITOR_COMMAND_required_refusing_terminal_launch"
            )

        from ea_installer import install_ea
        from ea_compiler import compile_ea

        expert_dir = Path(
            install_ea(
                str(self.ea_source),
                str(terminal_root),
                ea_name="GoldScalper",
            )
        )

        source = expert_dir / "GoldScalperEA.mq5"
        compiled = expert_dir / "GoldScalperEA.ex5"
        compile_log = expert_dir / "compile.log"

        if not source.is_file():
            raise FileNotFoundError(
                "GoldScalperEA_mq5_source_not_found"
            )

        # Remove any old compiled output so a failed build cannot reuse it.
        compiled.unlink(missing_ok=True)

        result = compile_ea(
            metaeditor,
            str(source),
            str(compile_log),
        )

        if not result.get("success") or not compiled.is_file():
            raise RuntimeError(
                "EA_compilation_failed_refusing_terminal_launch"
            )

        return expert_dir

    def refresh(self):
        """
        Refresh assigned accounts and reconcile terminal workers.

        The API assignment request is completed before any terminal changes.
        Unknown position state never qualifies an account as flat.
        """
        assignments = self.api.accounts(self.agent_id)

        if not isinstance(assignments, (list, tuple)):
            raise RuntimeError("invalid_account_assignments_response")

        active_ids = set()
        refreshed_accounts = {}

        for account in assignments:
            if not isinstance(account, dict):
                raise RuntimeError("invalid_account_assignment")

            account_id = self._account_id(account.get("id"))
            active_ids.add(account_id)

            profile_path = self.workspace / str(account_id)
            terminal_path = profile_path / "terminal"

            self.terminals.bind(account_id, terminal_path)

            status = self._status(account_id)
            running = status == "RUNNING"

            previous = self.accounts.get(account_id)

            if previous is None:
                previous = self._read_previous(profile_path)

            changed = self._configuration_changed(previous, account)
            needs_restart = running and changed

            open_positions = self._telemetry_positions(account)

            # A running terminal may only be reconfigured after an explicit
            # customer STOP and verified fresh broker telemetry showing flat.
            if needs_restart:
                stopped_requested = (
                    account.get("desired_state") == "STOPPED"
                    and account.get("entries_enabled") is False
                )

                if not stopped_requested:
                    log.warning(
                        "deferred reconfiguration: customer STOP not "
                        "confirmed account_id=%s",
                        account_id,
                    )
                    continue

                if open_positions != 0:
                    log.warning(
                        "deferred reconfiguration: account not verified flat "
                        "account_id=%s positions=%s",
                        account_id,
                        open_positions,
                    )
                    continue

            # Missing or revoked credentials must never be used to launch
            # a new terminal. Keep an existing terminal alive if its
            # position state is not safely known to be flat.
            if account.get("credential_ready") is not True:
                if running and open_positions == 0:
                    self.terminals.stop(account_id)
                    self.accounts.pop(account_id, None)

                elif running:
                    log.warning(
                        "credentials unavailable; retaining terminal for "
                        "position management account_id=%s",
                        account_id,
                    )

                else:
                    self.accounts.pop(account_id, None)

                continue

            # Already running with the exact applied configuration.
            if running and not changed:
                refreshed_accounts[account_id] = account
                continue

            secret = self.api.credentials(
                self.agent_id,
                account_id,
            )

            if not isinstance(secret, dict):
                raise RuntimeError(
                    "invalid_account_credentials_response"
                )

            required = (
                "login",
                "server",
                "password",
                "ea_token",
            )

            if not all(secret.get(key) for key in required):
                raise RuntimeError(
                    "account_credentials_incomplete_refusing_terminal_launch"
                )

            profile = provision(
                self.workspace,
                account_id,
                account,
            )

            terminal_root = self.terminals.launcher.prepare(profile)

            expert_dir = self._install_and_compile_ea(terminal_root)

            expert_rel = (
                "Experts\\GoldScalper\\GoldScalperEA.ex5"
            )

            parameters = write_ea_set(
                expert_dir,
                self.api.base_url,
                self.agent_id,
                account_id,
                secret["ea_token"],
                account.get("symbol", "AUTO"),
                risk_settings=account.get("risk_settings", {}),
                allow_live_trading=account.get(
                    "live_trading_allowed",
                    False,
                ),
                mode=account.get("mode", "demo"),
            )

            config = write_config(
                terminal_root,
                secret["login"],
                secret["server"],
                account.get("symbol", "AUTO"),
                secret["password"],
                expert_rel,
                parameters,
                allow_live_trading=account.get(
                    "live_trading_allowed",
                    False,
                ),
                mode=account.get("mode", "demo"),
            )

            try:
                if needs_restart:
                    # Flat state and explicit STOP were verified above.
                    self.terminals.stop(account_id)

                process = self.terminals.start(
                    account_id,
                    str(terminal_root),
                    str(config),
                )

                refreshed_accounts[account_id] = account

                log.info(
                    "terminal started account_id=%s pid=%s mode=%s",
                    account_id,
                    getattr(process, "pid", "unknown"),
                    account.get("mode", "demo"),
                )

            finally:
                # The transient terminal config contains the broker password.
                try:
                    Path(config).unlink(missing_ok=True)
                except OSError:
                    log.warning(
                        "could not remove transient terminal config "
                        "account_id=%s",
                        account_id,
                    )

        # Keep previously managed accounts that disappeared from this
        # assignment response. Absence alone does not prove the broker
        # account is flat, so do not stop its terminal automatically.
        for account_id, previous in list(self.accounts.items()):
            if account_id not in active_ids:
                log.warning(
                    "account absent from assignment response; retaining "
                    "existing terminal pending safe retirement "
                    "account_id=%s",
                    account_id,
                )
                refreshed_accounts[account_id] = previous

        self.accounts = refreshed_accounts

        return self.accounts
