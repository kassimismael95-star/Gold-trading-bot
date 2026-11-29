
"""
Gold Scalper AI - Original Dynamic TP/SL Calculator

Calculates the initial stop-loss and take-profit for each position.

The Master Live Market Controller manages and adjusts these
levels independently after the broker confirms the position.

Also provides broker volume normalization and tick-value
money conversion helpers.
"""

from decimal import Decimal, ROUND_FLOOR, InvalidOperation


BASE_STOP_LOSS_USD = 2.00
BASE_TAKE_PROFIT_USD = 2.20

MIN_STOP_LOSS_USD = 1.50
MAX_STOP_LOSS_USD = 3.00

MIN_TAKE_PROFIT_USD = 1.80
MAX_TAKE_PROFIT_USD = 3.50


def _decimal(value, name):
    """Convert a numeric input to Decimal without float precision errors."""
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError(f"Invalid numeric value for {name}") from None

    if not result.is_finite():
        raise ValueError(f"{name} must be finite")

    return result


def normalize_volume(volume, minimum, maximum, step):
    """
    Normalize a requested trading volume to the broker's volume step.

    The result is rounded DOWN to avoid exceeding the requested volume.
    The result is bounded by the broker's minimum and maximum volume.

    Returns:
        Decimal
    """
    volume = _decimal(volume, "volume")
    minimum = _decimal(minimum, "minimum")
    maximum = _decimal(maximum, "maximum")
    step = _decimal(step, "step")

    if volume <= 0:
        raise ValueError("volume must be greater than zero")

    if minimum <= 0:
        raise ValueError("minimum volume must be greater than zero")

    if maximum < minimum:
        raise ValueError("maximum volume cannot be below minimum volume")

    if step <= 0:
        raise ValueError("volume step must be greater than zero")

    # Never exceed the broker's maximum.
    bounded = min(volume, maximum)

    # Round down to a valid step.
    steps = (bounded / step).to_integral_value(rounding=ROUND_FLOOR)
    normalized = steps * step

    # A valid tradable order cannot be smaller than the broker minimum.
    if normalized < minimum:
        normalized = minimum

    # Ensure the final result remains inside broker limits.
    if normalized > maximum:
        normalized = (
            (maximum / step).to_integral_value(rounding=ROUND_FLOOR)
            * step
        )

    if normalized < minimum or normalized <= 0:
        raise ValueError("No valid volume exists for the supplied broker limits")

    return normalized.normalize()


def price_distance_to_money(
    price_distance,
    tick_size,
    tick_value,
    volume,
):
    """
    Convert a price movement into account-currency money.

    Formula:
        (price_distance / tick_size) * tick_value * volume

    Arguments:
        price_distance: Absolute price movement.
        tick_size: Broker symbol tick size.
        tick_value: Money value of one tick for one standard lot.
        volume: Position volume in lots.

    Returns:
        Decimal
    """
    price_distance = _decimal(price_distance, "price_distance")
    tick_size = _decimal(tick_size, "tick_size")
    tick_value = _decimal(tick_value, "tick_value")
    volume = _decimal(volume, "volume")

    if price_distance < 0:
        raise ValueError("price_distance cannot be negative")

    if tick_size <= 0:
        raise ValueError("tick_size must be greater than zero")

    if tick_value < 0:
        raise ValueError("tick_value cannot be negative")

    if volume < 0:
        raise ValueError("volume cannot be negative")

    money = (
        price_distance
        / tick_size
        * tick_value
        * volume
    )

    return money.normalize()


def calculate_dynamic_tp_sl(
    direction,
    entry_price,
    current_spread_pips,
    confidence_score,
    position_number,
    recent_price_movement
):
    """
    Original Gold Scalper AI dynamic TP/SL formula.

    Returns a dictionary containing:
        stop_loss
        take_profit
        stop_loss_distance
        take_profit_distance
        reward_risk_ratio
    """

    entry_price = float(entry_price)
    current_spread_pips = float(current_spread_pips)
    confidence_score = float(confidence_score)
    position_number = int(position_number)
    recent_price_movement = float(recent_price_movement)

    # Original spread conversion
    spread_usd = current_spread_pips * 0.10

    # Original market movement multiplier
    if recent_price_movement > 0.50:
        movement_multiplier = 1.30
    elif recent_price_movement > 0.25:
        movement_multiplier = 1.15
    elif recent_price_movement > 0.10:
        movement_multiplier = 1.05
    else:
        movement_multiplier = 1.00

    # Original confidence multiplier
    if confidence_score >= 8:
        confidence_multiplier = 1.15
    elif confidence_score >= 6:
        confidence_multiplier = 1.08
    elif confidence_score <= 2:
        confidence_multiplier = 0.90
    else:
        confidence_multiplier = 1.00

    # Original position-number adjustment
    position_adjustment = (position_number - 1) * 0.08

    # Original stop-loss calculation
    stop_loss_distance = (
        BASE_STOP_LOSS_USD
        + spread_usd * 0.50
        + position_adjustment
    ) * movement_multiplier

    # Original take-profit calculation
    take_profit_distance = (
        BASE_TAKE_PROFIT_USD
        + spread_usd * 0.30
        + position_adjustment
    ) * movement_multiplier * confidence_multiplier

    # Original distance boundaries
    stop_loss_distance = max(
        MIN_STOP_LOSS_USD,
        min(MAX_STOP_LOSS_USD, stop_loss_distance)
    )

    take_profit_distance = max(
        MIN_TAKE_PROFIT_USD,
        min(MAX_TAKE_PROFIT_USD, take_profit_distance)
    )

    # Original TP must be at least as far as SL
    take_profit_distance = max(
        take_profit_distance,
        stop_loss_distance
    )

    # Calculate price levels independently by direction
    if direction.upper() == "BUY":
        stop_loss = entry_price - stop_loss_distance
        take_profit = entry_price + take_profit_distance

    elif direction.upper() == "SELL":
        stop_loss = entry_price + stop_loss_distance
        take_profit = entry_price - take_profit_distance

    else:
        raise ValueError(
            f"Unsupported trading direction: {direction}"
        )

    # Preserve original dictionary interface
    return {
        "stop_loss": round(stop_loss, 2),
        "take_profit": round(take_profit, 2),
        "stop_loss_distance": round(stop_loss_distance, 2),
        "take_profit_distance": round(take_profit_distance, 2),
        "reward_risk_ratio": round(
            take_profit_distance / stop_loss_distance,
            2
        )
    }
