
import hmac

from flask import (
    Blueprint,
    current_app,
    jsonify,
    redirect,
    request,
)
from flask_jwt_extended import jwt_required

from ..security import current_user
from .flutterwave import (
    initialize_payment,
    verify_and_activate,
)


bp = Blueprint(
    "payments",
    __name__,
    url_prefix="/api/payments",
)


def _json_error(message, status):
    return jsonify({"error": message}), status


def _webhook_signature_is_valid():
    supplied = request.headers.get("verif-hash", "")
    expected = current_app.config.get(
        "FLW_WEBHOOK_HASH",
        "",
    )

    if not isinstance(supplied, str):
        return False

    if not isinstance(expected, str) or not expected:
        current_app.logger.error(
            "Flutterwave webhook hash is not configured."
        )
        return False

    return hmac.compare_digest(supplied, expected)


@bp.post("/flutterwave/initialize")
@jwt_required()
def initialize():
    data = request.get_json(silent=True)

    if not isinstance(data, dict):
        return _json_error("invalid_request_body", 400)

    plan_code = str(
        data.get("plan_code", "")
    ).strip()

    currency = str(
        data.get("currency", "USD")
    ).strip().upper()

    if not plan_code:
        return _json_error("plan_code_required", 400)

    if not currency:
        return _json_error("currency_required", 400)

    try:
        payment, checkout_url = initialize_payment(
            current_user(),
            plan_code,
            currency,
        )

        return jsonify(
            status="pending",
            tx_ref=payment.tx_ref,
            checkout_url=checkout_url,
        ), 201

    except (ValueError, RuntimeError) as exc:
        return _json_error(str(exc), 400)

    except Exception:
        current_app.logger.exception(
            "Flutterwave payment initialization failed."
        )

        return _json_error(
            "payment_initialization_failed",
            502,
        )


@bp.get("/flutterwave/return")
def flutterwave_return():
    """
    Flutterwave browser return.

    Browser query parameters are never accepted as proof of payment.
    The transaction is independently verified with Flutterwave.
    """

    tx_ref = str(
        request.args.get("tx_ref", "")
    ).strip()

    transaction_id = str(
        request.args.get("transaction_id", "")
    ).strip()

    if not tx_ref or not transaction_id:
        return redirect(
            "/?payment=verification_failed",
            code=303,
        )

    try:
        payment = verify_and_activate(
            tx_ref,
            transaction_id,
        )

        if str(payment.status).upper() == "SUCCESS":
            return redirect(
                "/?payment=success",
                code=303,
            )

        return redirect(
            "/?payment=pending",
            code=303,
        )

    except ValueError:
        current_app.logger.warning(
            "Flutterwave return verification rejected. "
            "Reference: %s",
            tx_ref,
        )

        return redirect(
            "/?payment=verification_failed",
            code=303,
        )

    except Exception:
        current_app.logger.exception(
            "Flutterwave return verification failed. "
            "Reference: %s",
            tx_ref,
        )

        return redirect(
            "/?payment=verification_failed",
            code=303,
        )


@bp.post("/flutterwave/webhook")
def webhook():
    """
    Verify signed Flutterwave charge.completed events.

    The webhook signature is checked before processing.
    Payment activation is performed only by verify_and_activate(),
    which independently verifies the transaction with Flutterwave.
    """

    if not _webhook_signature_is_valid():
        return _json_error(
            "invalid_webhook_signature",
            401,
        )

    payload = request.get_json(silent=True)

    if not isinstance(payload, dict):
        return _json_error(
            "invalid_webhook_payload",
            400,
        )

    event_name = str(
        payload.get("event", "")
    ).strip().lower()

    if event_name != "charge.completed":
        return jsonify(
            ok=True,
            ignored=True,
        ), 200

    data = payload.get("data")

    if not isinstance(data, dict):
        return _json_error(
            "invalid_webhook_data",
            400,
        )

    provider_status = str(
        data.get("status", "")
    ).strip().lower()

    if provider_status != "successful":
        return jsonify(
            ok=True,
            ignored=True,
        ), 200

    tx_ref = str(
        data.get("tx_ref", "")
    ).strip()

    transaction_id = str(
        data.get("id", "")
    ).strip()

    if not tx_ref or not transaction_id:
        return _json_error(
            "transaction_reference_and_id_required",
            400,
        )

    try:
        payment = verify_and_activate(
            tx_ref,
            transaction_id,
        )

        return jsonify(
            ok=True,
            status=str(payment.status).upper(),
            tx_ref=payment.tx_ref,
        ), 200

    except ValueError as exc:
        current_app.logger.warning(
            "Flutterwave webhook verification rejected. "
            "Reference: %s. Reason: %s",
            tx_ref,
            str(exc),
        )

        return _json_error(
            "payment_verification_rejected",
            400,
        )

    except Exception:
        current_app.logger.exception(
            "Flutterwave webhook processing failed. "
            "Reference: %s",
            tx_ref,
        )

        return _json_error(
            "payment_webhook_processing_failed",
            500,
        )
