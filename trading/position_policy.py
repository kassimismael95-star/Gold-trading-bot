
import math

from dataclasses import dataclass
from typing import Any, Dict, Optional


VALID_MOMENTUM_STATES = {
    "strong",
    "neutral",
    "weak",
    "reversing",
    "unknown"
}


@dataclass
class PositionAssessment:
    """
    Live assessment for one broker position.

    All values must belong to the same individual position
    and account.
    """

    position_id: str
    direction: str

    current_price: float
    entry_price: float

    current_stop_loss: Optional[float]
    current_take_profit: Optional[float]

    floating_profit: float
    maximum_floating_profit: float

    momentum_state: str
    reversal_confirmed: bool

    proposed_stop_loss: Optional[float] = None
    proposed_take_profit: Optional[float] = None

    partial_close_volume: Optional[float] = None

    confidence: Optional[float] = None
    explanation: Optional[str] = None

    # Optional so existing callers remain compatible.
    position_volume: Optional[float] = None


class PositionPolicy:
    """
    Converts an assessment into a management proposal.

    Compatible with:
    - PositionAssessment objects.
    - Position metrics dictionaries supplied by MarketIntelligence.

    It does not:
    - Generate BUY or SELL entries.
    - Change original entry calculations.
    - Invent SL/TP distances or profit thresholds.
    - Move a stop loss backwards.
    - Close unrelated positions or account baskets.
    - Execute broker operations.

    The returned dictionary uses the field names accepted by
    MarketIntelligence.evaluate_position().
    """

    @staticmethod
    def _number(value, name, allow_none=False):
        if value is None and allow_none:
            return None

        try:
            result = float(value)
        except (TypeError, ValueError, OverflowError):
            raise ValueError(f"{name} must be a valid number")

        if not math.isfinite(result):
            raise ValueError(f"{name} must be finite")

        return result

    @staticmethod
    def _normalise_direction(direction):
        direction = str(direction).strip().upper()

        if direction not in ("BUY", "SELL"):
            raise ValueError("direction must be BUY or SELL")

        return direction

    @staticmethod
    def _normalise_momentum(momentum):
        momentum = str(momentum).strip().lower()

        if momentum not in VALID_MOMENTUM_STATES:
            raise ValueError("Invalid momentum state")

        return momentum

    @staticmethod
    def _normalise_reversal(value):
        if not isinstance(value, bool):
            raise ValueError("reversal_confirmed must be a boolean")

        return value

    @classmethod
    def _from_metrics(cls, metrics):
        """
        Convert MarketIntelligence position metrics into an assessment.

        The conversion does not invent a reversal confirmation.
        Only an explicit confirmation or a confirmed reversal state
        is treated as a confirmed reversal.
        """
        if not isinstance(metrics, dict):
            raise TypeError(
                "Position metrics must be a dictionary"
            )

        reversal_state = str(
            metrics.get("reversal_state", "unknown")
        ).strip().lower()

        explicit_confirmation = metrics.get(
            "reversal_confirmed",
            False
        )

        if not isinstance(explicit_confirmation, bool):
            raise ValueError(
                "reversal_confirmed must be a boolean"
            )

        confirmed = (
            explicit_confirmation
            or reversal_state in {
                "confirmed",
                "confirmed_reversal",
                "reversal_confirmed"
            }
        )

        return PositionAssessment(
            position_id=str(metrics.get("position_id", "")),
            direction=metrics.get("direction", ""),
            current_price=metrics.get("current_price"),
            entry_price=metrics.get("entry_price"),
            current_stop_loss=metrics.get("current_stop_loss"),
            current_take_profit=metrics.get("current_take_profit"),
            floating_profit=metrics.get(
                "current_unrealised_profit",
                0.0
            ),
            maximum_floating_profit=metrics.get(
                "maximum_unrealised_profit",
                0.0
            ),
            momentum_state=metrics.get(
                "momentum_state",
                "unknown"
            ),
            reversal_confirmed=confirmed,
            proposed_stop_loss=metrics.get(
                "proposed_stop_loss"
            ),
            proposed_take_profit=metrics.get(
                "proposed_take_profit"
            ),
            partial_close_volume=metrics.get(
                "partial_close_volume"
            ),
            confidence=metrics.get("confidence"),
            explanation=metrics.get("explanation"),
            position_volume=metrics.get("volume")
        )

    def evaluate(self, assessment) -> Dict[str, Any]:
        """
        Return a management proposal for one existing position.

        The result is a proposal only. A separate controller must
        validate broker specifications, execute the operation,
        and confirm the resulting broker state.
        """
        if isinstance(assessment, dict):
            assessment = self._from_metrics(assessment)

        self._validate(assessment)

        direction = self._normalise_direction(
            assessment.direction
        )

        momentum = self._normalise_momentum(
            assessment.momentum_state
        )

        decision = {
            "momentum_state": momentum,
            "reversal_state": (
                "confirmed"
                if assessment.reversal_confirmed
                else momentum
            ),
            "stop_loss": None,
            "take_profit": None,
            "partial_close_volume": None,
            "close_position": False,
            "reason": "No management change requested"
        }

        # A confirmed reversal applies to this position only.
        # It never creates an opposite-direction entry.
        if assessment.reversal_confirmed:
            decision.update({
                "close_position": True,
                "reason": (
                    "Confirmed reversal for this position; "
                    "request individual position closure"
                )
            })

            return decision

        proposed_sl = self._safe_stop_loss(
            direction=direction,
            current_price=assessment.current_price,
            current_sl=assessment.current_stop_loss,
            proposed_sl=assessment.proposed_stop_loss
        )

        proposed_tp = self._valid_take_profit(
            direction=direction,
            current_price=assessment.current_price,
            proposed_tp=assessment.proposed_take_profit
        )

        if proposed_sl is not None:
            decision["stop_loss"] = proposed_sl

        if proposed_tp is not None:
            decision["take_profit"] = proposed_tp

        if momentum == "strong":
            decision["reason"] = (
                "Strong continuation; preserve the position "
                "and apply supplied valid protective adjustments"
            )

        elif momentum == "weak":
            decision["reason"] = (
                "Momentum weakening; apply supplied protective "
                "adjustments when valid"
            )

        elif momentum == "neutral":
            decision["reason"] = (
                "Neutral conditions; maintain the existing position"
            )

        elif momentum == "reversing":
            decision["reason"] = (
                "Reversal developing but not confirmed; "
                "retain protection and await confirmation"
            )

        else:
            decision["reason"] = (
                "Market assessment unavailable; retain broker "
                "protection and do not invent an exit signal"
            )

        partial_volume = assessment.partial_close_volume

        if partial_volume is not None:
            partial_volume = self._number(
                partial_volume,
                "partial_close_volume"
            )

            if partial_volume <= 0:
                raise ValueError(
                    "partial_close_volume must be positive"
                )

            if assessment.position_volume is not None:
                if partial_volume >= assessment.position_volume:
                    raise ValueError(
                        "Partial close must be smaller than "
                        "the remaining position volume"
                    )

            decision["partial_close_volume"] = partial_volume

            decision["reason"] += (
                "; evaluator requested a partial close"
            )

        return decision

    @classmethod
    def _safe_stop_loss(
        cls,
        direction,
        current_price,
        current_sl,
        proposed_sl
    ):
        """
        BUY stop losses may move upward, never downward.
        SELL stop losses may move downward, never upward.

        A proposed stop must also remain on the protective side
        of the current market price.
        """
        if proposed_sl is None:
            return None

        proposed_sl = cls._number(
            proposed_sl,
            "proposed_stop_loss"
        )

        if proposed_sl <= 0:
            return None

        current_price = cls._number(
            current_price,
            "current_price"
        )

        current_sl = cls._number(
            current_sl,
            "current_stop_loss",
            allow_none=True
        )

        if direction == "BUY":
            if proposed_sl >= current_price:
                return None

            if current_sl is not None and proposed_sl <= current_sl:
                return None

            return proposed_sl

        if direction == "SELL":
            if proposed_sl <= current_price:
                return None

            if current_sl is not None and proposed_sl >= current_sl:
                return None

            return proposed_sl

        return None

    @classmethod
    def _valid_take_profit(
        cls,
        direction,
        current_price,
        proposed_tp
    ):
        """
        Accept only a positive target on the profitable side
        of the current market price.

        Broker stop-level and freeze-level rules are checked
        by the execution layer, not here.
        """
        if proposed_tp is None:
            return None

        proposed_tp = cls._number(
            proposed_tp,
            "proposed_take_profit"
        )

        current_price = cls._number(
            current_price,
            "current_price"
        )

        if proposed_tp <= 0:
            return None

        if direction == "BUY":
            return (
                proposed_tp
                if proposed_tp > current_price
                else None
            )

        if direction == "SELL":
            return (
                proposed_tp
                if proposed_tp < current_price
                else None
            )

        return None

    @classmethod
    def _validate(cls, assessment):
        if not isinstance(assessment, PositionAssessment):
            raise TypeError(
                "assessment must be a PositionAssessment "
                "or a position metrics dictionary"
            )

        if assessment.position_id is None or not str(
            assessment.position_id
        ).strip():
            raise ValueError("position_id is required")

        cls._normalise_direction(assessment.direction)
        cls._normalise_momentum(assessment.momentum_state)

        cls._number(
            assessment.current_price,
            "current_price"
        )

        cls._number(
            assessment.entry_price,
            "entry_price"
        )

        if assessment.current_price <= 0:
            raise ValueError("current_price must be positive")

        if assessment.entry_price <= 0:
            raise ValueError("entry_price must be positive")

        cls._number(
            assessment.floating_profit,
            "floating_profit"
        )

        cls._number(
            assessment.maximum_floating_profit,
            "maximum_floating_profit"
        )

        cls._number(
            assessment.current_stop_loss,
            "current_stop_loss",
            allow_none=True
        )

        cls._number(
            assessment.current_take_profit,
            "current_take_profit",
            allow_none=True
        )

        cls._number(
            assessment.proposed_stop_loss,
            "proposed_stop_loss",
            allow_none=True
        )

        cls._number(
            assessment.proposed_take_profit,
            "proposed_take_profit",
            allow_none=True
        )

        cls._normalise_reversal(
            assessment.reversal_confirmed
        )

        if assessment.partial_close_volume is not None:
            partial_volume = cls._number(
                assessment.partial_close_volume,
                "partial_close_volume"
            )

            if partial_volume <= 0:
                raise ValueError(
                    "partial_close_volume must be positive"
                )

            if assessment.position_volume is not None:
                position_volume = cls._number(
                    assessment.position_volume,
                    "position_volume"
                )

                if position_volume <= 0:
                    raise ValueError(
                        "position_volume must be positive"
                    )

                if partial_volume >= position_volume:
                    raise ValueError(
                        "Partial close must be smaller than "
                        "the remaining position volume"
                    )

        elif assessment.position_volume is not None:
            position_volume = cls._number(
                assessment.position_volume,
                "position_volume"
            )

            if position_volume <= 0:
                raise ValueError(
                    "position_volume must be positive"
                )

        if assessment.confidence is not None:
            confidence = cls._number(
                assessment.confidence,
                "confidence"
            )

            if not 0 <= confidence <= 100:
                raise ValueError(
                    "confidence must be between 0 and 100"
                )


def evaluate_position(assessment):
    """
    Convenience function for integrations that do not maintain
    a PositionPolicy instance.
    """
    return PositionPolicy().evaluate(assessment)
