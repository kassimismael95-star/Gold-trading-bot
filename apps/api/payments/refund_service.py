"""Verified Flutterwave v3 refund initiation and refund accounting."""
from decimal import Decimal, InvalidOperation
from datetime import datetime,timezone
import requests
from flask import current_app
from ..extensions import db
from ..models import Payment, PaymentRefund

TERMINAL_SUCCESS = {"SUCCESS", "COMPLETED", "REFUNDED"}
ACTIVE_REFUND = {"REQUESTED", "PENDING", "PROCESSING", "PENDING_REVIEW", "SUCCESS", "COMPLETED", "REFUNDED"}

def initiate_provider_refund(payment_id, amount, currency, comments="Customer refund"):
    payment = Payment.query.filter_by(id=payment_id).with_for_update().first()
    try:
        amount = Decimal(str(amount))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError("valid_refund_amount_required")

    currency = str(currency or "").upper().strip()
    if not payment or payment.status != "SUCCESS" or not payment.provider_id:
        raise ValueError("verified_successful_payment_required")
    try:
        rounded = amount.quantize(Decimal("0.01"))
    except InvalidOperation:
        raise ValueError("invalid_refund_amount_precision")
    if not amount.is_finite() or amount <= 0 or amount != rounded:
        raise ValueError("invalid_refund_amount_precision")
    if currency != payment.currency:
        raise ValueError("invalid_refund_currency")
    if not str(payment.provider_id).isdigit():
        raise ValueError("provider_transaction_id_invalid")

    refunds = PaymentRefund.query.filter_by(payment_id=payment.id).with_for_update().all()
    reserved = sum(
        (Decimal(str(item.amount)) for item in refunds if item.status.upper() in ACTIVE_REFUND),
        Decimal("0.00"),
    )
    if reserved + amount > Decimal(str(payment.amount)):
        raise ValueError("refund_total_exceeds_payment")

    secret = current_app.config.get("FLW_SECRET_KEY")
    if not secret:
        raise RuntimeError("Flutterwave secret key is not configured")

    row = PaymentRefund(
        payment_id=payment.id,
        amount=amount,
        currency=currency,
        status="REQUESTED",
    )
    db.session.add(row)
    db.session.commit()

    try:
        response = requests.post(
            f"https://api.flutterwave.com/v3/transactions/{payment.provider_id}/refund",
            headers={
                "Authorization": f"Bearer {secret}",
                "Content-Type": "application/json",
            },
            json={"amount": str(amount), "comments": str(comments)[:200]},
            timeout=25,
        )
        response.raise_for_status()
        body = response.json()
        if not isinstance(body, dict) or body.get("status") != "success":
            raise RuntimeError("Flutterwave refund response was not successful")
        data = body.get("data")
        if not isinstance(data, dict):
            raise RuntimeError("Flutterwave refund response data was invalid")

        provider_refund_id = str(data.get("id") or data.get("flw_ref") or "").strip()
        if not provider_refund_id:
            raise RuntimeError("Flutterwave refund reference was missing")

        row.provider_refund_id = provider_refund_id
        status = str(data.get("status", "processing")).lower()
        completed_statuses = {
            "completed-bank-transfer", "completed-momo", "completed-mpgs",
            "completed-offline", "completed-preauth", "succeeded",
            "success", "successful", "refunded",
        }
        row.status = (
            "COMPLETED" if status in completed_statuses
            else "FAILED" if status in {"failed", "error", "cancelled"}
            else "PROCESSING"
        )
        db.session.commit()

    except requests.HTTPError as exc:
        # A definite 4xx rejection releases the reservation. A timeout/5xx
        # can mean the provider accepted the refund but the response was lost.
        db.session.rollback()
        row = db.session.get(PaymentRefund, row.id)
        status_code = getattr(getattr(exc, "response", None), "status_code", 0) or 0
        row.status = "FAILED" if 400 <= status_code < 500 else "PENDING_REVIEW"
        db.session.commit()
        raise
    except requests.RequestException:
        db.session.rollback()
        row = db.session.get(PaymentRefund, row.id)
        row.status = "PENDING_REVIEW"
        db.session.commit()
        raise
    except Exception:
        db.session.rollback()
        row = db.session.get(PaymentRefund, row.id)
        row.status = "PENDING_REVIEW"
        db.session.commit()
        raise

    # Provider confirmation is authoritative. Failures in our follow-up
    # ledger/policy/email work must not rewrite a confirmed refund as pending.
    if row.status == "COMPLETED":
        try:
            from .wallet_service import post_completed_refund
            post_completed_refund(row)
            fully_refunded = apply_completed_refund_policy(payment)
            from .payment_notifications import notify_payment
            notify_payment(
                payment.user_id,
                "REFUNDED" if fully_refunded else "REFUND_COMPLETED",
                payment.tx_ref,
                payment.plan_code,
            )
        except Exception:
            current_app.logger.exception(
                "Provider confirmed refund but follow-up processing failed; "
                "refund_id=%s payment_id=%s",
                row.id,
                payment.id,
            )
            db.session.rollback()

    return row


def apply_completed_refund_policy(payment):
    """Revoke paid access only after a cumulative full refund, once."""
    from ..models import PaymentRefund, Subscription, Entitlement, TradingAccount
    from ..extensions import db
    from ..licences.service import lock_user_entitlements, can_start_new_entries, _utc
    from ..security.audit_service import record_audit

    lock_user_entitlements(payment.user_id)
    total = (
        PaymentRefund.query
        .filter_by(payment_id=payment.id, status="COMPLETED")
        .with_entities(db.func.sum(PaymentRefund.amount))
        .scalar()
        or Decimal("0.00")
    )
    if Decimal(str(total)) < Decimal(str(payment.amount)):
        db.session.commit()
        return False

    subscription = (
        Subscription.query
        .filter_by(payment_id=payment.id)
        .with_for_update()
        .first()
    )
    if subscription is None:
        db.session.commit()
        return False
    if subscription.status == "REFUNDED":
        db.session.commit()
        return False

    subscription.status = "REFUNDED"
    now = datetime.now(timezone.utc)
    others = (
        Subscription.query
        .filter(
            Subscription.user_id == payment.user_id,
            Subscription.payment_id != payment.id,
            Subscription.status == "ACTIVE",
        )
        .with_for_update()
        .all()
    )
    valid_other_expiries = [
        expiry for expiry in (_utc(row.expires_at) for row in others)
        if expiry is not None and expiry > now
    ]

    paid_rows = (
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
        latest = max(valid_other_expiries)
        for entitlement in paid_rows:
            entitlement.expires_at = latest
    else:
        for entitlement in paid_rows:
            entitlement.status = "REVOKED"

    if not can_start_new_entries(payment.user_id, now):
        for account in TradingAccount.query.filter_by(owner_id=payment.user_id).all():
            account.desired_state = "STOPPED"

    record_audit(
        "payment.refund.completed",
        None,
        "payment",
        payment.id,
        {"refunded_total": str(total)},
        None,
    )
    db.session.commit()
    return True
