
"""Database-backed idempotency helpers for payment webhook processing."""

from hashlib import sha256
import json

from sqlalchemy.exc import IntegrityError

from ..models import PaymentWebhookEvent
from ..extensions import db


def payload_digest(payload):
    """Create a stable SHA-256 digest of a webhook payload."""

    serialized = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=str,
    )

    return sha256(serialized.encode("utf-8")).hexdigest()


def record_event(event_key, event_type, payload):
    """
    Store a webhook event once.

    Returns:
        (event_record, created)

    The event key and event type identify the logical event.
    The first payload hash is retained for auditing.

    A repeated delivery with changed non-identity payload fields
    does not prevent an unprocessed event from being retried.
    """

    event_key = str(event_key or "").strip()
    event_type = str(event_type or "unknown").strip()

    if not event_key:
        raise ValueError("event_key_required")

    if len(event_key) > 160:
        raise ValueError("event_key_too_long")

    if not event_type:
        event_type = "unknown"

    if len(event_type) > 80:
        raise ValueError("event_type_too_long")

    if not isinstance(payload, dict):
        raise ValueError("webhook_payload_must_be_object")

    digest = payload_digest(payload)

    def get_existing():
        existing = (
            PaymentWebhookEvent.query
            .filter_by(event_key=event_key)
            .first()
        )

        if existing is None:
            return None

        if existing.event_type != event_type:
            raise ValueError(
                "webhook_event_type_mismatch"
            )

        # Preserve the original hash. A changed payload hash is
        # not sufficient reason to reject a legitimate retry.
        return existing

    existing = get_existing()

    if existing is not None:
        return existing, False

    event = PaymentWebhookEvent(
        event_key=event_key,
        event_type=event_type,
        payload_hash=digest,
        processed=False,
    )

    try:
        # Use a savepoint so a duplicate insert does not destroy
        # other pending database work in the session.
        with db.session.begin_nested():
            db.session.add(event)
            db.session.flush()

    except IntegrityError:
        # Another request may have inserted this unique event key.
        existing = get_existing()

        if existing is not None:
            return existing, False

        raise

    try:
        # Persist the event before processing its payment or refund.
        db.session.commit()

    except Exception:
        db.session.rollback()
        raise

    return event, True
