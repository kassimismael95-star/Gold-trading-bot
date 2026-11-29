"""
Gold Scalper AI - Broker Calculator.

Preserves the original dynamic TP/SL strategy.
Provides precise broker volume normalization and
tick-value monetary calculations using Decimal.
"""

from decimal import Decimal, InvalidOperation, ROUND_DOWN


BASE_STOP_LOSS_USD = 2.00
BASE_TAKE_PROFIT_USD = 2.20

MIN_STOP_LOSS_USD = 1.50
MAX_STOP_LOSS_USD = 3.00

MIN_TAKE_PROFIT_USD = 1.80
MAX_TAKE_PROFIT_USD = 3.50


def _to_decimal(value, name):
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError(f"Invalid {name}")

    if not result.is_finite():
        raise ValueError(f"Invalid {name}")

    return result


def normalize_volume(volume, minimum, maximum, step):
    """
    Normalize volume downward to the broker's permitted step.

    Returns Decimal to avoid floating-point volume errors.
    Never rounds volume upward.
    """
    volume = _to_decimal(volume, "volume")
    minimum = _to_decimal(minimum, "minimum volume")
    maximum = _to_decimal(maximum, "maximum volume")
    step = _to_decimal(step, "volume step")

    if minimum <= 0:
        raise ValueError("Minimum volume must be positive")

    if maximum < minimum:
        raise ValueError("Maximum volume cannot be below minimum")

    if step <= 0:
        raise ValueError("Volume step must be positive")

    if volume < minimum:
        return Decimal("0")

    volume = min(volume, maximum)

    steps = (
        volume / step
    ).to_integral_value(rounding=ROUND_DOWN)

    normalized = steps * step

    if normalized < minimum:
        return Decimal("0")

    if normalized > maximum:
        normalized = (
            maximum / step
        ).to_integral_value(rounding=ROUND_DOWN) * step

    return normalized.normalize()


def price_distance_to_money(
    price_distance,
    tick_size,
    tick_value,
    volume
):
    """
    Convert a price movement into account-currency value.

    Formula:
        price_distance / tick_size * tick_value * volume
    """
    price_distance = _to_decimal(
        price_distance, "price distance"
    )
    tick_size = _to_decimal(tick_size, "tick size")
    tick_value = _to_decimal(tick_value, "tick value")
    volume = _to_decimal(volume, "volume")

    if price_distance < 0:
        raise ValueError("Price distance cannot be negative")

    if tick_size <= 0:
        raise ValueError("Tick size must be positive")

    if tick_value < 0:
        raise ValueError("Tick value cannot be negative")

    if volume < 0:
        raise ValueError("Volume cannot be negative")

    ticks = price_distance / tick_size

    return (ticks * tick_value * volume).normalize()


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

    This calculates initial levels only.
    Post-entry management belongs to the
    Master Live Market Controller.
    """
    entry_price = float(entry_price)
    current_spread_pips = float(current_spread_pips)
    confidence_score = float(confidence_score)
    position_number = int(position_number)
    recent_price_movement = float(recent_price_movement)

    if position_number < 1:
        raise ValueError("Position number must be at least 1")

    direction = str(direction).upper()

    spread_usd = current_spread_pips * 0.10

    if recent_price_movement > 0.50:
        movement_multiplier = 1.30
    elif recent_price_movement > 0.25:
        movement_multiplier = 1.15
    elif recent_price_movement > 0.10:
        movement_multiplier = 1.05
    else:
        movement_multiplier = 1.00

    if confidence_score >= 8:
        confidence_multiplier = 1.15
    elif confidence_score >= 6:
        confidence_multiplier = 1.08
    elif confidence_score <= 2:
        confidence_multiplier = 0.90
    else:
        confidence_multiplier = 1.00

    position_adjustment = (position_number - 1) * 0.08

    stop_loss_distance = (
        BASE_STOP_LOSS_USD
        + spread_usd * 0.50
        + position_adjustment
    ) * movement_multiplier

    take_profit_distance = (
        BASE_TAKE_PROFIT_USD
        + spread_usd * 0.30
        + position_adjustment
    ) * movement_multiplier * confidence_multiplier

    stop_loss_distance = max(
        MIN_STOP_LOSS_USD,
        min(MAX_STOP_LOSS_USD, stop_loss_distance)
    )

    take_profit_distance = max(
        MIN_TAKE_PROFIT_USD,
        min(MAX_TAKE_PROFIT_USD, take_profit_distance)
    )

    take_profit_distance = max(
        take_profit_distance,
        stop_loss_distance
    )

    if direction == "BUY":
        stop_loss = entry_price - stop_loss_distance
        take_profit = entry_price + take_profit_distance

    elif direction == "SELL":
        stop_loss = entry_price + stop_loss_distance
        take_profit = entry_price - take_profit_distance

    else:
        raise ValueError(
            f"Unsupported trading direction: {direction}"
        )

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
