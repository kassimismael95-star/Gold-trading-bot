
"""
GOLD SCALPER AI
Execution Cost Monitor

Observes:
- Spread
- Commission equivalent
- Slippage
- Expected market movement
- Historical median spread
- Execution cost relative to expected movement

IMPORTANT:
This module is observation-only.

It must not:
- Block or delay entries.
- Reject tick-momentum signals.
- Close positions.
- Modify SL or TP.
- Impose a fixed spread limit.
"""

import math
from collections import deque
from statistics import median


def _finite_number(value, name, allow_negative=False):
    if isinstance(value, bool):
        raise ValueError(f"{name} must be numeric")

    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{name} must be a valid number")

    if not math.isfinite(number):
        raise ValueError(f"{name} must be finite")

    if not allow_negative and number < 0:
        raise ValueError(f"{name} cannot be negative")

    return number


class ExecutionCostMonitor:
    """
    Observes changing execution costs.

    Maintains a rolling spread history and produces
    informational assessments.
    """

    def __init__(self, history_size=100):
        if isinstance(history_size, bool):
            raise ValueError("history_size must be a positive integer")

        try:
            size = int(history_size)
        except (TypeError, ValueError, OverflowError):
            raise ValueError("history_size must be a positive integer")

        if size != history_size or size < 1:
            raise ValueError("history_size must be a positive integer")

        self.spread_history = deque(maxlen=size)
        self.last_assessment = None

    @staticmethod
    def _number(value):
        return _finite_number(value, "execution cost")

    def assess(
        self,
        spread,
        commission_equivalent=0.0,
        slippage=0.0,
        expected_move=0.0,
    ):
        """
        Record an execution-cost observation.

        Returns measurements only. No trading decision
        is made or enforced here.
        """
        spread = self._number(spread)
        commission = self._number(commission_equivalent)
        slippage = self._number(slippage)
        expected_move = self._number(expected_move)

        self.spread_history.append(spread)

        total_cost = spread + commission + slippage

        historical_baseline = (
            median(self.spread_history)
            if self.spread_history
            else spread
        )

        spread_vs_baseline = (
            spread / historical_baseline
            if historical_baseline > 0
            else None
        )

        cost_ratio_value = (
            total_cost / expected_move
            if expected_move > 0
            else None
        )

        assessment = {
            "spread": spread,
            "commission_equivalent": commission,
            "slippage": slippage,
            "total_execution_cost": total_cost,
            "expected_move": expected_move,
            "cost_to_expected_move_ratio": cost_ratio_value,
            "historical_median_spread": historical_baseline,
            "spread_vs_historical_baseline": spread_vs_baseline,
            "history_samples": len(self.spread_history),
            "assessment_available": expected_move > 0,
        }

        self.last_assessment = assessment
        return assessment

    def reset(self):
        """
        Clear historical observations.
        Does not affect trading positions or orders.
        """
        self.spread_history.clear()
        self.last_assessment = None

    def get_last_assessment(self):
        """
        Return a copy of the latest assessment.
        """
        if self.last_assessment is None:
            return None

        return dict(self.last_assessment)


def cost_ratio(
    spread,
    commission_equivalent,
    expected_move,
):
    """
    Calculate execution cost relative to expected movement.

    Returns None when expected movement is zero.
    """
    spread = _finite_number(
        spread,
        "spread",
        allow_negative=True,
    )

    commission = _finite_number(
        commission_equivalent,
        "commission_equivalent",
        allow_negative=True,
    )

    expected_move = _finite_number(
        expected_move,
        "expected_move",
    )

    if expected_move <= 0:
        return None

    total_cost = (
        max(0.0, spread)
        + max(0.0, commission)
    )

    return total_cost / expected_move


def acceptable_cost(
    spread,
    commission_equivalent,
    expected_move,
    max_ratio=None,
):
    """
    Optional compatibility helper.

    No default cost threshold exists.

    Returns:
    - None if no threshold is supplied.
    - None if expected movement is unavailable.
    - True or False only when the caller explicitly
      supplies a valid max_ratio.

    This helper must not be connected to the original
    tick-momentum entry decision as a blocking condition.
    """
    if max_ratio is None:
        return None

    max_ratio = _finite_number(max_ratio, "max_ratio")

    if max_ratio < 0:
        raise ValueError("max_ratio cannot be negative")

    ratio = cost_ratio(
        spread,
        commission_equivalent,
        expected_move,
    )

    if ratio is None:
        return None

    return ratio <= max_ratio
