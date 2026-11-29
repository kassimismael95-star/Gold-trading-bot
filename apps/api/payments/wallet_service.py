
"""Append-only internal wallet ledger.

Provider balances and actual Flutterwave settlements are tracked separately.
Only provider-confirmed payments and refunds may be posted.
"""

from decimal import Decimal, InvalidOperation
from datetime import datetime, timezone

from sqlalchemy.exc import IntegrityError

from ..extensions import db
from ..models import (
    Wallet,
    WalletTransaction,
    Payment,
    PaymentRefund,
)


COMPLETED_REFUND_STATUSES = {
    "SUCCESS",
    "COMPLETED",
    "REFUNDED",
}


def _money(value):
    """Convert a value to a valid finite Decimal."""
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError("invalid_money_amount")

    if not amount.is_finite():
        raise ValueError("invalid_money_amount")

    return amount


def _existing_payment_transaction(payment):
    """Find an existing ledger entry for this payment."""
    return (
        WalletTransaction.query
        .filter_by(payment_id=payment.id)
        .first()
    )


def merchant_wallet(currency="USD"):
    """Get or safely create the merchant wallet for a currency."""

    currency = str(currency or "").upper().strip()

    if len(currency) != 3:
        raise ValueError("invalid_wallet_currency")

    wallet = (
        Wallet.query
        .filter_by(owner_user_id=None, currency=currency)
        .with_for_update()
        .first()
    )

    if wallet:
        return wallet

    # Use a savepoint so a concurrent wallet creation does not roll
    # back unrelated work in the outer database transaction.
    try:
        with db.session.begin_nested():
            wallet = Wallet(
                owner_user_id=None,
                currency=currency,
                ledger_balance=Decimal("0.00"),
            )
            db.session.add(wallet)
            db.session.flush()

        return wallet

    except IntegrityError:
        wallet = (
            Wallet.query
            .filter_by(owner_user_id=None, currency=currency)
            .with_for_update()
            .first()
        )

        if wallet:
            return wallet

        raise


def post_verified_payment(
    payment: Payment,
    provider_transaction_id: str,
):
    """
    Credit the merchant ledger once for a provider-verified payment.

    The database unique constraints are the final duplicate protection.
    """

    if payment is None:
        raise ValueError("payment_required")

    provider_transaction_id = str(
        provider_transaction_id or ""
    ).strip()

    if payment.status != "SUCCESS":
        raise ValueError("verified_successful_payment_required")

    if not provider_transaction_id:
        raise ValueError("provider_transaction_id_required")

    # The transaction ID must match the ID saved after verification.
    if str(payment.provider_id or "") != provider_transaction_id:
        raise ValueError("provider_transaction_id_mismatch")

    amount = _money(payment.amount)

    if amount <= 0:
        raise ValueError("payment_amount_must_be_positive")

    currency = str(payment.currency or "").upper().strip()

    if len(currency) != 3:
        raise ValueError("invalid_payment_currency")

    # Fast idempotency check.
    existing = _existing_payment_transaction(payment)

    if existing:
        if (
            existing.provider_transaction_id != provider_transaction_id
            or existing.currency != currency
            or _money(existing.amount) != amount
            or existing.kind != "PAYMENT"
        ):
            raise ValueError("existing_payment_ledger_entry_mismatch")

        return existing

    # Lock the merchant wallet before changing its balance.
    wallet = merchant_wallet(currency)

    # Check again after obtaining the wallet lock.
    existing = _existing_payment_transaction(payment)

    if existing:
        if (
            existing.provider_transaction_id != provider_transaction_id
            or existing.currency != currency
            or _money(existing.amount) != amount
            or existing.kind != "PAYMENT"
        ):
            raise ValueError("existing_payment_ledger_entry_mismatch")

        return existing

    row = WalletTransaction(
        wallet_id=wallet.id,
        payment_id=payment.id,
        provider_transaction_id=provider_transaction_id,
        reference=f"payment:{payment.tx_ref}",
        amount=amount,
        currency=currency,
        kind="PAYMENT",
        status="POSTED",
        provider_confirmed_at=datetime.now(timezone.utc),
    )

    try:
        # Keep the ledger entry and balance update together.
        with db.session.begin_nested():
            wallet.ledger_balance = (
                _money(wallet.ledger_balance or 0) + amount
            )

            db.session.add(row)
            db.session.flush()

        db.session.commit()
        return row

    except IntegrityError:
        db.session.rollback()

        # A concurrent request may have inserted the same payment.
        existing = _existing_payment_transaction(payment)

        if existing:
            if (
                existing.provider_transaction_id != provider_transaction_id
                or existing.currency != currency
                or _money(existing.amount) != amount
                or existing.kind != "PAYMENT"
            ):
                raise ValueError(
                    "existing_payment_ledger_entry_mismatch"
                )

            return existing

        raise


def ledger_totals(currency="USD"):
    """Return ledger-based income and payment reporting."""

    currency = str(currency or "").upper().strip()

    wallet = (
        Wallet.query
        .filter_by(owner_user_id=None, currency=currency)
        .first()
    )

    rows = (
        WalletTransaction.query
        .filter_by(currency=currency, status="POSTED")
        .all()
    )

    payment_rows = [
        row for row in rows
        if row.kind == "PAYMENT"
    ]

    refund_rows = [
        row for row in rows
        if row.kind == "REFUND"
    ]

    successful_income = sum(
        (_money(row.amount) for row in payment_rows),
        Decimal("0.00"),
    )

    refunded_amount = sum(
        (_money(row.amount) for row in refund_rows),
        Decimal("0.00"),
    )

    now = datetime.now(timezone.utc)
    today = now.date()
    current_month = (now.year, now.month)

    today_income = Decimal("0.00")
    month_income = Decimal("0.00")

    for row in payment_rows:
        confirmed_at = (
            row.provider_confirmed_at or row.created_at
        )

        if confirmed_at is None:
            continue

        # Handle timestamps stored without timezone information.
        if confirmed_at.tzinfo is None:
            confirmed_at = confirmed_at.replace(
                tzinfo=timezone.utc
            )

        confirmed_at = confirmed_at.astimezone(timezone.utc)

        if confirmed_at.date() == today:
            today_income += _money(row.amount)

        if (
            confirmed_at.year,
            confirmed_at.month,
        ) == current_month:
            month_income += _money(row.amount)

    failed_count = Payment.query.filter(
        Payment.currency == currency,
        Payment.status.in_(["FAILED", "INIT_FAILED"]),
    ).count()

    return {
        "currency": currency,
        "ledger_balance": str(
            _money(wallet.ledger_balance)
            if wallet else Decimal("0.00")
        ),
        "successful_income": str(successful_income),
        "net_income": str(
            successful_income - refunded_amount
        ),
        "today_income": str(today_income),
        "month_income": str(month_income),
        "pending_payments": Payment.query.filter_by(
            currency=currency,
            status="PENDING",
        ).count(),
        "failed_payments": failed_count,
        "refunded_amount": str(refunded_amount),
    }


def post_completed_refund(refund: PaymentRefund):
    """
    Deduct a provider-confirmed refund once.

    Supports partial refunds while preventing total recorded refunds
    from exceeding the original payment amount.
    """

    if refund is None:
        raise ValueError("refund_required")

    if str(refund.status).upper() not in COMPLETED_REFUND_STATUSES:
        raise ValueError("completed_refund_required")

    amount = _money(refund.amount)

    if amount <= 0:
        raise ValueError("refund_amount_must_be_positive")

    currency = str(refund.currency or "").upper().strip()

    if len(currency) != 3:
        raise ValueError("invalid_refund_currency")

    # Lock the original payment to serialize refund limit checks.
    payment = (
        Payment.query
        .filter_by(id=refund.payment_id)
        .with_for_update()
        .first()
    )

    if payment is None:
        raise ValueError("refund_payment_not_found")

    if payment.currency != currency:
        raise ValueError("refund_currency_does_not_match_payment")

    payment_amount = _money(payment.amount)

    if amount > payment_amount:
        raise ValueError("refund_exceeds_original_payment")

    reference = (
        f"refund:{refund.provider_refund_id or refund.id}"
    )

    provider_id = (
        f"refund-{refund.provider_refund_id or refund.id}"
    )

    existing = WalletTransaction.query.filter_by(
        reference=reference
    ).first()

    if existing:
        if (
            existing.currency != currency
            or _money(existing.amount) != amount
            or existing.kind != "REFUND"
        ):
            raise ValueError("existing_refund_ledger_entry_mismatch")

        return existing

    # Include all completed refunds against the same original payment.
    completed_refunds = (
        PaymentRefund.query
        .filter(
            PaymentRefund.payment_id == payment.id,
            PaymentRefund.status.in_(COMPLETED_REFUND_STATUSES),
        )
        .all()
    )

    total_refunded = sum(
        (_money(item.amount) for item in completed_refunds),
        Decimal("0.00"),
    )

    if total_refunded > payment_amount:
        raise ValueError("total_refunds_exceed_original_payment")

    wallet = merchant_wallet(currency)

    # Check again after obtaining the wallet lock.
    existing = WalletTransaction.query.filter_by(
        reference=reference
    ).first()

    if existing:
        if (
            existing.currency != currency
            or _money(existing.amount) != amount
            or existing.kind != "REFUND"
        ):
            raise ValueError("existing_refund_ledger_entry_mismatch")

        return existing

    row = WalletTransaction(
        wallet_id=wallet.id,
        payment_id=None,
        provider_transaction_id=provider_id,
        reference=reference,
        amount=amount,
        currency=currency,
        kind="REFUND",
        status="POSTED",
        provider_confirmed_at=datetime.now(timezone.utc),
    )

    try:
        with db.session.begin_nested():
            wallet.ledger_balance = (
                _money(wallet.ledger_balance or 0) - amount
            )

            db.session.add(row)
            db.session.flush()

        db.session.commit()
        return row

    except IntegrityError:
        db.session.rollback()

        existing = WalletTransaction.query.filter_by(
            reference=reference
        ).first()

        if existing:
            if (
                existing.currency != currency
                or _money(existing.amount) != amount
                or existing.kind != "REFUND"
            ):
                raise ValueError(
                    "existing_refund_ledger_entry_mismatch"
                )

            return existing

        raise
