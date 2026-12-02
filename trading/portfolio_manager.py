
"""
Gold Scalper AI
File: trading/portfolio_manager.py

Account exposure aggregation helpers.

Exposure calculations are informational only.

They do not:
- Block original strategy entries.
- Close existing positions.
- Introduce account-wide shutdown rules.
- Enforce an arbitrary leverage ratio.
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


def aggregate_exposure(positions: Iterable[dict]) -> float:
    """
    Return total absolute notional exposure.

    This is a monitoring calculation, not an execution restriction.
    """
    if positions is None:
        raise ValueError("positions cannot be None")

    total = 0.0

    for index, position in enumerate(positions):

        if not isinstance(position, dict):
            raise ValueError(
                f"Position at index {index} must be a dictionary"
            )

        notional = _finite_number(
            position.get("notional", 0),
            f"positions[{index}].notional",
        )

        total += abs(notional)

        if not math.isfinite(total):
            raise ValueError("Total exposure exceeds numeric limits")

    return total


def account_exposure_ok(
    positions,
    equity,
    max_ratio=3.0,
):
    """
    Legacy compatibility function.

    Retains the original exposure-ratio calculation for callers
    that use it for reporting.

    IMPORTANT:
    The result must not be used as an independent entry blocker,
    account shutdown condition, or automatic position-close rule.
    """
    equity = _finite_number(equity, "equity")
    max_ratio = _finite_number(max_ratio, "max_ratio")

    exposure = aggregate_exposure(positions)

    if equity <= 0:
        return False

    if max_ratio < 0:
        raise ValueError("max_ratio cannot be negative")

    return exposure <= equity * max_ratio


def get_account_exposure(
    positions,
    equity,
    max_ratio=3.0,
):
    """
    Return an informational exposure report.

    No trading action is performed.
    """
    equity = _finite_number(equity, "equity")
    max_ratio = _finite_number(max_ratio, "max_ratio")

    exposure = aggregate_exposure(positions)

    if max_ratio < 0:
        raise ValueError("max_ratio cannot be negative")

    ratio = (
        exposure / equity
        if equity > 0
        else None
    )

    return {
        "total_exposure": exposure,
        "equity": equity,
        "exposure_ratio": ratio,
        "reference_max_ratio": max_ratio,
        "within_reference_ratio": (
            exposure <= equity * max_ratio
            if equity > 0
            else False
        ),
        "informational_only": True,
    }
