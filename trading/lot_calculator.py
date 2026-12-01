
"""
GOLD SCALPER AI
Dynamic burst and additional-position lot calculator.

Preserves the original engine's:
- Equity/balance capital selection.
- Confidence-based burst position limits.
- Basket profit targets.
- Additional-position lot tiers.
- Progressive $0.01 lot increments.

This module calculates requested lot sizes and position limits.
Broker volume validation belongs to the execution layer.
"""

import math


def _number(value, name):
    if isinstance(value, bool):
        raise ValueError(f"{name} must be numeric")

    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{name} must be a valid number")

    if not math.isfinite(result):
        raise ValueError(f"{name} must be finite")

    return result


def _capital(equity, balance):
    equity = _number(equity, "equity")
    balance = _number(balance, "balance")

    if equity < 0 or balance < 0:
        raise ValueError("equity and balance cannot be negative")

    return max(equity, balance)


def calculate_video_dynamic_burst(
    equity,
    balance,
    confidence_score,
):
    """
    Calculate:
    - Initial lot size.
    - Maximum basket positions.
    - Basket profit target.

    Original capital and confidence thresholds are preserved.
    """
    capital = _capital(equity, balance)
    abs_conf = abs(_number(confidence_score, "confidence_score"))

    if capital < 4:
        return 0.01, 2 if abs_conf >= 7 else 1, 0.35

    elif capital < 10:
        return 0.01, 3 if abs_conf >= 6 else 2, 0.50

    elif capital < 25:
        return 0.02, 5 if abs_conf >= 7 else 3, 1.00

    elif capital < 50:
        return 0.03, 7 if abs_conf >= 6 else 5, 2.00

    elif capital < 100:
        return 0.04, 9 if abs_conf >= 6 else 7, 4.00

    elif capital < 250:
        return 0.06, 12 if abs_conf >= 6 else 9, 8.00

    elif capital < 500:
        return 0.10, 14 if abs_conf >= 6 else 12, 15.00

    elif capital < 1000:
        return 0.20, 16 if abs_conf >= 6 else 14, 30.00

    elif capital < 2000:
        return 0.35, 18 if abs_conf >= 6 else 16, 60.00

    elif capital < 5000:
        return 0.60, 18, 120.00

    elif capital < 10000:
        return 1.00, 18, 250.00

    elif capital < 25000:
        return 2.00, 18, 600.00

    return 4.00, 18, 1500.00


def calculate_added_position_lot(
    equity,
    balance,
    confidence_score,
    position_number,
):
    """
    Calculate the requested lot for an additional position.

    Position numbering is 1-based:
    position 1 = first position,
    position 2 = second position, etc.
    """
    capital = _capital(equity, balance)
    abs_conf = abs(_number(confidence_score, "confidence_score"))

    if isinstance(position_number, bool):
        raise ValueError("position_number must be an integer")

    try:
        number = int(position_number)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("position_number must be an integer")

    if number != position_number or number < 1:
        raise ValueError("position_number must be a positive integer")

    if capital < 10:
        lot = 0.01

    elif capital < 25:
        lot = 0.02 if abs_conf >= 7 else 0.01

    elif capital < 50:
        lot = 0.03 if abs_conf >= 6 else 0.02

    elif capital < 100:
        lot = 0.04 if abs_conf >= 6 else 0.03

    elif capital < 250:
        lot = 0.06 if abs_conf >= 6 else 0.04

    elif capital < 500:
        lot = 0.10 if abs_conf >= 6 else 0.06

    elif capital < 1000:
        lot = 0.20 if abs_conf >= 6 else 0.10

    elif capital < 2000:
        lot = 0.35 if abs_conf >= 6 else 0.20

    elif capital < 5000:
        lot = 0.60 if abs_conf >= 6 else 0.35

    elif capital < 10000:
        lot = 1.00 if abs_conf >= 6 else 0.60

    elif capital < 25000:
        lot = 2.00 if abs_conf >= 6 else 1.00

    else:
        lot = 4.00 if abs_conf >= 6 else 2.00

    if capital >= 25:
        lot += ((number - 1) // 2) * 0.01

    return round(lot, 2)
