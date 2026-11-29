
"""Parse and deduplicate verified Flutterwave payment events.

The route must validate Flutterwave's webhook signature before
calling this module.

Payment activation must still use server-side transaction verification.
"""

from .payment_idempotency import record_event


def accept_completed_event(payload):
    """Register a Flutterwave charge.completed event."""

    if not isinstance(payload, dict):
        raise ValueError("invalid_webhook_payload")

    event_type = str(
        payload.get("event") or ""
    ).strip()

    if event_type != "charge.completed":
        raise ValueError("unsupported_webhook_event")

    data = payload.get("data")

    if not isinstance(data, dict):
        raise ValueError("invalid_webhook_data")

    # Prefer Flutterwave's transaction ID.
    # Fall back to tx_ref only if the transaction ID is unavailable.
    provider_event_id = (
        data.get("id")
        or data.get("tx_ref")
    )

    if provider_event_id is None:
        raise ValueError("webhook_event_key_missing")

    provider_event_id = str(
        provider_event_id
    ).strip()

    if not provider_event_id:
        raise ValueError("webhook_event_key_missing")

    # Prefix + event type + identifier must fit the database limit.
    event_key = (
        f"flutterwave:{event_type}:{provider_event_id}"
    )

    if len(event_key) > 160:
        raise ValueError("webhook_event_key_too_long")

    event, created = record_event(
        event_key=event_key,
        event_type=event_type,
        payload=payload,
    )

    return event, created
