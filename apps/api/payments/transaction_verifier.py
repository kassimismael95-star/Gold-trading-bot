
"""Server-side Flutterwave transaction verification.

Never trusts browser callbacks or webhook payloads as proof of payment.
"""

from decimal import Decimal, InvalidOperation

import requests
from flask import current_app

from ..models import Payment, User


FLUTTERWAVE_API = "https://api.flutterwave.com/v3"


def verify_transaction(transaction_id, payment=None):
    """Verify a transaction directly with Flutterwave."""

    transaction_id = str(transaction_id or "").strip()

    if not transaction_id or not transaction_id.isdigit():
        raise ValueError("invalid_provider_transaction_id")

    secret = str(
        current_app.config.get("FLW_SECRET_KEY") or ""
    ).strip()

    if not secret:
        raise RuntimeError(
            "flutterwave_secret_not_configured"
        )

    response = requests.get(
        f"{FLUTTERWAVE_API}/transactions/{transaction_id}/verify",
        headers={
            "Authorization": f"Bearer {secret}",
            "Content-Type": "application/json",
        },
        timeout=(5, 20),
    )

    response.raise_for_status()

    try:
        body = response.json()
    except ValueError as exc:
        raise ValueError(
            "invalid_provider_verification_response"
        ) from exc

    if not isinstance(body, dict):
        raise ValueError(
            "invalid_provider_verification_response"
        )

    if body.get("status") != "success":
        raise ValueError("provider_verification_failed")

    data = body.get("data")

    if not isinstance(data, dict):
        raise ValueError(
            "invalid_provider_transaction_data"
        )

    if data.get("status") != "successful":
        raise ValueError("transaction_not_successful")

    # When called without a Payment, return the verified provider data.
    if payment is None:
        return data

    if str(data.get("id", "")) != transaction_id:
        raise ValueError(
            "provider_transaction_id_mismatch"
        )

    if str(data.get("tx_ref", "")).strip() != str(payment.tx_ref):
        raise ValueError("payment_reference_mismatch")

    provider_currency = str(
        data.get("currency") or ""
    ).strip().upper()

    payment_currency = str(
        payment.currency or ""
    ).strip().upper()

    if not provider_currency or provider_currency != payment_currency:
        raise ValueError("payment_currency_mismatch")

    try:
        verified_amount = Decimal(str(data.get("amount")))
        expected_amount = Decimal(str(payment.amount))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError("invalid_verified_amount")

    if (
        not verified_amount.is_finite()
        or not expected_amount.is_finite()
        or verified_amount != expected_amount
    ):
        raise ValueError("payment_amount_mismatch")

    # Require the verified customer identity to match the payment owner.
    customer = data.get("customer")

    if not isinstance(customer, dict):
        raise ValueError("verified_customer_missing")

    provider_email = str(
        customer.get("email") or ""
    ).strip().lower()

    owner = User.query.get(payment.user_id)

    if owner is None or not owner.email:
        raise ValueError("payment_owner_email_missing")

    owner_email = str(owner.email).strip().lower()

    if not provider_email or provider_email != owner_email:
        raise ValueError("payment_customer_mismatch")

    # Prevent one provider transaction from being applied to
    # more than one internal payment.
    duplicate = Payment.query.filter(
        Payment.provider_id == transaction_id,
        Payment.id != payment.id,
    ).first()

    if duplicate is not None:
        raise ValueError("transaction_already_applied")

    return data
