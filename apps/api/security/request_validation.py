
"""Strict validation helpers for API request data."""


def required_string(value, name, max_length=255):
    """Require a non-empty string within the configured length."""
    if not isinstance(value, str):
        raise ValueError(f"invalid_{name}")

    value = value.strip()

    if not value or len(value) > max_length:
        raise ValueError(f"invalid_{name}")

    return value


def positive_int(value, name):
    """Accept only a positive integer; reject booleans and decimals."""
    if isinstance(value, bool):
        raise ValueError(f"invalid_{name}")

    if isinstance(value, int):
        number = value
    elif isinstance(value, str) and value.strip().isdigit():
        number = int(value.strip())
    else:
        raise ValueError(f"invalid_{name}")

    if number <= 0:
        raise ValueError(f"invalid_{name}")

    return number


def json_object(value, name="payload", max_items=100):
    """Require a bounded dictionary suitable for a JSON request payload."""
    if not isinstance(value, dict) or len(value) > max_items:
        raise ValueError(f"invalid_{name}")

    return value
