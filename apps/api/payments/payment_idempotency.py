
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

    Duplicate deliveries return the existing record.
    Changed payloads under the same event key are rejected.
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
        existing = PaymentWebhookEvent.query.filter_by(
            event_key=event_key
        ).first()

        if existing is None:
            return None

        if existing.event_type != event_type:
            raise ValueError("webhook_event_type_mismatch")

        if existing.payload_hash != digest:
            raise ValueError("webhook_payload_mismatch")

        return existing

    existing = get_existing()

    if existing:
        return existing, False

    event = PaymentWebhookEvent(
        event_key=event_key,
        event_type=event_type,
        payload_hash=digest,
        processed=False,
    )

    try:
        # A savepoint protects other pending session work if a
        # simultaneous request inserts the same unique event key.
        with db.session.begin_nested():
            db.session.add(event)
            db.session.flush()

        # Persist the event before payment processing begins.
        db.session.commit()

        return event, True

    except IntegrityError:
        # The savepoint has been rolled back. Check whether another
        # webhook request inserted the same event.
        existing = get_existing()

        if existing:
            return existing, False

        raise

    except Exception:
        db.session.rollback()
        raise
