
import hmac

from flask import Blueprint, request, jsonify, current_app
from flask_jwt_extended import jwt_required

from ..security import current_user
from .flutterwave import initialize_payment, verify_and_activate


bp = Blueprint("payments", __name__, url_prefix="/api/payments")


def _verify_webhook_signature():
    supplied = request.headers.get("verif-hash", "")
    expected = str(
        current_app.config.get("FLW_WEBHOOK_HASH") or ""
    )

    return bool(
        expected
        and supplied
        and hmac.compare_digest(supplied, expected)
    )


def _get_event(event_key, event_type, payload):
    """Create or retrieve a persistent webhook event."""

    from .payment_idempotency import record_event

    event, created = record_event(
        event_key=event_key,
        event_type=event_type,
        payload=payload,
    )

    # Lock the event so simultaneous provider retries cannot
    # process the same event at the same time.
    from ..models import PaymentWebhookEvent

    locked = (
        PaymentWebhookEvent.query
        .filter_by(id=event.id)
        .with_for_update()
        .first()
    )

    if locked is None:
        raise RuntimeError("webhook_event_not_found")

    return locked, created


@bp.post("/flutterwave/initialize")
@jwt_required()
def initialize():
    data = request.get_json(silent=True) or {}

    if not isinstance(data, dict):
        return jsonify(error="invalid_payment_request"), 400

    try:
        payment, checkout_url = initialize_payment(
            current_user(),
            str(data.get("plan_code", "")),
            str(data.get("currency", "USD")).upper(),
        )

        return jsonify(
            tx_ref=payment.tx_ref,
            checkout_url=checkout_url,
        ), 201

    except (ValueError, RuntimeError) as exc:
        return jsonify(error=str(exc)), 400

    except Exception:
        current_app.logger.exception(
            "Payment initialization failed"
        )
        return jsonify(
            error="payment_initialization_failed"
        ), 502


@bp.post("/flutterwave/webhook")
def webhook():
    if not _verify_webhook_signature():
        return jsonify(
            error="invalid_webhook_signature"
        ), 401

    payload = request.get_json(silent=True)

    if not isinstance(payload, dict):
        return jsonify(
            error="invalid_webhook_payload"
        ), 400

    data = payload.get("data") or {}

    if not isinstance(data, dict):
        return jsonify(
            error="invalid_webhook_data"
        ), 400

    if (
        payload.get("event") != "charge.completed"
        or str(data.get("status", "")).lower() != "successful"
    ):
        return jsonify(ok=True, ignored=True), 200

    tx_ref = str(data.get("tx_ref") or "").strip()
    transaction_id = str(data.get("id") or "").strip()

    if not tx_ref or not transaction_id:
        return jsonify(
            error="payment_identifiers_required"
        ), 400

    try:
        from ..extensions import db

        from .webhook_service import accept_completed_event

        event, created = accept_completed_event(payload)

        event = _get_event(
            event.event_key,
            event.event_type,
            payload,
        )[0]

        if event.processed:
            return jsonify(
                ok=True,
                duplicate=True,
            ), 200

        # This function must still verify the transaction directly
        # with Flutterwave before activating the subscription.
        verify_and_activate(
            tx_ref,
            transaction_id,
        )

        event.processed = True
        db.session.commit()

        return jsonify(ok=True), 200

    except Exception:
        from ..extensions import db

        db.session.rollback()

        current_app.logger.exception(
            "Payment webhook verification failed"
        )

        # The event remains unprocessed so a provider retry
        # can attempt verification again.
        return jsonify(
            error="payment_webhook_processing_failed"
        ), 500


@bp.post("/flutterwave/refund-webhook")
def refund_webhook():
    if not _verify_webhook_signature():
        return jsonify(
            error="invalid_webhook_signature"
        ), 401

    payload = request.get_json(silent=True)

    if not isinstance(payload, dict):
        return jsonify(
            error="invalid_refund_webhook_payload"
        ), 400

    data = payload.get("data") or {}

    if not isinstance(data, dict):
        return jsonify(
            error="invalid_refund_webhook_data"
        ), 400

    refund_id = str(
        data.get("id")
        or data.get("refund_id")
        or data.get("flw_ref")
        or ""
    ).strip()

    provider_status = str(
        data.get("status") or ""
    ).strip().lower()

    if not refund_id or not provider_status:
        return jsonify(
            error="refund_id_and_status_required"
        ), 400

    completed_statuses = {
        "completed-bank-transfer",
        "completed-momo",
        "completed-mpgs",
        "completed-offline",
        "completed-preauth",
        "succeeded",
        "success",
        "successful",
        "refunded",
    }

    failed_statuses = {
        "failed",
        "error",
        "cancelled",
    }

    try:
        from ..extensions import db
        from ..models import PaymentRefund, Payment

        # Include status in the event key. A later COMPLETED event
        # must not be mistaken for an earlier PROCESSING event.
        event_type = str(
            payload.get("event") or "refund.updated"
        ).strip()[:80]

        event_key = (
            f"flutterwave:refund:{refund_id}:"
            f"{provider_status}"
        )

        event, _ = _get_event(
            event_key,
            event_type,
            payload,
        )

        if event.processed:
            return jsonify(
                ok=True,
                duplicate=True,
            ), 200

        refund = (
            PaymentRefund.query
            .filter_by(provider_refund_id=refund_id)
            .with_for_update()
            .first()
        )

        if refund is None:
            # Keep this event unprocessed. If the refund record
            # is created later, a provider retry can reconcile it.
            return jsonify(
                ok=True,
                ignored=True,
                reason="refund_record_not_found",
            ), 200

        current_status = str(refund.status).upper()

        if provider_status in completed_statuses:
            # Provider-confirmed completion is authoritative.
            refund.status = "COMPLETED"

        elif current_status == "COMPLETED":
            # Never downgrade a completed refund because of an
            # older or delayed provider event.
            pass

        elif current_status == "FAILED":
            # Do not downgrade a terminal failure to PROCESSING.
            pass

        elif provider_status in failed_statuses:
            refund.status = "FAILED"

        else:
            refund.status = "PROCESSING"

        # Save provider status before doing wallet or subscription
        # accounting. A failure afterwards must not undo completion.
        db.session.commit()

        if refund.status == "COMPLETED":
            payment = (
                Payment.query
                .filter_by(id=refund.payment_id)
                .first()
            )

            if payment is None:
                raise RuntimeError(
                    "refund_payment_not_found"
                )

            # This helper is supplied by the replacement
            # refund_service.py. Wallet posting is idempotent,
            # and notification failures are handled separately.
            from .refund_service import (
                _finish_completed_refund,
            )

            _finish_completed_refund(
                refund,
                payment,
            )

        # Mark the webhook processed only after all required
        # internal accounting has completed.
        event.processed = True
        db.session.commit()

        return jsonify(
            ok=True,
            status=refund.status,
        ), 200

    except Exception:
        from ..extensions import db

        db.session.rollback()

        current_app.logger.exception(
            "Refund webhook processing failed"
        )

        # Return an error so Flutterwave can retry.
        # The provider-confirmed refund status remains committed.
        return jsonify(
            error="refund_webhook_processing_failed"
        ), 500


@bp.post("/flutterwave/dispute-webhook")
def dispute_webhook():
    if not _verify_webhook_signature():
        return jsonify(
            error="invalid_webhook_signature"
        ), 401

    payload = request.get_json(silent=True)

    if not isinstance(payload, dict):
        return jsonify(
            error="invalid_dispute_webhook_payload"
        ), 400

    data = payload.get("data") or {}

    if not isinstance(data, dict):
        return jsonify(
            error="invalid_dispute_webhook_data"
        ), 400

    case_id = str(
        data.get("case_id")
        or data.get("id")
        or ""
    ).strip()

    transaction_id = str(
        data.get("transaction_id")
        or data.get("flw_id")
        or ""
    ).strip()

    tx_ref = str(
        data.get("tx_ref") or ""
    ).strip()

    status = str(
        data.get("status")
        or payload.get("event")
        or "OPEN"
    ).upper()[:24]

    if not case_id or (
        not transaction_id and not tx_ref
    ):
        return jsonify(
            error="dispute_identifiers_required"
        ), 400

    try:
        from ..extensions import db
        from ..models import (
            Payment,
            PaymentDispute,
        )

        event_type = str(
            payload.get("event") or "dispute.updated"
        ).strip()[:80]

        event_key = (
            f"flutterwave:dispute:{case_id}:{status}"
        )

        event, _ = _get_event(
            event_key,
            event_type,
            payload,
        )

        if event.processed:
            return jsonify(
                ok=True,
                duplicate=True,
            ), 200

        payment = None

        if transaction_id:
            payment = Payment.query.filter_by(
                provider_id=transaction_id
            ).first()

        if payment is None and tx_ref:
            payment = Payment.query.filter_by(
                tx_ref=tx_ref
            ).first()

        if payment is None:
            return jsonify(
                ok=True,
                ignored=True,
                reason="payment_not_found",
            ), 200

        dispute = (
            PaymentDispute.query
            .filter_by(provider_case_id=case_id)
            .with_for_update()
            .first()
        )

        details = {
            "reason": str(
                data.get("reason") or ""
            )[:300],
            "amount": str(
                data.get("amount") or ""
            ),
            "currency": str(
                data.get("currency") or ""
            )[:3],
            "event": str(
                payload.get("event") or ""
            )[:80],
        }

        if dispute is None:
            dispute = PaymentDispute(
                payment_id=payment.id,
                provider_case_id=case_id,
                status=status,
                details=details,
            )
            db.session.add(dispute)

        else:
            dispute.status = status
            dispute.details = details

        db.session.flush()

        event.processed = True
        db.session.commit()

        return jsonify(
            ok=True,
            dispute_id=dispute.id,
            status=dispute.status,
        ), 200

    except Exception:
        from ..extensions import db

        db.session.rollback()

        current_app.logger.exception(
            "Dispute webhook processing failed"
        )

        return jsonify(
            error="dispute_webhook_processing_failed"
        ), 500
