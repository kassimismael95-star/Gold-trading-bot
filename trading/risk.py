
"""
GOLD SCALPER AI
Risk tiers and position sizing.

Preserves the configured equity tiers and original calculations.

IMPORTANT:
- Does not change the original tick-momentum entry strategy.
- Does not introduce spread or execution-cost entry filters.
- Does not independently close baskets or block account trading.
- Broker volume limits and volume steps must be applied
  separately by the execution/broker calculation layer.
"""

import math


# ============================================================
# EQUITY TIERS
# (equity ceiling, base lot, maximum positions, basket target)
# ============================================================

TIERS = [
    (4,      0.01,  2, 0.35),
    (10,     0.01,  3, 0.50),
    (25,     0.02,  5, 1),
    (50,     0.03,  7, 2),
    (100,    0.04,  9, 4),
    (250,    0.06, 12, 8),
    (500,    0.10, 14, 15),
    (1000,   0.20, 16, 30),
    (2000,   0.35, 18, 60),
    (5000,   0.60, 18, 120),
    (10000,  1.00, 18, 250),
    (25000,  2.00, 18, 600),
    (float("inf"), 4.00, 18, 1500),
]


# ============================================================
# VALIDATION
# ============================================================

def _finite_number(value, name):
    """
    Convert a value to float and reject invalid numbers.
    """
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a number")

    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{name} must be a valid number")

    if not math.isfinite(number):
        raise ValueError(f"{name} must be finite")

    return number


def _non_negative_integer(value, name):
    """
    Validate a non-negative integer without silently
    truncating fractional values.
    """
    if isinstance(value, bool):
        raise ValueError(f"{name} must be an integer")

    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{name} must be an integer")

    if number != value or number < 0:
        raise ValueError(f"{name} must be a non-negative integer")

    return number


# ============================================================
# EQUITY TIER SELECTION
# ============================================================

def tier_for_equity(equity):
    """
    Return the configured trading tier for account equity.

    The original tier boundaries and values are preserved.
    """
    equity = _finite_number(equity, "equity")

    if equity < 0:
        raise ValueError("equity cannot be negative")

    for ceiling, lot, count, target in TIERS:
        if equity < ceiling:
            return {
                "base_lot": lot,
                "max_positions": count,
                "basket_target": target,
            }

    raise AssertionError("unreachable")


# ============================================================
# POSITION LOT SIZING
# ============================================================

def lot_for_position(equity, position_number):
    """
    Calculate the configured lot size for a position.

    Original rule:
    - Use the equity tier's base lot.
    - When equity is at least $25, increase by $0.01
      for every two positions after position 3.
    """
    equity = _finite_number(equity, "equity")
    position_number = _non_negative_integer(
        position_number,
        "position_number",
    )

    tier = tier_for_equity(equity)
    lot = tier["base_lot"]

    if equity >= 25:
        lot += (
            max(0, (max(1, position_number) - 3) // 2)
        ) * 0.01

    return round(lot, 2)


# ============================================================
# DYNAMIC STOP LOSS AND TAKE PROFIT
# ============================================================

def dynamic_targets(confidence, positions, movement):
    """
    Calculate dynamic SL and TP distances in USD.

    Original calculation preserved:
    - Base SL: $2.00
    - Base TP: $2.20
    - Movement adjustments
    - Confidence adjustments
    - Position-count adjustment
    - SL range: $1.50 to $3.00
    - TP range: $1.80 to $3.50
    """
    confidence = _finite_number(confidence, "confidence")
    positions = _non_negative_integer(positions, "positions")
    movement = _finite_number(movement, "movement")

    if movement < 0:
        raise ValueError("movement cannot be negative")

    sl = 2.00
    tp = 2.20

    # Market movement adjustment.
    if movement > 0.50:
        sl *= 1.30
        tp *= 1.30

    elif movement > 0.25:
        sl *= 1.15
        tp *= 1.15

    elif movement > 0.10:
        sl *= 1.05
        tp *= 1.05

    # Signal confidence adjustment.
    if confidence >= 8:
        sl *= 1.15
        tp *= 1.15

    elif confidence >= 6:
        sl *= 1.08
        tp *= 1.08

    elif confidence <= 2:
        sl *= 0.90
        tp *= 0.90

    # Position-count adjustment.
    sl *= 1 + max(0, positions) * 0.08
    tp *= 1 + max(0, positions) * 0.08

    # Configured limits.
    sl = max(1.50, min(3.00, sl))
    tp = max(1.80, min(3.50, tp))

    return {
        "sl_usd": round(sl, 2),
        "tp_usd": round(max(sl, tp), 2),
    }


# ============================================================
# EXECUTION COST ESTIMATE
# ============================================================

def entry_cost_is_acceptable(
    expected_profit,
    spread_cost,
    commission,
    estimated_slippage,
):
    """
    Informational execution-cost calculation.

    IMPORTANT:
    This function must not be connected to the original
    entry decision as a blocking or delaying condition.

    It does not authorize, reject, or modify trade entries.
    """
    expected_profit = _finite_number(
        expected_profit,
        "expected_profit",
    )

    spread_cost = _finite_number(
        spread_cost,
        "spread_cost",
    )

    commission = _finite_number(
        commission,
        "commission",
    )

    estimated_slippage = _finite_number(
        estimated_slippage,
        "estimated_slippage",
    )

    cost = (
        max(0, spread_cost)
        + max(0, commission)
        + max(0, estimated_slippage)
    )

    return (
        expected_profit > 0
        and cost / expected_profit <= 0.30
    )


# ============================================================
# TIER INFORMATION
# ============================================================

def get_risk_profile(equity):
    """
    Return the selected tier together with its equity value.
    """
    equity = _finite_number(equity, "equity")
    tier = tier_for_equity(equity)

    return {
        "equity": equity,
        "base_lot": tier["base_lot"],
        "max_positions": tier["max_positions"],
        "basket_target": tier["basket_target"],
    }


def get_all_tiers():
    """
    Return a copy of the configured tier definitions.
    """
    return [
        {
            "equity_ceiling": ceiling,
            "base_lot": lot,
            "max_positions": count,
            "basket_target": target,
        }
        for ceiling, lot, count, target in TIERS
    ]
