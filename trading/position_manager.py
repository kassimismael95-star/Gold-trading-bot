
import math

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional, Dict, Any


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def get_position_value(position, *names, default=None):
    """Read a value from either a dictionary or an SDK position object."""
    for name in names:
        if isinstance(position, dict):
            value = position.get(name)
        else:
            value = getattr(position, name, None)

        if value is not None:
            return value

    return default


def _required_id(value, name):
    if value is None:
        raise ValueError(f"{name} is required")

    result = str(value).strip()

    if not result or result.lower() == "none":
        raise ValueError(f"{name} is required")

    return result


def _finite_number(value, name, allow_none=False):
    if value is None and allow_none:
        return None

    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{name} must be a valid number")

    if not math.isfinite(number):
        raise ValueError(f"{name} must be finite")

    return number


@dataclass
class PositionState:
    position_id: str
    account_id: str
    symbol: str
    direction: str
    entry_price: float
    volume: float

    initial_stop_loss: Optional[float] = None
    initial_take_profit: Optional[float] = None

    current_stop_loss: Optional[float] = None
    current_take_profit: Optional[float] = None

    highest_favourable_price: Optional[float] = None
    lowest_favourable_price: Optional[float] = None

    maximum_unrealised_profit: float = 0.0
    current_unrealised_profit: float = 0.0

    momentum_state: str = "UNASSESSED"
    reversal_state: str = "UNASSESSED"
    management_state: str = "ACTIVE"

    last_modified_at: Optional[str] = None
    last_partial_close_at: Optional[str] = None
    last_management_reason: Optional[str] = None
    exit_reason: Optional[str] = None

    created_at: str = field(default_factory=utc_now)
    updated_at: str = field(default_factory=utc_now)


class PositionManager:
    """
    Tracks individual broker-confirmed positions.

    Internal identity is account_id + position_id so that
    identical broker tickets on different accounts cannot collide.

    This class:
    - Does not open positions.
    - Does not generate independent market predictions.
    - Does not alter the original entry strategy.
    - Does not execute broker operations.
    - Only confirms internal changes after broker verification.
    """

    def __init__(self):
        # Internal keys are (account_id, position_id).
        self.positions: Dict[tuple, PositionState] = {}

    @staticmethod
    def _normalise_direction(direction):
        direction = str(direction).strip().upper()

        if direction in ("BUY", "LONG"):
            return "BUY"

        if direction in ("SELL", "SHORT"):
            return "SELL"

        raise ValueError("Unsupported position direction")

    @staticmethod
    def _optional_float(value):
        return _finite_number(
            value,
            "value",
            allow_none=True
        )

    @staticmethod
    def _key(account_id, position_id):
        return (
            _required_id(account_id, "account_id"),
            _required_id(position_id, "position_id")
        )

    def _get(self, position_id, account_id=None):
        """
        Resolve a position.

        Supplying account_id is preferred.
        Legacy calls without account_id work only when the position
        ID is unique across all tracked accounts.
        """
        position_id = _required_id(position_id, "position_id")

        if account_id is not None:
            key = self._key(account_id, position_id)
            state = self.positions.get(key)

            if state is None:
                raise KeyError(
                    f"Position {position_id} is not registered "
                    f"for account {account_id}"
                )

            return state

        matches = [
            state
            for (stored_account_id, stored_position_id), state
            in self.positions.items()
            if stored_position_id == position_id
        ]

        if not matches:
            raise KeyError(
                f"Position {position_id} is not registered"
            )

        if len(matches) > 1:
            raise ValueError(
                f"Position ID {position_id} exists on multiple accounts. "
                "Supply account_id to identify the correct position."
            )

        return matches[0]

    def register_position(
        self,
        position_id,
        account_id,
        symbol,
        direction,
        entry_price,
        volume,
        stop_loss=None,
        take_profit=None
    ):
        """
        Register a broker-confirmed position.

        Re-registering an existing position:
        - Preserves its original entry price and direction.
        - Preserves initial SL and TP.
        - Preserves profit and favourable-price history.
        - Refreshes broker-reported volume and current SL/TP.

        A ticket cannot silently change account, symbol or direction.
        """
        position_id = _required_id(position_id, "position_id")
        account_id = _required_id(account_id, "account_id")

        if symbol is None or not str(symbol).strip():
            raise ValueError("symbol is required")

        symbol = str(symbol).strip()
        direction = self._normalise_direction(direction)

        entry_price = _finite_number(
            entry_price,
            "entry_price"
        )

        volume = _finite_number(volume, "volume")

        stop_loss = self._optional_float(stop_loss)
        take_profit = self._optional_float(take_profit)

        if entry_price <= 0:
            raise ValueError("Entry price must be positive")

        if volume <= 0:
            raise ValueError("Volume must be positive")

        if stop_loss is not None and stop_loss <= 0:
            raise ValueError("Stop loss must be positive")

        if take_profit is not None and take_profit <= 0:
            raise ValueError("Take profit must be positive")

        key = self._key(account_id, position_id)
        existing = self.positions.get(key)

        if existing:
            if existing.symbol != symbol:
                raise ValueError(
                    "Position symbol identity mismatch"
                )

            if existing.direction != direction:
                raise ValueError(
                    "Position direction identity mismatch"
                )

            if not math.isclose(
                existing.entry_price,
                entry_price,
                rel_tol=0.0,
                abs_tol=1e-8
            ):
                raise ValueError(
                    "Position entry price changed during reconciliation"
                )

            if existing.management_state == "CLOSED":
                raise ValueError(
                    "Cannot silently reactivate a position marked closed"
                )

            existing.volume = volume
            existing.current_stop_loss = stop_loss
            existing.current_take_profit = take_profit
            existing.updated_at = utc_now()

            return existing

        state = PositionState(
            position_id=position_id,
            account_id=account_id,
            symbol=symbol,
            direction=direction,
            entry_price=entry_price,
            volume=volume,
            initial_stop_loss=stop_loss,
            initial_take_profit=take_profit,
            current_stop_loss=stop_loss,
            current_take_profit=take_profit,
            highest_favourable_price=entry_price,
            lowest_favourable_price=entry_price
        )

        self.positions[key] = state

        return state

    def register_broker_position(self, account_id, position):
        """Register a position returned by the broker SDK."""
        position_id = get_position_value(
            position,
            "id",
            "position_id",
            "ticket"
        )

        if position_id is None:
            raise ValueError(
                "Broker position has no identifiable ID"
            )

        symbol = get_position_value(
            position,
            "symbol",
            default=""
        )

        raw_type = get_position_value(
            position,
            "type",
            "trade_type",
            "direction",
            default=""
        )

        raw_type = str(raw_type).strip().upper()

        if raw_type in (
            "0",
            "BUY",
            "LONG",
            "POSITION_TYPE_BUY"
        ):
            direction = "BUY"

        elif raw_type in (
            "1",
            "SELL",
            "SHORT",
            "POSITION_TYPE_SELL"
        ):
            direction = "SELL"

        else:
            raise ValueError(
                "Cannot determine broker position direction"
            )

        entry_price = get_position_value(
            position,
            "open_price",
            "entry_price",
            "price"
        )

        volume = get_position_value(
            position,
            "volume",
            "lots"
        )

        if entry_price is None or volume is None:
            raise ValueError(
                "Broker position is missing entry price or volume"
            )

        return self.register_position(
            position_id=position_id,
            account_id=account_id,
            symbol=symbol,
            direction=direction,
            entry_price=entry_price,
            volume=volume,
            stop_loss=get_position_value(
                position,
                "stop_loss",
                "sl"
            ),
            take_profit=get_position_value(
                position,
                "take_profit",
                "tp"
            )
        )

    def update_market_state(
        self,
        position_id,
        current_price,
        unrealised_profit,
        momentum_state=None,
        reversal_state=None,
        account_id=None
    ):
        """
        Update live market and profit information.

        This records observations only. It does not generate entries
        or execute management operations.
        """
        state = self._get(position_id, account_id)

        current_price = _finite_number(
            current_price,
            "current_price"
        )

        unrealised_profit = _finite_number(
            unrealised_profit,
            "unrealised_profit"
        )

        if current_price <= 0:
            raise ValueError("Current price must be positive")

        state.current_unrealised_profit = unrealised_profit

        state.maximum_unrealised_profit = max(
            state.maximum_unrealised_profit,
            unrealised_profit
        )

        if state.direction == "BUY":
            state.highest_favourable_price = max(
                state.highest_favourable_price or current_price,
                current_price
            )

        else:
            state.lowest_favourable_price = min(
                state.lowest_favourable_price or current_price,
                current_price
            )

        if momentum_state is not None:
            state.momentum_state = str(momentum_state)

        if reversal_state is not None:
            state.reversal_state = str(reversal_state)

        state.updated_at = utc_now()

        return state

    def create_management_plan(
        self,
        position_id,
        new_stop_loss=None,
        new_take_profit=None,
        partial_close_volume=None,
        close_position=False,
        reason=None,
        account_id=None
    ):
        """
        Validate a management proposal from the Master Controller.

        BUY stop losses may move upward, never downward.
        SELL stop losses may move downward, never upward.

        Take-profit changes are allowed in either direction.

        This method creates a plan only. It does not execute it.
        """
        state = self._get(position_id, account_id)

        if not isinstance(close_position, bool):
            raise ValueError("close_position must be a boolean")

        plan = {
            "position_id": state.position_id,
            "account_id": state.account_id,
            "symbol": state.symbol,
            "close_position": close_position,
            "partial_close_volume": None,
            "stop_loss": None,
            "take_profit": None,
            "reason": reason,
            "created_at": utc_now()
        }

        if close_position:
            plan["reason"] = (
                reason or "controller_close_decision"
            )
            return plan

        if new_stop_loss is not None:
            proposed_sl = _finite_number(
                new_stop_loss,
                "new_stop_loss"
            )

            if proposed_sl <= 0:
                raise ValueError(
                    "Stop loss must be positive"
                )

            current_sl = state.current_stop_loss

            if current_sl is None:
                plan["stop_loss"] = proposed_sl

            elif (
                state.direction == "BUY"
                and proposed_sl > current_sl
            ):
                plan["stop_loss"] = proposed_sl

            elif (
                state.direction == "SELL"
                and proposed_sl < current_sl
            ):
                plan["stop_loss"] = proposed_sl

        if new_take_profit is not None:
            proposed_tp = _finite_number(
                new_take_profit,
                "new_take_profit"
            )

            if proposed_tp <= 0:
                raise ValueError(
                    "Take profit must be positive"
                )

            plan["take_profit"] = proposed_tp

        if partial_close_volume is not None:
            partial_volume = _finite_number(
                partial_close_volume,
                "partial_close_volume"
            )

            if partial_volume <= 0:
                raise ValueError(
                    "Partial close volume must be positive"
                )

            if partial_volume >= state.volume:
                raise ValueError(
                    "Partial close must be smaller than remaining volume"
                )

            plan["partial_close_volume"] = partial_volume

        plan["reason"] = reason or "controller_management"

        return plan

    def confirm_broker_update(
        self,
        position_id,
        stop_loss=None,
        take_profit=None,
        remaining_volume=None,
        partial_close=False,
        account_id=None
    ):
        """
        Update internal state only after broker state confirms the change.

        A partial close must leave a positive, smaller remaining volume.
        """
        state = self._get(position_id, account_id)

        if not isinstance(partial_close, bool):
            raise ValueError("partial_close must be a boolean")

        validated_sl = self._optional_float(stop_loss)
        validated_tp = self._optional_float(take_profit)
        validated_volume = self._optional_float(remaining_volume)

        if validated_sl is not None and validated_sl <= 0:
            raise ValueError("Confirmed stop loss must be positive")

        if validated_tp is not None and validated_tp <= 0:
            raise ValueError("Confirmed take profit must be positive")

        if validated_volume is not None:
            if validated_volume <= 0:
                raise ValueError(
                    "Remaining volume must be positive"
                )

            if partial_close and validated_volume >= state.volume:
                raise ValueError(
                    "Confirmed partial close did not reduce volume"
                )

        if validated_sl is not None:
            state.current_stop_loss = validated_sl

        if validated_tp is not None:
            state.current_take_profit = validated_tp

        if validated_volume is not None:
            state.volume = validated_volume

        now = utc_now()

        if partial_close:
            state.last_partial_close_at = now

        state.last_modified_at = now
        state.updated_at = now

        return state

    def mark_closed(
        self,
        position_id,
        exit_reason,
        account_id=None
    ):
        """Mark a position closed only after broker confirmation."""
        state = self._get(position_id, account_id)

        state.management_state = "CLOSED"
        state.exit_reason = str(exit_reason)
        state.updated_at = utc_now()

        return state

    def remove_closed_position(
        self,
        position_id,
        account_id=None
    ):
        """Remove a position only after verified closure."""
        state = self._get(position_id, account_id)

        if state.management_state != "CLOSED":
            raise ValueError(
                "Cannot remove an unconfirmed open position"
            )

        del self.positions[
            (state.account_id, state.position_id)
        ]

        return True

    def get_position(self, position_id, account_id=None):
        return self._get(position_id, account_id)

    def get_account_positions(self, account_id):
        account_id = _required_id(account_id, "account_id")

        return {
            state.position_id: state
            for (stored_account_id, _), state in self.positions.items()
            if stored_account_id == account_id
            and state.management_state != "CLOSED"
        }

    def get_all_active_positions(self):
        return {
            (state.account_id, state.position_id): state
            for state in self.positions.values()
            if state.management_state != "CLOSED"
        }
