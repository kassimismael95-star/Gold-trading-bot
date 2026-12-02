
"""
GOLD SCALPER AI
File: trading/broker_adapter.py

Direct Python-to-MT5 bridge adapter.

Architecture:
    Python trading controller
          |
          v
    MT5BridgeClient
          |
          v
    Oracle MT5 Bridge Server
          |
          v
    GoldMasterEA.mq5
          |
          v
    Broker / MT5 terminal

No MetaApi.
No external paid trading connector.

CRITICAL EXECUTION RULES:
- A command timeout means execution state is UNKNOWN.
- Never automatically resend an order after an uncertain submission.
- Reconcile actual broker positions before another order.
- Only verified terminal command states count as success or failure.
- Each bridge client belongs to exactly one account.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import time

from dataclasses import dataclass
from typing import Any, Optional
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, quote
from urllib.request import Request, urlopen


logger = logging.getLogger("gold_scalper.broker_adapter")


# ============================================================
# EXCEPTIONS
# ============================================================

class BrokerAdapterError(Exception):
    """Base exception for broker adapter failures."""


class BrokerAuthenticationError(BrokerAdapterError):
    """The Oracle bridge rejected authentication."""


class BrokerConnectionError(BrokerAdapterError):
    """The Oracle bridge could not be reached."""


class BrokerRequestError(BrokerAdapterError):
    """The Oracle bridge returned an unsuccessful response."""


class BrokerResponseError(BrokerRequestError):
    """The bridge returned an invalid or unusable response."""


class BrokerCommandTimeout(BrokerAdapterError):
    """
    A command did not reach a verified terminal state.

    The command may have executed.

    The caller MUST reconcile broker state before retrying.
    """

    def __init__(self, message, command_id=None):
        super().__init__(message)
        self.command_id = command_id


class BrokerStateUnavailable(BrokerAdapterError):
    """No usable broker snapshot is currently available."""


# ============================================================
# VALIDATION HELPERS
# ============================================================

def _finite_number(value, name, minimum=None):
    if isinstance(value, bool):
        raise ValueError(f"{name} must be numeric")

    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{name} must be numeric")

    if not math.isfinite(number):
        raise ValueError(f"{name} must be finite")

    if minimum is not None and number < minimum:
        raise ValueError(f"{name} must be at least {minimum}")

    return number


def _required_text(value, name):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} is required")

    return value.strip()


def _optional_price(value, name):
    if value is None:
        return None

    return _finite_number(value, name, minimum=0)


# ============================================================
# ACCOUNT CONNECTION CONFIGURATION
# ============================================================

@dataclass(frozen=True)
class BridgeAccountConfig:
    account_id: str
    bridge_url: str
    api_key: str
    timeout: float = 10.0

    def __post_init__(self):
        _required_text(self.account_id, "account_id")
        _required_text(self.bridge_url, "bridge_url")
        _required_text(self.api_key, "api_key")

        timeout = _finite_number(
            self.timeout,
            "timeout",
            minimum=0.000001,
        )

        if not (
            self.bridge_url.startswith("https://")
            or self.bridge_url.startswith("http://")
        ):
            raise ValueError(
                "bridge_url must use HTTP or HTTPS"
            )

        object.__setattr__(self, "timeout", timeout)


# ============================================================
# HTTP CLIENT
# ============================================================

class MT5BridgeClient:
    """
    Authenticated HTTP client for one MT5 account.

    Never share one client's credentials between accounts.
    """

    def __init__(
        self,
        account_id: str,
        bridge_url: str,
        api_key: str,
        timeout: float = 10.0,
    ):
        self.config = BridgeAccountConfig(
            account_id=account_id,
            bridge_url=bridge_url.rstrip("/"),
            api_key=api_key,
            timeout=timeout,
        )

        self.account_id = self.config.account_id
        self._closed = False

    # --------------------------------------------------------
    # INTERNAL HTTP REQUEST
    # --------------------------------------------------------

    def _request_sync(
        self,
        method: str,
        endpoint: str,
        payload: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:

        if self._closed:
            raise BrokerConnectionError(
                "Bridge client has been closed"
            )

        method = method.upper()

        if not endpoint.startswith("/"):
            endpoint = "/" + endpoint

        url = self.config.bridge_url + endpoint

        headers = {
            "Authorization": "Bearer " + self.config.api_key,
            "Accept": "application/json",
            "Cache-Control": "no-store",
        }

        data = None

        if payload is not None:
            headers["Content-Type"] = "application/json"

            try:
                data = json.dumps(
                    payload,
                    separators=(",", ":"),
                    ensure_ascii=False,
                    allow_nan=False,
                ).encode("utf-8")
            except (TypeError, ValueError) as exc:
                raise BrokerRequestError(
                    "Request payload is not valid JSON"
                ) from exc

        request = Request(
            url=url,
            data=data,
            headers=headers,
            method=method,
        )

        try:
            with urlopen(
                request,
                timeout=self.config.timeout,
            ) as response:

                raw = response.read()

                if not raw:
                    return {}

                try:
                    result = json.loads(
                        raw.decode("utf-8")
                    )
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise BrokerResponseError(
                        "Bridge returned invalid JSON"
                    ) from exc

                if not isinstance(result, dict):
                    raise BrokerResponseError(
                        "Bridge response must be a JSON object"
                    )

                return result

        except HTTPError as exc:
            response_text = ""

            try:
                response_text = exc.read().decode(
                    "utf-8",
                    errors="replace",
                )[:1000]
            except Exception:
                pass

            if exc.code == 401:
                raise BrokerAuthenticationError(
                    "Oracle bridge authentication failed"
                ) from exc

            if exc.code in (502, 503, 504):
                raise BrokerStateUnavailable(
                    f"Bridge temporarily unavailable: {response_text}"
                ) from exc

            if 500 <= exc.code <= 599:
                raise BrokerStateUnavailable(
                    f"Bridge server error HTTP {exc.code}: "
                    f"{response_text}"
                ) from exc

            raise BrokerRequestError(
                f"Bridge HTTP {exc.code}: {response_text}"
            ) from exc

        except (URLError, TimeoutError, OSError) as exc:
            raise BrokerConnectionError(
                f"Could not connect to Oracle MT5 bridge: {exc}"
            ) from exc

    async def request(
        self,
        method: str,
        endpoint: str,
        payload: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:

        if self._closed:
            raise BrokerConnectionError(
                "Bridge client has been closed"
            )

        return await asyncio.to_thread(
            self._request_sync,
            method,
            endpoint,
            payload,
        )

    # --------------------------------------------------------
    # ACCOUNT QUERY HELPERS
    # --------------------------------------------------------

    def _account_endpoint(self, endpoint: str) -> str:
        separator = "&" if "?" in endpoint else "?"

        return (
            endpoint
            + separator
            + urlencode({
                "account_id": self.account_id
            })
        )

    # --------------------------------------------------------
    # HEALTH
    # --------------------------------------------------------

    async def health_check(self) -> dict[str, Any]:

        result = await self.request(
            "GET",
            "/health",
        )

        if result.get("status") != "ok":
            raise BrokerStateUnavailable(
                "Oracle bridge health check failed"
            )

        return result

    # --------------------------------------------------------
    # ACCOUNT INFORMATION
    # --------------------------------------------------------

    async def get_account_information(self) -> dict[str, Any]:

        result = await self.request(
            "GET",
            self._account_endpoint("/account"),
        )

        if not result.get("success"):
            raise BrokerStateUnavailable(
                "Account information is unavailable"
            )

        account = result.get("account")

        if not isinstance(account, dict):
            raise BrokerStateUnavailable(
                "Invalid account snapshot"
            )

        return account

    # --------------------------------------------------------
    # OPEN POSITIONS
    # --------------------------------------------------------

    async def get_positions(self) -> list[dict[str, Any]]:

        result = await self.request(
            "GET",
            self._account_endpoint("/positions"),
        )

        if not result.get("success"):
            raise BrokerStateUnavailable(
                "Position snapshot is unavailable"
            )

        positions = result.get("positions")

        if not isinstance(positions, list):
            raise BrokerStateUnavailable(
                "Invalid position snapshot"
            )

        seen_ids = set()

        for position in positions:
            if not isinstance(position, dict):
                raise BrokerStateUnavailable(
                    "Position snapshot contains an invalid entry"
                )

            position_id = position.get("ticket")

            if position_id is None:
                position_id = position.get("position_id")

            if position_id is None:
                raise BrokerStateUnavailable(
                    "Position snapshot is missing a position ID"
                )

            position_key = str(position_id)

            if position_key in seen_ids:
                raise BrokerStateUnavailable(
                    "Position snapshot contains duplicate IDs"
                )

            seen_ids.add(position_key)

        return positions

    # --------------------------------------------------------
    # SYMBOL PRICE
    # --------------------------------------------------------

    async def get_symbol_price(
        self,
        symbol: str,
    ) -> dict[str, Any]:

        symbol = _required_text(symbol, "symbol")

        endpoint = "/price?" + urlencode({
            "account_id": self.account_id,
            "symbol": symbol,
        })

        result = await self.request(
            "GET",
            endpoint,
        )

        if not result.get("success"):
            raise BrokerStateUnavailable(
                f"Price unavailable for {symbol}"
            )

        price = result.get("price")

        if not isinstance(price, dict):
            raise BrokerStateUnavailable(
                "Invalid price snapshot"
            )

        try:
            bid = _finite_number(price.get("bid"), "bid", 0.0000001)
            ask = _finite_number(price.get("ask"), "ask", 0.0000001)
        except ValueError as exc:
            raise BrokerStateUnavailable(
                "Invalid bid/ask values"
            ) from exc

        if ask < bid:
            raise BrokerStateUnavailable(
                "Broker returned ask below bid"
            )

        return {
            "symbol": symbol,
            "bid": bid,
            "ask": ask,
            "last": price.get("last"),
            "time_msc": price.get("time_msc"),
            "updated_at": result.get("updated_at"),
        }

    # --------------------------------------------------------
    # FULL BROKER SNAPSHOT
    # --------------------------------------------------------

    async def get_broker_snapshot(
        self,
        symbol: Optional[str] = None,
    ) -> dict[str, Any]:

        results = await asyncio.gather(
            self.get_account_information(),
            self.get_positions(),
            return_exceptions=True,
        )

        account, positions = results

        if isinstance(account, BaseException):
            raise BrokerStateUnavailable(
                "Could not obtain account information"
            ) from account

        if isinstance(positions, BaseException):
            raise BrokerStateUnavailable(
                "Could not obtain open positions"
            ) from positions

        snapshot = {
            "account_id": self.account_id,
            "account": account,
            "positions": positions,
        }

        if symbol:
            snapshot["price"] = await self.get_symbol_price(symbol)

        return snapshot

    # --------------------------------------------------------
    # SUBMIT COMMAND
    # --------------------------------------------------------

    async def send_command(
        self,
        command: dict[str, Any],
    ) -> str:

        if not isinstance(command, dict):
            raise ValueError("command must be a dictionary")

        if not command:
            raise ValueError("command cannot be empty")

        payload = {
            "account_id": self.account_id,
            "command": dict(command),
        }

        try:
            result = await self.request(
                "POST",
                "/commands",
                payload,
            )

        except asyncio.CancelledError as exc:
            # The HTTP worker may still finish after cancellation.
            raise BrokerCommandTimeout(
                "Command submission was cancelled. "
                "Execution state is unknown. Reconcile broker "
                "positions before retrying."
            ) from exc

        except (
            BrokerConnectionError,
            BrokerStateUnavailable,
            BrokerResponseError,
        ) as exc:
            raise BrokerCommandTimeout(
                "Command submission outcome is unknown. "
                "Do not resend. Reconcile broker positions first."
            ) from exc

        command_id = result.get("command_id")

        if command_id is None or str(command_id).strip() == "":
            raise BrokerCommandTimeout(
                "Bridge response did not contain a command ID. "
                "Submission outcome is unknown. Reconcile broker "
                "positions before retrying."
            )

        return str(command_id)

    # --------------------------------------------------------
    # COMMAND RESULT
    # --------------------------------------------------------

    async def get_command_result(
        self,
        command_id: str,
    ) -> dict[str, Any]:

        command_id = _required_text(command_id, "command_id")

        endpoint = "/commands/" + quote(command_id, safe="")

        result = await self.request(
            "GET",
            endpoint,
        )

        if result.get("account_id") != self.account_id:
            raise BrokerRequestError(
                "Command account does not match this client"
            )

        return result

    # --------------------------------------------------------
    # WAIT FOR COMMAND
    # --------------------------------------------------------

    async def execute_and_wait(
        self,
        command: dict[str, Any],
        timeout: float = 30.0,
        poll_interval: float = 0.25,
    ) -> dict[str, Any]:

        timeout = _finite_number(
            timeout,
            "timeout",
            0.000001,
        )

        poll_interval = _finite_number(
            poll_interval,
            "poll_interval",
            0.000001,
        )

        command_id = await self.send_command(command)

        deadline = time.monotonic() + timeout

        while time.monotonic() < deadline:

            try:
                result = await self.get_command_result(command_id)

            except asyncio.CancelledError as exc:
                raise BrokerCommandTimeout(
                    "Waiting for command was cancelled. "
                    "Command execution state is unknown.",
                    command_id=command_id,
                ) from exc

            except (
                BrokerConnectionError,
                BrokerStateUnavailable,
                BrokerResponseError,
            ) as exc:
                raise BrokerCommandTimeout(
                    "Could not verify command result. "
                    "Execution state is unknown. Reconcile broker "
                    "positions before retrying.",
                    command_id=command_id,
                ) from exc

            status = str(result.get("status", "")).lower()

            if status == "complete":
                return {
                    "success": True,
                    "command_id": command_id,
                    "status": status,
                    "result": result.get("result"),
                }

            if status in ("failed", "rejected", "cancelled"):
                return {
                    "success": False,
                    "command_id": command_id,
                    "status": status,
                    "error": result.get("error"),
                    "result": result.get("result"),
                }

            await asyncio.sleep(
                min(poll_interval, max(0, deadline - time.monotonic()))
            )

        raise BrokerCommandTimeout(
            "Command did not reach a verified terminal state. "
            "Reconcile broker positions before retrying.",
            command_id=command_id,
        )

    # --------------------------------------------------------
    # ORDER OPENING
    # --------------------------------------------------------

    async def open_market_position(
        self,
        symbol: str,
        direction: str,
        volume: float,
        stop_loss: Optional[float] = None,
        take_profit: Optional[float] = None,
        position_number: Optional[int] = None,
        comment: Optional[str] = None,
    ) -> dict[str, Any]:

        symbol = _required_text(symbol, "symbol")
        direction = _required_text(direction, "direction").upper()

        if direction not in ("BUY", "SELL"):
            raise ValueError("direction must be BUY or SELL")

        volume = _finite_number(volume, "volume", 0.0000001)

        stop_loss = _optional_price(stop_loss, "stop_loss")
        take_profit = _optional_price(take_profit, "take_profit")

        if position_number is not None:
            if isinstance(position_number, bool):
                raise ValueError("position_number must be an integer")

            try:
                number = int(position_number)
            except (TypeError, ValueError, OverflowError):
                raise ValueError("position_number must be an integer")

            if number != position_number or number < 1:
                raise ValueError("position_number must be positive")

            position_number = number

        if comment is not None:
            comment = _required_text(comment, "comment")

        command = {
            "action": "open_market_position",
            "symbol": symbol,
            "direction": direction,
            "volume": volume,
            "stop_loss": stop_loss,
            "take_profit": take_profit,
            "position_number": position_number,
            "comment": comment,
        }

        return await self.execute_and_wait(command)

    # --------------------------------------------------------
    # MODIFY POSITION
    # --------------------------------------------------------

    async def modify_position(
        self,
        position_id: int | str,
        stop_loss: Optional[float] = None,
        take_profit: Optional[float] = None,
    ) -> dict[str, Any]:

        position_id = _required_text(
            str(position_id),
            "position_id",
        )

        stop_loss = _optional_price(stop_loss, "stop_loss")
        take_profit = _optional_price(take_profit, "take_profit")

        if stop_loss is None and take_profit is None:
            raise ValueError(
                "At least one of stop_loss or take_profit is required"
            )

        command = {
            "action": "modify_position",
            "position_id": position_id,
            "stop_loss": stop_loss,
            "take_profit": take_profit,
        }

        return await self.execute_and_wait(command)

    # --------------------------------------------------------
    # CLOSE POSITION
    # --------------------------------------------------------

    async def close_position(
        self,
        position_id: int | str,
    ) -> dict[str, Any]:

        position_id = _required_text(
            str(position_id),
            "position_id",
        )

        command = {
            "action": "close_position",
            "position_id": position_id,
        }

        return await self.execute_and_wait(command)

    # --------------------------------------------------------
    # PARTIAL CLOSE
    # --------------------------------------------------------

    async def partially_close_position(
        self,
        position_id: int | str,
        volume: float,
    ) -> dict[str, Any]:

        position_id = _required_text(
            str(position_id),
            "position_id",
        )

        volume = _finite_number(
            volume,
            "volume",
            0.0000001,
        )

        command = {
            "action": "partial_close",
            "position_id": position_id,
            "volume": volume,
        }

        return await self.execute_and_wait(command)

    # --------------------------------------------------------
    # GENERIC ACTION ROUTER
    # --------------------------------------------------------

    async def execute_action(
        self,
        action: dict[str, Any],
    ) -> dict[str, Any]:

        if not isinstance(action, dict):
            raise ValueError("action must be a dictionary")

        action_type = (
            action.get("action")
            or action.get("type")
        )

        if action_type == "open_market_position":
            return await self.open_market_position(
                symbol=action["symbol"],
                direction=action["direction"],
                volume=action["volume"],
                stop_loss=action.get("stop_loss"),
                take_profit=action.get("take_profit"),
                position_number=action.get("position_number"),
                comment=action.get("comment"),
            )

        if action_type == "modify_position":
            return await self.modify_position(
                position_id=action["position_id"],
                stop_loss=action.get("stop_loss"),
                take_profit=action.get("take_profit"),
            )

        if action_type == "close_position":
            return await self.close_position(
                position_id=action["position_id"],
            )

        if action_type == "partial_close":
            return await self.partially_close_position(
                position_id=action["position_id"],
                volume=action["volume"],
            )

        raise ValueError(
            f"Unsupported broker action: {action_type}"
        )

    # --------------------------------------------------------
    # CLIENT SHUTDOWN
    # --------------------------------------------------------

    async def close(self):
        self._closed = True


# ============================================================
# MULTI-ACCOUNT ADAPTER REGISTRY
# ============================================================

class MetaTraderBrokerAdapter:
    """
    Maintains isolated bridge clients for multiple MT5 accounts.

    The class name is retained for compatibility with existing
    imports. It does not use MetaApi.
    """

    def __init__(self):
        self._clients: dict[str, MT5BridgeClient] = {}
        self._registry_lock = asyncio.Lock()

    async def register_account(
        self,
        account_id: str,
        bridge_url: str,
        api_key: str,
        timeout: float = 10.0,
    ) -> MT5BridgeClient:

        account_id = _required_text(account_id, "account_id")

        async with self._registry_lock:
            existing = self._clients.get(account_id)

            if existing is not None:
                await existing.close()

            client = MT5BridgeClient(
                account_id=account_id,
                bridge_url=bridge_url,
                api_key=api_key,
                timeout=timeout,
            )

            self._clients[account_id] = client

            return client

    async def get_account_client(
        self,
        account_id: str,
    ) -> MT5BridgeClient:

        account_id = _required_text(account_id, "account_id")

        client = self._clients.get(account_id)

        if client is None:
            raise BrokerConnectionError(
                f"No MT5 bridge registered for account {account_id}"
            )

        return client

    async def remove_account(self, account_id: str):

        async with self._registry_lock:
            client = self._clients.pop(account_id, None)

            if client is not None:
                await client.close()

    async def health_check(self, account_id: str):
        client = await self.get_account_client(account_id)
        return await client.health_check()

    async def get_positions(self, account_id: str):
        client = await self.get_account_client(account_id)
        return await client.get_positions()

    async def get_account_information(self, account_id: str):
        client = await self.get_account_client(account_id)
        return await client.get_account_information()

    async def get_symbol_price(self, account_id: str, symbol: str):
        client = await self.get_account_client(account_id)
        return await client.get_symbol_price(symbol)

    async def get_broker_snapshot(
        self,
        account_id: str,
        symbol: Optional[str] = None,
    ):
        client = await self.get_account_client(account_id)
        return await client.get_broker_snapshot(symbol)

    async def execute_action(
        self,
        account_id: str,
        action: dict[str, Any],
    ):
        client = await self.get_account_client(account_id)
        return await client.execute_action(action)

    async def close(self):

        async with self._registry_lock:
            clients = list(self._clients.values())
            self._clients.clear()

        await asyncio.gather(
            *(client.close() for client in clients),
            return_exceptions=True,
        )


# Compatibility alias for existing imports.
BrokerAdapter = MetaTraderBrokerAdapter
