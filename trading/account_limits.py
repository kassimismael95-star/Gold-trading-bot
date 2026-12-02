
"""
GOLD SCALPER AI
File: trading/account_limits.py

Account execution registry.

Responsibilities:
- Isolate account state.
- Track account connection state.
- Track Start/Stop state.
- Track explicit execution permissions.
- Prevent cross-account state access.
- Allow existing positions to be managed independently
  from permission to open new positions.

IMPORTANT:
- Does not decide trading strategy.
- Does not calculate lot sizes.
- Does not introduce risk-supervisor entry filters.
- Does not close positions when trading is stopped.
- Stopping new entries does not disable position management.
"""

import threading

from datetime import datetime, timezone
from typing import Dict


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def _required_text(value, name):
    if value is None:
        raise ValueError(f"{name} is required")

    result = str(value).strip()

    if not result:
        raise ValueError(f"{name} is required")

    return result


def _boolean(value, name):
    if not isinstance(value, bool):
        raise ValueError(f"{name} must be a boolean")

    return value


class AccountExecutionRegistry:
    """
    Maintains isolated execution permissions and state per account.

    This registry does not own broker connections or positions.
    """

    def __init__(self):
        self.accounts: Dict[str, dict] = {}
        self.lock = threading.RLock()

    # ========================================================
    # ACCOUNT REGISTRATION
    # ========================================================

    def register_account(
        self,
        account_id,
        license_key,
        mt5_login,
        mt5_server,
        symbol,
    ):
        account_id = _required_text(account_id, "account_id")
        license_key = _required_text(license_key, "license_key")
        mt5_login = _required_text(mt5_login, "mt5_login")
        mt5_server = _required_text(mt5_server, "mt5_server")
        symbol = _required_text(symbol, "symbol")

        with self.lock:
            existing = self.accounts.get(account_id)

            if existing is not None:

                if existing["license_key"] != license_key:
                    raise ValueError(
                        "Account license ownership mismatch"
                    )

                # Do not reset connection, running state or execution
                # permissions during an ordinary registration update.
                existing.update({
                    "mt5_login": mt5_login,
                    "mt5_server": mt5_server,
                    "symbol": symbol,
                    "updated_at": utc_now(),
                })

                return self._public_state(existing)

            now = utc_now()

            state = {
                "account_id": account_id,
                "license_key": license_key,
                "mt5_login": mt5_login,
                "mt5_server": mt5_server,
                "symbol": symbol,

                "connected": False,
                "running": False,

                "execution_enabled": True,

                "last_connection_at": None,
                "last_started_at": None,
                "last_stopped_at": None,

                "created_at": now,
                "updated_at": now,
            }

            self.accounts[account_id] = state

            return self._public_state(state)

    # ========================================================
    # CONNECTION STATE
    # ========================================================

    def set_connection_state(
        self,
        account_id,
        connected,
    ):
        connected = _boolean(connected, "connected")

        with self.lock:
            state = self._get(account_id)

            state["connected"] = connected

            if connected:
                state["last_connection_at"] = utc_now()
            else:
                # A disconnected account cannot remain marked
                # as actively running.
                state["running"] = False

            state["updated_at"] = utc_now()

            return self._public_state(state)

    # ========================================================
    # START
    # ========================================================

    def start_account(self, account_id):
        """
        Enable new trading only when:
        - Broker connection is available.
        - Execution is enabled.

        Original strategy signals remain unchanged.
        """
        with self.lock:
            state = self._get(account_id)

            if not state["connected"]:
                raise RuntimeError(
                    "Cannot start trading while disconnected"
                )

            if not state["execution_enabled"]:
                raise RuntimeError(
                    "Execution has been disabled for this account"
                )

            state["running"] = True
            state["last_started_at"] = utc_now()
            state["updated_at"] = utc_now()

            return self._public_state(state)

    # ========================================================
    # STOP
    # ========================================================

    def stop_account(self, account_id):
        """
        Stop permission for new entries.

        Does not close existing positions.
        Existing positions can still be managed while connected
        and execution remains enabled.
        """
        with self.lock:
            state = self._get(account_id)

            state["running"] = False
            state["last_stopped_at"] = utc_now()
            state["updated_at"] = utc_now()

            return self._public_state(state)

    # ========================================================
    # EXECUTION PERMISSION
    # ========================================================

    def set_execution_enabled(
        self,
        account_id,
        enabled,
    ):
        """
        Explicitly enable or disable broker execution.

        Disabling execution also stops new entries.

        Unlike ordinary Start/Stop, disabling execution prevents
        broker management actions too. It does not close positions.
        """
        enabled = _boolean(enabled, "enabled")

        with self.lock:
            state = self._get(account_id)

            state["execution_enabled"] = enabled

            if not enabled:
                state["running"] = False
                state["last_stopped_at"] = utc_now()

            state["updated_at"] = utc_now()

            return self._public_state(state)

    # ========================================================
    # NEW POSITION PERMISSION
    # ========================================================

    def can_open_new_position(self, account_id):
        """
        Check operational permission to open a new position.

        This is not a strategy or market-condition filter.

        It must not be combined with spread, confidence,
        market-intelligence or independent risk-supervisor gates.
        """
        with self.lock:
            state = self._get(account_id)

            return bool(
                state["connected"]
                and state["running"]
                and state["execution_enabled"]
            )

    # ========================================================
    # EXISTING POSITION MANAGEMENT PERMISSION
    # ========================================================

    def can_manage_existing_positions(self, account_id):
        """
        Existing positions remain eligible for management after
        ordinary Stop, provided the broker connection is active
        and execution has not been explicitly disabled.
        """
        with self.lock:
            state = self._get(account_id)

            return bool(
                state["connected"]
                and state["execution_enabled"]
            )

    # ========================================================
    # ACCOUNT RETRIEVAL
    # ========================================================

    def get_account(self, account_id):
        with self.lock:
            state = self._get(account_id)
            return self._public_state(state)

    def get_all_accounts(self):
        with self.lock:
            return {
                account_id: self._public_state(state)
                for account_id, state in self.accounts.items()
            }

    # ========================================================
    # ACCOUNT REMOVAL
    # ========================================================

    def remove_account(self, account_id):
        """
        Remove local registry state only.

        Caller must first handle:
        - Broker connections.
        - Active positions.
        - Persistent account records.
        - Account workers and terminal resources.
        """
        account_id = _required_text(account_id, "account_id")

        with self.lock:
            state = self.accounts.get(account_id)

            if state is None:
                return False

            if state["running"]:
                raise RuntimeError(
                    "Stop the account before removing it"
                )

            if state["connected"]:
                raise RuntimeError(
                    "Disconnect the account before removing it"
                )

            del self.accounts[account_id]

            return True

    # ========================================================
    # INTERNAL LOOKUP
    # ========================================================

    def _get(self, account_id):
        account_id = _required_text(account_id, "account_id")

        state = self.accounts.get(account_id)

        if state is None:
            raise KeyError(
                f"Trading account {account_id} is not registered"
            )

        return state

    # ========================================================
    # PUBLIC STATE
    # ========================================================

    @staticmethod
    def _public_state(state):
        """
        Return a defensive copy without private credentials.
        """
        private_fields = {
            "mt5_password",
            "password",
            "metaapi_token",
            "api_token",
            "api_key",
            "bridge_token",
        }

        return {
            key: value
            for key, value in state.items()
            if key.lower() not in private_fields
        }
