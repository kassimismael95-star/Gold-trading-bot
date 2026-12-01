
"""
Adaptive risk and position intelligence for Gold Scalper AI.

The RiskEngine:
- Preserves the existing allow_entry(...) interface.
- Enforces configured hard position capacity and available margin.
- Does not add spread-intelligence or cost-ratio filters to entries.
- Does not use an independent fixed drawdown breaker.
- Manages individual position protection.
- Never moves a protective stop in a greater-risk direction.

Each account should have its own RiskEngine instance.

Broker execution constraints remain authoritative. All requested
protection changes must be verified against the broker.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from math import inf, isfinite
from numbers import Integral
from typing import Optional


class PositionAction(str, Enum):
    HOLD = "HOLD"
    MODIFY_PROTECTION = "MODIFY_PROTECTION"
    CLOSE = "CLOSE"


@dataclass(frozen=True)
class MarketState:
    momentum: float
    reversal_strength: float
    continuation_strength: float
    expected_move_usd: float
    execution_cost_usd: float
    volatility_usd: float

    def __post_init__(self) -> None:
        fields = (
            "momentum",
            "reversal_strength",
            "continuation_strength",
            "expected_move_usd",
            "execution_cost_usd",
            "volatility_usd",
        )

        for name in fields:
            try:
                value = float(getattr(self, name))
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError(
                    f"{name} must be numeric"
                ) from exc

            if not isfinite(value):
                raise ValueError(
                    f"{name} must be finite"
                )

            object.__setattr__(self, name, value)

        if not -10.0 <= self.momentum <= 10.0:
            raise ValueError(
                "momentum must be between -10 and 10"
            )

        if not 0.0 <= self.reversal_strength <= 1.0:
            raise ValueError(
                "reversal_strength must be between 0 and 1"
            )

        if not 0.0 <= self.continuation_strength <= 1.0:
            raise ValueError(
                "continuation_strength must be between 0 and 1"
            )

        if self.expected_move_usd < 0.0:
            raise ValueError(
                "expected_move_usd cannot be negative"
            )

        if self.execution_cost_usd < 0.0:
            raise ValueError(
                "execution_cost_usd cannot be negative"
            )

        if self.volatility_usd < 0.0:
            raise ValueError(
                "volatility_usd cannot be negative"
            )


@dataclass(frozen=True)
class PositionState:
    position_id: int
    direction: str
    volume: float
    entry_price: float
    current_price: float
    profit_usd: float
    peak_profit_usd: float
    stop_loss: Optional[float]
    take_profit: Optional[float]
    usd_per_price_unit_per_lot: float

    def __post_init__(self) -> None:
        direction = str(self.direction).strip().upper()

        if direction not in ("BUY", "SELL"):
            raise ValueError(
                "direction must be BUY or SELL"
            )

        object.__setattr__(self, "direction", direction)

        if isinstance(self.position_id, bool):
            raise ValueError(
                "position_id must be a valid positive integer"
            )

        try:
            position_id = int(self.position_id)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(
                "position_id must be a valid positive integer"
            ) from exc

        if position_id <= 0:
            raise ValueError(
                "position_id must be greater than zero"
            )

        object.__setattr__(self, "position_id", position_id)

        numeric_fields = (
            "volume",
            "entry_price",
            "current_price",
            "profit_usd",
            "peak_profit_usd",
            "usd_per_price_unit_per_lot",
        )

        for name in numeric_fields:
            try:
                value = float(getattr(self, name))
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError(
                    f"{name} must be numeric"
                ) from exc

            if not isfinite(value):
                raise ValueError(
                    f"{name} must be finite"
                )

            object.__setattr__(self, name, value)

        if self.volume <= 0.0:
            raise ValueError(
                "volume must be greater than zero"
            )

        if self.entry_price <= 0.0 or self.current_price <= 0.0:
            raise ValueError(
                "Prices must be greater than zero"
            )

        if self.peak_profit_usd < 0.0:
            raise ValueError(
                "peak_profit_usd cannot be negative"
            )

        if self.usd_per_price_unit_per_lot <= 0.0:
            raise ValueError(
                "usd_per_price_unit_per_lot must be positive"
            )

        for name in ("stop_loss", "take_profit"):
            value = getattr(self, name)

            if value is None:
                continue

            try:
                value = float(value)
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError(
                    f"{name} must be numeric or None"
                ) from exc

            if not isfinite(value) or value <= 0.0:
                raise ValueError(
                    f"{name} must be a finite positive price or None"
                )

            object.__setattr__(self, name, value)


@dataclass(frozen=True)
class PositionDecision:
    action: PositionAction
    reason: str
    desired_stop_loss: Optional[float]
    desired_take_profit: Optional[float]
    lock_profit_usd: float
    estimated_remaining_reward_usd: float


class RiskEngine:
    """
    Adaptive entry-capacity and position-protection engine.

    drawdown_limit and max_cost_ratio are retained for compatibility
    with existing callers.

    Neither setting independently blocks entries or closes positions.
    Entry capacity and required margin remain enforced.
    """

    def __init__(
        self,
        drawdown_limit: float = 35.0,
        max_positions: int = 18,
        max_cost_ratio: float = 0.30,
        base_stop_loss_usd: float = 2.00,
        base_take_profit_usd: float = 2.20,
        min_stop_loss_usd: float = 1.50,
        max_stop_loss_usd: float = 3.00,
        min_take_profit_usd: float = 1.80,
        max_take_profit_usd: float = 3.50,
        reversal_close_strength: float = 0.85,
        profit_lock_start_usd: float = 0.50,
        profit_lock_fraction: float = 0.60,
        minimum_reward_cost_ratio: float = 1.0,
    ) -> None:
        self.drawdown_limit = float(drawdown_limit)

        if isinstance(max_positions, bool) or not isinstance(
            max_positions, Integral
        ):
            raise ValueError(
                "max_positions must be an integer"
            )

        self.max_positions = int(max_positions)
        self.max_cost_ratio = float(max_cost_ratio)

        self.base_stop_loss_usd = float(base_stop_loss_usd)
        self.base_take_profit_usd = float(base_take_profit_usd)

        self.min_stop_loss_usd = float(min_stop_loss_usd)
        self.max_stop_loss_usd = float(max_stop_loss_usd)

        self.min_take_profit_usd = float(min_take_profit_usd)
        self.max_take_profit_usd = float(max_take_profit_usd)

        self.reversal_close_strength = float(
            reversal_close_strength
        )

        self.profit_lock_start_usd = float(
            profit_lock_start_usd
        )

        self.profit_lock_fraction = float(
            profit_lock_fraction
        )

        self.minimum_reward_cost_ratio = float(
            minimum_reward_cost_ratio
        )

        self._validate_configuration()

    def _validate_configuration(self) -> None:
        settings = (
            self.drawdown_limit,
            self.max_cost_ratio,
            self.base_stop_loss_usd,
            self.base_take_profit_usd,
            self.min_stop_loss_usd,
            self.max_stop_loss_usd,
            self.min_take_profit_usd,
            self.max_take_profit_usd,
            self.reversal_close_strength,
            self.profit_lock_start_usd,
            self.profit_lock_fraction,
            self.minimum_reward_cost_ratio,
        )

        if not all(isfinite(value) for value in settings):
            raise ValueError(
                "RiskEngine configuration must be finite"
            )

        if self.drawdown_limit < 0.0:
            raise ValueError(
                "drawdown_limit cannot be negative"
            )

        if self.max_positions < 1:
            raise ValueError(
                "max_positions must be at least 1"
            )

        if self.max_cost_ratio < 0.0:
            raise ValueError(
                "max_cost_ratio cannot be negative"
            )

        if self.min_stop_loss_usd <= 0.0:
            raise ValueError(
                "min_stop_loss_usd must be positive"
            )

        if self.max_stop_loss_usd < self.min_stop_loss_usd:
            raise ValueError(
                "Invalid stop-loss range"
            )

        if not (
            self.min_stop_loss_usd
            <= self.base_stop_loss_usd
            <= self.max_stop_loss_usd
        ):
            raise ValueError(
                "base_stop_loss_usd must be inside the configured range"
            )

        if self.min_take_profit_usd <= 0.0:
            raise ValueError(
                "min_take_profit_usd must be positive"
            )

        if self.max_take_profit_usd < self.min_take_profit_usd:
            raise ValueError(
                "Invalid take-profit range"
            )

        if not (
            self.min_take_profit_usd
            <= self.base_take_profit_usd
            <= self.max_take_profit_usd
        ):
            raise ValueError(
                "base_take_profit_usd must be inside the configured range"
            )

        if not 0.0 <= self.reversal_close_strength <= 1.0:
            raise ValueError(
                "reversal_close_strength must be between 0 and 1"
            )

        if self.profit_lock_start_usd < 0.0:
            raise ValueError(
                "profit_lock_start_usd cannot be negative"
            )

        if not 0.0 <= self.profit_lock_fraction <= 1.0:
            raise ValueError(
                "profit_lock_fraction must be between 0 and 1"
            )

        if self.minimum_reward_cost_ratio < 0.0:
            raise ValueError(
                "minimum_reward_cost_ratio cannot be negative"
            )

    @staticmethod
    def _cost_ratio(
        spread: float,
        commission: float,
        expected_move: float,
    ) -> float:
        """
        Informational execution-cost ratio.

        This calculation is not used as an entry blocker.
        """
        values = (spread, commission, expected_move)

        try:
            spread, commission, expected_move = (
                float(value) for value in values
            )
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(
                "Execution-cost values must be numeric"
            ) from exc

        if not all(
            isfinite(value)
            for value in (spread, commission, expected_move)
        ):
            raise ValueError(
                "Execution-cost values must be finite"
            )

        if spread < 0.0 or commission < 0.0:
            raise ValueError(
                "Execution costs cannot be negative"
            )

        if expected_move <= 0.0:
            return inf

        return (spread + commission) / expected_move

    def allow_entry(
        self,
        initial_equity: float,
        equity: float,
        open_count: int,
        free_margin: float,
        required_margin: float,
        spread: float,
        commission: float,
        expected_move: float,
    ) -> bool:
        """
        Preserve the original allow_entry(...) interface.

        Enforces:
        - Configured hard position capacity.
        - Availability of required margin.

        Does not:
        - Add a spread or execution-cost entry filter.
        - Apply an independent percentage drawdown breaker.
        - Change the original signal or confidence calculation.

        initial_equity, equity, spread, commission and expected_move
        remain accepted for compatibility with existing callers.
        """

        # Compatibility parameters are intentionally not used as
        # independent entry filters.
        _ = (
            initial_equity,
            equity,
            spread,
            commission,
            expected_move,
        )

        if isinstance(open_count, bool) or not isinstance(
            open_count, Integral
        ):
            return False

        if open_count < 0:
            return False

        try:
            free_margin = float(free_margin)
            required_margin = float(required_margin)
        except (TypeError, ValueError, OverflowError):
            return False

        if not isfinite(free_margin) or not isfinite(required_margin):
            return False

        if free_margin < 0.0 or required_margin < 0.0:
            return False

        if open_count >= self.max_positions:
            return False

        if required_margin > free_margin:
            return False

        return True

    @staticmethod
    def _money_to_price_distance(
        money: float,
        volume: float,
        contract_value: float,
    ) -> float:
        money = float(money)
        volume = float(volume)
        contract_value = float(contract_value)

        if not all(
            isfinite(value)
            for value in (money, volume, contract_value)
        ):
            raise ValueError(
                "Money conversion values must be finite"
            )

        denominator = volume * contract_value

        if denominator <= 0.0:
            raise ValueError(
                "Invalid volume or contract value"
            )

        return max(0.0, money) / denominator

    @staticmethod
    def _directional_price(
        entry_price: float,
        direction: str,
        distance: float,
    ) -> float:
        if direction == "BUY":
            result = entry_price + distance
        elif direction == "SELL":
            result = entry_price - distance
        else:
            raise ValueError(
                "direction must be BUY or SELL"
            )

        if not isfinite(result) or result <= 0.0:
            raise ValueError(
                "Calculated protective price is invalid"
            )

        return result

    @staticmethod
    def _stop_is_more_protective(
        direction: str,
        candidate: float,
        current: Optional[float],
    ) -> bool:
        if current is None:
            return True

        if direction == "BUY":
            return candidate > current

        return candidate < current

    @staticmethod
    def _tp_is_farther_in_profit(
        direction: str,
        candidate: float,
        current: Optional[float],
    ) -> bool:
        if current is None:
            return True

        if direction == "BUY":
            return candidate > current

        return candidate < current

    @staticmethod
    def _clamp(
        value: float,
        minimum: float,
        maximum: float,
    ) -> float:
        return max(minimum, min(maximum, value))

    @staticmethod
    def _valid_stop_side(
        direction: str,
        stop_loss: float,
        current_price: float,
    ) -> bool:
        if direction == "BUY":
            return stop_loss < current_price

        return stop_loss > current_price

    @staticmethod
    def _valid_target_side(
        direction: str,
        take_profit: float,
        current_price: float,
    ) -> bool:
        if direction == "BUY":
            return take_profit > current_price

        return take_profit < current_price

    def manage_position(
        self,
        position: PositionState,
        market: MarketState,
    ) -> PositionDecision:
        """
        Evaluate one existing position.

        Returns a proposed decision only. The caller must execute
        broker actions and verify the resulting broker state.
        """
        if not isinstance(position, PositionState):
            raise TypeError(
                "position must be a PositionState"
            )

        if not isinstance(market, MarketState):
            raise TypeError(
                "market must be a MarketState"
            )

        direction = position.direction

        signed_momentum = (
            market.momentum
            if direction == "BUY"
            else -market.momentum
        )

        momentum_alignment = self._clamp(
            signed_momentum / 10.0,
            0.0,
            1.0,
        )

        continuation_score = (
            market.continuation_strength
            * momentum_alignment
        )

        reversal_against_position = market.reversal_strength

        reward_cost_ratio = (
            market.expected_move_usd / market.execution_cost_usd
            if market.execution_cost_usd > 0.0
            else inf
        )

        # Close only on a strong opposing reversal while the position
        # is profitable. This does not close baskets or other positions.
        if (
            reversal_against_position
            >= self.reversal_close_strength
            and position.profit_usd > 0.0
        ):
            return PositionDecision(
                action=PositionAction.CLOSE,
                reason=(
                    "Strong opposing reversal while position "
                    "is profitable."
                ),
                desired_stop_loss=position.stop_loss,
                desired_take_profit=position.take_profit,
                lock_profit_usd=position.profit_usd,
                estimated_remaining_reward_usd=0.0,
            )

        stop_money = self._clamp(
            self.base_stop_loss_usd,
            self.min_stop_loss_usd,
            self.max_stop_loss_usd,
        )

        target_money = self._clamp(
            self.base_take_profit_usd,
            self.min_take_profit_usd,
            self.max_take_profit_usd,
        )

        weakness = max(
            1.0 - continuation_score,
            reversal_against_position,
        )

        if weakness >= 0.70:
            stop_money *= 0.65
        elif weakness >= 0.50:
            stop_money *= 0.80

        stop_money = self._clamp(
            stop_money,
            self.min_stop_loss_usd,
            self.max_stop_loss_usd,
        )

        # Target extension remains bounded by the configured maximum.
        if (
            continuation_score >= 0.70
            and reward_cost_ratio >= self.minimum_reward_cost_ratio
            and market.expected_move_usd > target_money
        ):
            extension_factor = 1.0 + (
                continuation_score - 0.70
            ) * 2.0

            target_money *= extension_factor

        target_money = self._clamp(
            target_money,
            self.min_take_profit_usd,
            self.max_take_profit_usd,
        )

        stop_distance = self._money_to_price_distance(
            money=stop_money,
            volume=position.volume,
            contract_value=position.usd_per_price_unit_per_lot,
        )

        target_distance = self._money_to_price_distance(
            money=target_money,
            volume=position.volume,
            contract_value=position.usd_per_price_unit_per_lot,
        )

        candidate_sl = self._directional_price(
            position.entry_price,
            direction,
            -stop_distance,
        )

        candidate_tp = self._directional_price(
            position.entry_price,
            direction,
            target_distance,
        )

        lock_profit_usd = 0.0

        if position.profit_usd >= self.profit_lock_start_usd:
            lock_profit_usd = (
                max(
                    position.profit_usd,
                    position.peak_profit_usd,
                )
                * self.profit_lock_fraction
            )

            lock_distance = self._money_to_price_distance(
                money=lock_profit_usd,
                volume=position.volume,
                contract_value=position.usd_per_price_unit_per_lot,
            )

            lock_sl = self._directional_price(
                position.entry_price,
                direction,
                lock_distance,
            )

            if self._stop_is_more_protective(
                direction,
                lock_sl,
                candidate_sl,
            ):
                candidate_sl = lock_sl

        # Preserve an existing stop if it is more protective.
        if position.stop_loss is not None:
            if self._stop_is_more_protective(
                direction,
                position.stop_loss,
                candidate_sl,
            ):
                candidate_sl = position.stop_loss

        # Preserve an existing target if it is farther in profit.
        if position.take_profit is not None:
            if self._tp_is_farther_in_profit(
                direction,
                position.take_profit,
                candidate_tp,
            ):
                candidate_tp = position.take_profit

        # Do not propose a stop or target that is already on the
        # wrong side of the current market price.
        proposed_sl = (
            candidate_sl
            if self._valid_stop_side(
                direction,
                candidate_sl,
                position.current_price,
            )
            else position.stop_loss
        )

        proposed_tp = (
            candidate_tp
            if self._valid_target_side(
                direction,
                candidate_tp,
                position.current_price,
            )
            else position.take_profit
        )

        sl_changed = (
            proposed_sl is not None
            and (
                position.stop_loss is None
                or abs(proposed_sl - position.stop_loss) > 1e-9
            )
        )

        tp_changed = (
            proposed_tp is not None
            and (
                position.take_profit is None
                or abs(proposed_tp - position.take_profit) > 1e-9
            )
        )

        if sl_changed or tp_changed:
            action = PositionAction.MODIFY_PROTECTION
            reason = (
                "Adaptive protection evaluated using momentum, "
                "continuation, reversal, and profit-lock information."
            )
        else:
            action = PositionAction.HOLD
            reason = (
                "No valid protective modification is required "
                "at the current market price."
            )

        return PositionDecision(
            action=action,
            reason=reason,
            desired_stop_loss=proposed_sl,
            desired_take_profit=proposed_tp,
            lock_profit_usd=lock_profit_usd,
            estimated_remaining_reward_usd=target_money,
        )
