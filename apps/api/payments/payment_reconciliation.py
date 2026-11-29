
"""Reconciliation utilities for matching provider transactions
and internal payment ledger entries.

This module reports inconsistencies. It does not activate payments
or create wallet credits.
"""

from decimal import Decimal, InvalidOperation

from ..models import Payment, WalletTransaction


def reconcile_payment(
    tx_ref,
    provider_transaction_id,
    amount,
    currency,
):
    """Compare a payment against provider and wallet ledger details."""

    tx_ref = str(tx_ref or "").strip()
    provider_transaction_id = str(
        provider_transaction_id or ""
    ).strip()

    if not tx_ref:
        return {
            "status": "UNMATCHED",
            "reason": "missing_payment_reference",
        }

    if not provider_transaction_id:
        return {
            "status": "UNMATCHED",
            "reason": "missing_provider_transaction_id",
        }

    payment = Payment.query.filter_by(
        tx_ref=tx_ref
    ).first()

    if payment is None:
        return {
            "status": "UNMATCHED",
            "reason": "unknown_reference",
        }

    if str(payment.provider_id or "") != provider_transaction_id:
        return {
            "status": "UNMATCHED",
            "reason": "provider_id_mismatch",
            "payment_id": payment.id,
        }

    try:
        expected_amount = Decimal(str(payment.amount))
        actual_amount = Decimal(str(amount))
    except (InvalidOperation, TypeError, ValueError):
        return {
            "status": "UNMATCHED",
            "reason": "invalid_amount",
            "payment_id": payment.id,
        }

    if (
        not expected_amount.is_finite()
        or not actual_amount.is_finite()
        or expected_amount != actual_amount
    ):
        return {
            "status": "UNMATCHED",
            "reason": "amount_mismatch",
            "payment_id": payment.id,
        }

    expected_currency = str(
        payment.currency or ""
    ).strip().upper()

    actual_currency = str(
        currency or ""
    ).strip().upper()

    if not expected_currency or expected_currency != actual_currency:
        return {
            "status": "UNMATCHED",
            "reason": "currency_mismatch",
            "payment_id": payment.id,
        }

    ledger = WalletTransaction.query.filter_by(
        payment_id=payment.id
    ).first()

    if ledger is None:
        return {
            "status": "LEDGER_MISSING",
            "payment_id": payment.id,
            "payment_status": payment.status,
        }

    # Check that the ledger entry agrees with the payment.
    try:
        ledger_amount = Decimal(str(ledger.amount))
    except (InvalidOperation, TypeError, ValueError):
        return {
            "status": "LEDGER_MISMATCH",
            "reason": "invalid_ledger_amount",
            "payment_id": payment.id,
        }

    if (
        not ledger_amount.is_finite()
        or ledger_amount != expected_amount
    ):
        return {
            "status": "LEDGER_MISMATCH",
            "reason": "ledger_amount_mismatch",
            "payment_id": payment.id,
        }

    if str(ledger.currency or "").strip().upper() != expected_currency:
        return {
            "status": "LEDGER_MISMATCH",
            "reason": "ledger_currency_mismatch",
            "payment_id": payment.id,
        }

    if str(ledger.provider_transaction_id or "") != provider_transaction_id:
        return {
            "status": "LEDGER_MISMATCH",
            "reason": "ledger_provider_id_mismatch",
            "payment_id": payment.id,
        }

    return {
        "status": "MATCHED",
        "payment_id": payment.id,
        "payment_status": payment.status,
        "ledger_status": ledger.status,
    }
