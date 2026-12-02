
"""
Gold Scalper AI
File: trading/basket_calculator.py

Basket P/L aggregation using broker-reported:
- Profit
- Swap
- Commission

These functions calculate information only.

They do not:
- Close basket positions.
- Close individual positions.
- Block new entries.
- Stop account execution.
- Enforce automatic basket loss limits.
"""

import math
from typing import Any, Iterable


def _finite_number(value: Any, field: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{field} must be numeric")

    if not math.isfinite(number):
        raise ValueError(f"{field} must be finite")

    return number


def basket_net_profit(positions: Iterable[dict]) -> float:
    """
    Calculate combined broker-reported net P/L.

    Net P/L = profit + swap + commission.
    """
    if positions is None:
        raise ValueError("positions cannot be None")

    total = 0.0

    for index, position in enumerate(positions):

        if not isinstance(position, dict):
            raise ValueError(
                f"Position at index {index} must be a dictionary"
            )

        profit = _finite_number(
            position.get("profit", 0),
            f"positions[{index}].profit",
        )

        swap = _finite_number(
            position.get("swap", 0),
            f"positions[{index}].swap",
        )

        commission = _finite_number(
            position.get("commission", 0),
            f"positions[{index}].commission",
        )

        total += profit + swap + commission

        if not math.isfinite(total):
            raise ValueError("Basket P/L exceeds numeric limits")

    return total


def target_reached(positions, target) -> bool:
    """
    Informational check for whether basket net P/L reached a target.

    This must not independently trigger a basket close.
    """
    target = _finite_number(target, "target")

    return basket_net_profit(positions) >= target


def loss_limit_reached(positions, limit) -> bool:
    """
    Legacy compatibility calculation.

    Reports whether basket net P/L is at or below a reference
    loss threshold.

    This function must not be used to automatically close
    positions or stop account execution.
    """
    limit = _finite_number(limit, "limit")

    return basket_net_profit(positions) <= -abs(limit)


def basket_profit_report(positions) -> dict:
    """
    Return a broker-reported basket P/L breakdown.
    """
    if positions is None:
        raise ValueError("positions cannot be None")

    profit_total = 0.0
    swap_total = 0.0
    commission_total = 0.0
    count = 0

    for index, position in enumerate(positions):

        if not isinstance(position, dict):
            raise ValueError(
                f"Position at index {index} must be a dictionary"
            )

        profit_total += _finite_number(
            position.get("profit", 0),
            f"positions[{index}].profit",
        )

        swap_total += _finite_number(
            position.get("swap", 0),
            f"positions[{index}].swap",
        )

        commission_total += _finite_number(
            position.get("commission", 0),
            f"positions[{index}].commission",
        )

        count += 1

    net_profit = (
        profit_total
        + swap_total
        + commission_total
    )

    values = (
        profit_total,
        swap_total,
        commission_total,
        net_profit,
    )

    if not all(math.isfinite(value) for value in values):
        raise ValueError("Basket P/L exceeds numeric limits")

    return {
        "position_count": count,
        "profit": profit_total,
        "swap": swap_total,
        "commission": commission_total,
        "net_profit": net_profit,
        "informational_only": True,
    }
