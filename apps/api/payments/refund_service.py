
"""Verified Flutterwave v3 refund initiation and refund accounting.

Provider-confirmed refunds are recorded separately from internal
subscription and wallet accounting.

A completed provider refund must never be downgraded because a
subsequent internal operation fails.
"""

from decimal import Decimal, InvalidOperation
from datetime import datetime, timezone

import requests
from flask import current_app

from ..extensions import db
from ..models import Payment, PaymentRefund


FLUTTERWAVE_API = "https://api.flutterwave.com/v3"

TERMINAL_SUCCESS = {
    "SUCCESS",
    "COMPLETED",
    "REFUNDED",
}

ACTIVE_REFUND = {
    "REQUESTED",
    "PENDING",
    "PROCESSING",
    "PENDING_REVIEW",
    "SUCCESS",
    "COMPLETED",
    "REFUNDED",
}

COMPLETED_PROVIDER_STATUSES = {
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

FAILED_PROVIDER_STATUSES = {
    "failed",
    "error",
    "cancelled",
}


def _money(value):
    """Convert a value into a finite Decimal amount."""

    try:
        amount = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError("valid_money_amount_required")

    if not amount.is_finite():
        raise ValueError("invalid_money_amount")

    return amount


def _refund_amount(value):
    """Validate a positive refund amount with two decimal places."""

    amount = _money(value)

    try:
        rounded = amount.quantize(Decimal("0.01"))
    except InvalidOperation:
        raise ValueError("invalid_refund_amount_precision")

    if amount <= 0 or amount != rounded:
        raise ValueError("invalid_refund_amount_precision")

    return amount


def _completed_refund_total(payment_id):
    """Calculate all provider-confirmed refunds for one payment."""

    refunds = (
        PaymentRefund.query
        .filter_by(payment_id=payment_id)
        .with_for_update()
        .all()
    )

    return sum(
        (
            _money(refund.amount)
            for refund in refunds
            if str(refund.status).upper() in TERMINAL_SUCCESS
        ),
        Decimal("0.00"),
    )


def _active_refund_reservations(payment_id):
    """Calculate refund amounts already reserved or completed."""

    refunds = (
        PaymentRefund.query
        .filter_by(payment_id=payment_id)
        .with_for_update()
        .all()
    )

    return sum(
        (
            _money(refund.amount)
            for refund in refunds
            if str(refund.status).upper() in ACTIVE_REFUND
        ),
        Decimal("0.00"),
    )


def _provider_secret():
    secret = str(
        current_app.config.get("FLW_SECRET_KEY") or ""
    ).strip()

    if not secret:
        raise RuntimeError(
            "Flutterwave secret key is not configured"
        )

    return secret


def _provider_refund_status(data):
    """Translate Flutterwave refund statuses into internal statuses."""

    status = str(
        data.get("status") or "processing"
    ).strip().lower()

    if status in COMPLETED_PROVIDER_STATUSES:
        return "COMPLETED"

    if status in FAILED_PROVIDER_STATUSES:
        return "FAILED"

    return "PROCESSING"


def _finish_completed_refund(refund, payment):
    """
    Complete internal accounting for a provider-confirmed refund.

    If an internal step fails, the refund remains COMPLETED.
    A later retry can safely finish the remaining accounting.
    """

    if str(refund.status).upper() not in TERMINAL_SUCCESS:
        raise ValueError("provider_confirmed_completed_refund_required")

    from .wallet_service import post_completed_refund

    # This operation is idempotent through the wallet ledger.
    post_completed_refund(refund)

    # Apply subscription policy only after ledger posting.
    apply_completed_refund_policy(payment)

    # Notification failure must not reverse a completed refund.
    try:
        from .payment_notifications import notify_payment

        notify_payment(
            payment.user_id,
            "REFUNDED",
            payment.tx_ref,
            payment.plan_code,
        )

    except Exception:
        current_app.logger.exception(
            "Refund completed, but customer notification failed. "
            "Refund ID: %s",
            refund.id,
        )

    return refund


def initiate_provider_refund(
    payment_id,
    amount,
    currency,
    comments="Customer refund",
):
    """
    Initiate a Flutterwave refund against a verified payment.

    Uncertain provider responses remain reserved for reconciliation.
    Completed provider refunds are never downgraded by internal errors.
    """

    amount = _refund_amount(amount)
    currency = str(currency or "").upper().strip()

    if len(currency) != 3:
        raise ValueError("invalid_refund_currency")

    try:
        payment = (
            Payment.query
            .filter_by(id=payment_id)
            .with_for_update()
            .first()
        )

        if (
            not payment
            or payment.status != "SUCCESS"
            or not payment.provider_id
        ):
            raise ValueError(
                "verified_successful_payment_required"
            )

        if currency != payment.currency:
            raise ValueError("invalid_refund_currency")

        if not str(payment.provider_id).isdigit():
            raise ValueError(
                "provider_transaction_id_invalid"
            )

        payment_amount = _money(payment.amount)

        reserved = _active_refund_reservations(payment.id)

        if reserved + amount > payment_amount:
            raise ValueError(
                "refund_total_exceeds_payment"
            )

        secret = _provider_secret()

        row = PaymentRefund(
            payment_id=payment.id,
            amount=amount,
            currency=currency,
            status="REQUESTED",
        )

        db.session.add(row)

        # Commit the reservation before contacting Flutterwave.
        # This prevents another request from reserving the same funds.
        db.session.commit()

    except Exception:
        db.session.rollback()
        raise

    url = (
        f"{FLUTTERWAVE_API}/transactions/"
        f"{payment.provider_id}/refund"
    )

    headers = {
        "Authorization": f"Bearer {secret}",
        "Content-Type": "application/json",
    }

    payload = {
        "amount": str(amount),
        "comments": str(comments or "Customer refund")[:200],
    }

    # Only provider-request errors are handled in this block.
    # Internal accounting happens separately below.
    try:
        response = requests.post(
            url,
            headers=headers,
            json=payload,
            timeout=(5, 25),
        )

        response.raise_for_status()

        body = response.json()

        if not isinstance(body, dict):
            raise RuntimeError(
                "invalid_flutterwave_refund_response"
            )

        if body.get("status") != "success":
            raise RuntimeError(
                "flutterwave_refund_not_accepted"
            )

        data = body.get("data")

        if not isinstance(data, dict):
            raise RuntimeError(
                "flutterwave_refund_data_missing"
            )

        provider_refund_id = str(
            data.get("id") or data.get("flw_ref") or ""
        ).strip()

        if not provider_refund_id:
            # The request may have succeeded, but without a stable
            # provider identifier we cannot safely reconcile it.
            row.status = "PENDING_REVIEW"
            db.session.commit()

            raise RuntimeError(
                "flutterwave_refund_identifier_missing"
            )

        row.provider_refund_id = provider_refund_id

        provider_status = _provider_refund_status(data)

        if provider_status == "COMPLETED":
            row.status = "COMPLETED"

        elif provider_status == "FAILED":
            row.status = "FAILED"

        else:
            row.status = "PROCESSING"

        # Save provider confirmation before internal accounting.
        db.session.commit()

    except requests.HTTPError as exc:
        status_code = (
            getattr(
                getattr(exc, "response", None),
                "status_code",
                0,
            )
            or 0
        )

        try:
            row.status = (
                "FAILED"
                if 400 <= status_code < 500
                else "PENDING_REVIEW"
            )
            db.session.commit()

        except Exception:
            db.session.rollback()
            current_app.logger.exception(
                "Could not save refund provider error status"
            )

        raise

    except requests.RequestException:
        # A timeout or connection failure does not prove the provider
        # rejected the refund. Keep the reservation for reconciliation.
        try:
            row.status = "PENDING_REVIEW"
            db.session.commit()

        except Exception:
            db.session.rollback()
            current_app.logger.exception(
                "Could not save uncertain refund status"
            )

        raise

    except Exception:
        # Do not assume that a malformed or incomplete response means
        # the provider rejected the refund.
        try:
            if row.status not in TERMINAL_SUCCESS:
                row.status = "PENDING_REVIEW"

            db.session.commit()

        except Exception:
            db.session.rollback()
            current_app.logger.exception(
                "Could not save refund response status"
            )

        raise

    # Provider processing is finished. Internal accounting is separate.
    # Any failure here leaves a confirmed refund marked COMPLETED.
    if row.status == "COMPLETED":
        try:
            return _finish_completed_refund(row, payment)

        except Exception:
            current_app.logger.exception(
                "Provider refund completed, but internal accounting "
                "needs retry. Refund ID: %s",
                row.id,
            )
            raise

    return row


def apply_completed_refund_policy(payment):
    """
    Revoke a purchased subscription only after cumulative full refunds.

    Preserve access from other active subscriptions.
    Stop trading accounts only when the customer has no remaining
    active entitlement.
    """

    if payment is None:
        raise ValueError("payment_required")

    try:
        payment = (
            Payment.query
            .filter_by(id=payment.id)
            .with_for_update()
            .first()
        )

        if payment is None:
            raise ValueError("refund_payment_not_found")

        total = _completed_refund_total(payment.id)
        original_amount = _money(payment.amount)

        if total < original_amount:
            return False

        if total > original_amount:
            raise ValueError(
                "total_refunds_exceed_original_payment"
            )

        from ..models import (
            Subscription,
            Entitlement,
            TradingAccount,
        )

        from ..licences.service import active_entitlement
        from ..security.audit_service import record_audit

        subscription = (
            Subscription.query
            .filter_by(payment_id=payment.id)
            .with_for_update()
            .first()
        )

        changed = False

        if subscription and subscription.status != "REFUNDED":
            subscription.status = "REFUNDED"
            changed = True

        now = datetime.now(timezone.utc)

        other_subscriptions = (
            Subscription.query
            .filter(
                Subscription.user_id == payment.user_id,
                Subscription.payment_id != payment.id,
                Subscription.status == "ACTIVE",
            )
            .with_for_update()
            .all()
        )

        valid_other_expiries = []

        for item in other_subscriptions:
            expiry = item.expires_at

            if expiry is None:
                continue

            if expiry.tzinfo is None:
                expiry = expiry.replace(tzinfo=timezone.utc)

            if expiry > now:
                valid_other_expiries.append(expiry)

        paid_entitlements = (
            Entitlement.query
            .filter_by(
                user_id=payment.user_id,
                code="BOSSMODE30D",
                status="ACTIVE",
            )
            .with_for_update()
            .all()
        )

        if valid_other_expiries:
            latest_expiry = max(valid_other_expiries)

            for entitlement in paid_entitlements:
                old_expiry = entitlement.expires_at

                if old_expiry is None or old_expiry != latest_expiry:
                    entitlement.expires_at = latest_expiry
                    changed = True

        else:
            for entitlement in paid_entitlements:
                entitlement.status = "REVOKED"
                changed = True

        # Only stop accounts if no entitlement remains active.
        if active_entitlement(payment.user_id, now) is None:
            accounts = (
                TradingAccount.query
                .filter_by(owner_id=payment.user_id)
                .with_for_update()
                .all()
            )

            for account in accounts:
                if account.desired_state != "STOPPED":
                    account.desired_state = "STOPPED"
                    changed = True

        if changed:
            record_audit(
                "payment.refund.completed",
                None,
                "payment",
                payment.id,
                {
                    "refunded_total": str(total),
                    "original_amount": str(original_amount),
                },
                None,
            )

        db.session.commit()
        return True

    except Exception:
        db.session.rollback()
        raise
