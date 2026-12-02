
"""
Gold Scalper AI - Broker Calculator

Calculates initial TP/SL levels and provides broker volume
normalization and tick-value money conversion helpers.

The Master Live Market Controller manages positions independently
after broker-confirmed entry.

IMPORTANT:
- Original dynamic TP/SL formula is preserved.
- Broker volume limits are respected.
- No entry filters or spread blockers are introduced.
- Broker-specific price precision must be applied by the
  execution layer using the symbol's actual tick size and digits.
"""

import math

from decimal import (
    Decimal,
    ROUND_FLOOR,
    InvalidOperation,
)


BASE_STOP_LOSS_USD = 2.00
BASE_TAKE_PROFIT_USD = 2.20

MIN_STOP_LOSS_USD = 1.50
MAX_STOP_LOSS_USD = 3.00

MIN_TAKE_PROFIT_USD = 1.80
MAX_TAKE_PROFIT_USD = 3.50


# ============================================================
# VALIDATION HELPERS
# ============================================================

def _decimal(value, name):
    """Convert a numeric input to Decimal safely."""
    if isinstance(value, bool):
        raise ValueError(f"{name} must be numeric")

    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError(
            f"Invalid numeric value for {name}"
        ) from None

    if not result.is_finite():
        raise ValueError(f"{name} must be finite")

    return result


def _finite_float(value, name, minimum=None):
    """Convert and validate a finite floating-point number."""
    if isinstance(value, bool):
        raise ValueError(f"{name} must be numeric")

    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(
            f"Invalid numeric value for {name}"
        ) from None

    if not math.isfinite(result):
        raise ValueError(f"{name} must be finite")

    if minimum is not None and result < minimum:
        raise ValueError(
            f"{name} must be at least {minimum}"
        )

    return result


# ============================================================
# BROKER VOLUME NORMALIZATION
# ============================================================

def normalize_volume(volume, minimum, maximum, step):
    """
    Normalize requested volume to the broker's valid volume grid.

    Volume steps are anchored at the broker minimum:

        minimum + (number_of_steps * step)

    The result never exceeds the requested volume or broker maximum.

    If the requested volume is below the broker minimum, the
    function rejects it instead of silently increasing exposure.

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
        raise ValueError(
            "minimum volume must be greater than zero"
        )

    if maximum < minimum:
        raise ValueError(
            "maximum volume cannot be below minimum volume"
        )

    if step <= 0:
        raise ValueError(
            "volume step must be greater than zero"
        )

    if volume < minimum:
        raise ValueError(
            "Requested volume is below broker minimum; "
            "refusing to increase exposure automatically"
        )

    bounded = min(volume, maximum)

    available_steps = (
        (bounded - minimum) / step
    ).to_integral_value(rounding=ROUND_FLOOR)

    normalized = minimum + available_steps * step

    if normalized > maximum or normalized > volume:
        raise ValueError(
            "Could not produce a broker-valid volume "
            "within the requested limits"
        )

    if normalized < minimum:
        raise ValueError(
            "No valid volume exists for supplied broker limits"
        )

    return normalized.normalize()


# ============================================================
# PRICE DISTANCE TO ACCOUNT-CURRENCY MONEY
# ============================================================

def price_distance_to_money(
    price_distance,
    tick_size,
    tick_value,
    volume,
):
    """
    Convert price movement into account-currency money.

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
    price_distance = _decimal(
        price_distance,
        "price_distance",
    )

    tick_size = _decimal(
        tick_size,
        "tick_size",
    )

    tick_value = _decimal(
        tick_value,
        "tick_value",
    )

    volume = _decimal(
        volume,
        "volume",
    )

    if price_distance < 0:
        raise ValueError(
            "price_distance cannot be negative"
        )

    if tick_size <= 0:
        raise ValueError(
            "tick_size must be greater than zero"
        )

    if tick_value <= 0:
        raise ValueError(
            "tick_value must be greater than zero"
        )

    if volume <= 0:
        raise ValueError(
            "volume must be greater than zero"
        )

    money = (
        price_distance
        / tick_size
        * tick_value
        * volume
    )

    return money.normalize()


# ============================================================
# ORIGINAL DYNAMIC TP/SL CALCULATOR
# ============================================================

def calculate_dynamic_tp_sl(
    direction,
    entry_price,
    current_spread_pips,
    confidence_score,
    position_number,
    recent_price_movement,
):
    """
    Calculate initial stop-loss and take-profit distances.

    Original calculation preserved:

    Base:
        SL = $2.00
        TP = $2.20

    Movement multipliers:
        > 0.50 = 1.30
        > 0.25 = 1.15
        > 0.10 = 1.05

    Confidence multipliers:
        >= 8 = 1.15
        >= 6 = 1.08
        <= 2 = 0.90

    Position adjustment:
        (position_number - 1) * 0.08

    Boundaries:
        SL = $1.50 to $3.00
        TP = $1.80 to $3.50

    TP remains at least as far away as SL.
    """

    direction = str(direction).strip().upper()

    if direction not in ("BUY", "SELL"):
        raise ValueError(
            f"Unsupported trading direction: {direction}"
        )

    entry_price = _finite_float(
        entry_price,
        "entry_price",
        minimum=0.0000001,
    )

    current_spread_pips = _finite_float(
        current_spread_pips,
        "current_spread_pips",
        minimum=0,
    )

    confidence_score = _finite_float(
        confidence_score,
        "confidence_score",
    )

    recent_price_movement = _finite_float(
        recent_price_movement,
        "recent_price_movement",
        minimum=0,
    )

    if isinstance(position_number, bool):
        raise ValueError(
            "position_number must be a positive integer"
        )

    try:
        parsed_position_number = int(position_number)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(
            "position_number must be a positive integer"
        )

    if (
        parsed_position_number != position_number
        or parsed_position_number < 1
    ):
        raise ValueError(
            "position_number must be a positive integer"
        )

    position_number = parsed_position_number

    # Original spread conversion.
    spread_usd = current_spread_pips * 0.10

    # Original market movement multiplier.
    if recent_price_movement > 0.50:
        movement_multiplier = 1.30

    elif recent_price_movement > 0.25:
        movement_multiplier = 1.15

    elif recent_price_movement > 0.10:
        movement_multiplier = 1.05

    else:
        movement_multiplier = 1.00

    # Original confidence multiplier.
    if confidence_score >= 8:
        confidence_multiplier = 1.15

    elif confidence_score >= 6:
        confidence_multiplier = 1.08

    elif confidence_score <= 2:
        confidence_multiplier = 0.90

    else:
        confidence_multiplier = 1.00

    # Original position-number adjustment.
    position_adjustment = (
        position_number - 1
    ) * 0.08

    # Original stop-loss calculation.
    stop_loss_distance = (
        BASE_STOP_LOSS_USD
        + spread_usd * 0.50
        + position_adjustment
    ) * movement_multiplier

    # Original take-profit calculation.
    take_profit_distance = (
        BASE_TAKE_PROFIT_USD
        + spread_usd * 0.30
        + position_adjustment
    ) * movement_multiplier * confidence_multiplier

    # Original distance boundaries.
    stop_loss_distance = max(
        MIN_STOP_LOSS_USD,
        min(
            MAX_STOP_LOSS_USD,
            stop_loss_distance,
        ),
    )

    take_profit_distance = max(
        MIN_TAKE_PROFIT_USD,
        min(
            MAX_TAKE_PROFIT_USD,
            take_profit_distance,
        ),
    )

    # Original TP must be at least as far as SL.
    take_profit_distance = max(
        take_profit_distance,
        stop_loss_distance,
    )

    # Calculate price levels by direction.
    if direction == "BUY":
        stop_loss = entry_price - stop_loss_distance
        take_profit = entry_price + take_profit_distance

    else:
        stop_loss = entry_price + stop_loss_distance
        take_profit = entry_price - take_profit_distance

    if stop_loss <= 0 or take_profit <= 0:
        raise ValueError(
            "Calculated price level is invalid"
        )

    return {
        "stop_loss": round(stop_loss, 2),
        "take_profit": round(take_profit, 2),
        "stop_loss_distance": round(
            stop_loss_distance,
            2,
        ),
        "take_profit_distance": round(
            take_profit_distance,
            2,
        ),
        "reward_risk_ratio": round(
            take_profit_distance / stop_loss_distance,
            2,
        ),
    }
