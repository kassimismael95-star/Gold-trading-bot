
"""
Gold Scalper AI
File: trading/drawdown_monitor.py

Read-only drawdown information.

The master trading intelligence is the sole decision authority.

This module:
- Calculates account drawdown.
- Reports drawdown percentage.
- Provides informational snapshots.

This module must never:
- Block entries.
- Modify positions.
- Close trades.
- Stop account execution.
- Trigger an independent drawdown breaker.
"""

import math


def _finite_equity(value, name):
    try:
        value = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{name} must be numeric")

    if not math.isfinite(value):
        raise ValueError(f"{name} must be finite")

    return value


def drawdown_amount(initial_equity, current_equity):
    initial_equity = _finite_equity(
        initial_equity,
        "initial_equity",
    )

    current_equity = _finite_equity(
        current_equity,
        "current_equity",
    )

    return max(
        0.0,
        initial_equity - current_equity,
    )


def drawdown_percent(initial_equity, current_equity):
    initial_equity = _finite_equity(
        initial_equity,
        "initial_equity",
    )

    current_equity = _finite_equity(
        current_equity,
        "current_equity",
    )

    if initial_equity <= 0:
        return 0.0

    return max(
        0.0,
        (initial_equity - current_equity)
        / initial_equity
        * 100.0,
    )


def drawdown_snapshot(initial_equity, current_equity):
    initial_equity = _finite_equity(
        initial_equity,
        "initial_equity",
    )

    current_equity = _finite_equity(
        current_equity,
        "current_equity",
    )

    amount = drawdown_amount(
        initial_equity,
        current_equity,
    )

    percentage = drawdown_percent(
        initial_equity,
        current_equity,
    )

    return {
        "initial_equity": initial_equity,
        "current_equity": current_equity,
        "drawdown_amount": amount,
        "drawdown_percent": percentage,
        "informational_only": True,
        "breaker_triggered": False,
    }


def breaker_triggered(
    initial_equity,
    current_equity,
    limit_percent=35,
):
    """
    Legacy compatibility function.

    Always returns False.

    Drawdown decisions belong exclusively to the master
    trading intelligence, not this monitoring module.

    limit_percent is retained for compatibility and is
    intentionally not used as an independent shutdown rule.
    """
    return False
