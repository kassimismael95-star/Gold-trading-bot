
import json
import uuid
from decimal import Decimal, InvalidOperation
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
from flask import current_app

from ..models import Payment
from ..extensions import db


FLUTTERWAVE_API = "https://api.flutterwave.com/v3"


def load_plans():
    """Load and validate subscription plans from the repository config."""

    # flutterwave.py is inside apps/api/payments/; parents[3] is the
    # repository root containing config/subscription_plans.json.
    project_root = Path(__file__).resolve().parents[3]
    config_path = project_root / "config" / "subscription_plans.json"

    if not config_path.is_file():
        raise RuntimeError("subscription_plan_configuration_not_found")

    try:
        with config_path.open("r", encoding="utf-8") as file:
            configured = json.load(file)
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(
            "subscription_plan_configuration_invalid"
        ) from exc

    if not isinstance(configured, dict):
        raise RuntimeError("subscription_plan_configuration_invalid")

    plans = {}

    for code, details in configured.items():
        try:
            amount = Decimal(str(details["amount"]))
            currency = str(details["currency"]).upper().strip()
            duration_days = int(details["duration_days"])
        except (KeyError, TypeError, ValueError, InvalidOperation):
            raise RuntimeError(
                f"invalid_subscription_plan:{code}"
            )

        if (
            not amount.is_finite()
            or amount <= 0
            or duration_days <= 0
            or len(currency) != 3
        ):
            raise RuntimeError(
                f"invalid_subscription_plan:{code}"
            )

        plans[str(code)] = {
            "amount": amount,
            "currency": currency,
            "duration_days": duration_days,
        }

    if not plans:
        raise RuntimeError("no_subscription_plans_configured")

    return plans


def get_plan(plan_code):
    """Return a configured subscription plan."""

    plan_code = str(plan_code or "").strip()
    plans = load_plans()

    if plan_code not in plans:
        raise ValueError("invalid_plan")

    return plans[plan_code]


def _get_secret_key():
    """Read the Flutterwave secret key from Flask configuration."""

    secret = str(
        current_app.config.get("FLW_SECRET_KEY") or ""
    ).strip()

    if not secret:
        raise RuntimeError(
            "Flutterwave secret key is not configured"
        )

    return secret


def _get_redirect_url():
    """Require a valid HTTPS checkout return URL."""

    redirect_url = str(
        current_app.config.get("FLW_REDIRECT_URL") or ""
    ).strip()

    if not redirect_url.startswith("https://"):
        raise RuntimeError(
            "Flutterwave HTTPS redirect URL is not configured"
        )

    return redirect_url


def _get_payment_options():
    """Return optional Flutterwave checkout methods configured by the merchant.

    Leave FLW_PAYMENT_OPTIONS unset to let Flutterwave show the payment
    methods enabled for the merchant account and transaction country/currency.
    This application must not advertise or force methods the merchant cannot
    actually accept.
    """

    raw = str(
        current_app.config.get("FLW_PAYMENT_OPTIONS") or ""
    ).strip()

    if not raw:
        return None

    # Flutterwave expects a comma-separated list. Reject malformed values
    # instead of forwarding arbitrary configuration to the provider.
    options = [item.strip().lower() for item in raw.split(",") if item.strip()]
    if not options or any(
        not item.replace("_", "").replace("-", "").isalnum()
        for item in options
    ):
        raise RuntimeError("invalid_flutterwave_payment_options")

    # Preserve order while removing duplicates.
    return ",".join(dict.fromkeys(options))


def initialize_payment(user, plan_code, currency="USD"):
    """
    Create a pending payment and request a Flutterwave checkout link.

    A payment is not considered successful here.
    Successful payment activation happens only after server verification.
    """

    plan_code = str(plan_code or "").strip()
    plan = get_plan(plan_code)

    amount = plan["amount"]
    configured_currency = plan["currency"]
    currency = str(currency or "").upper().strip()

    if currency != configured_currency:
        raise ValueError(
            "currency_does_not_match_configured_plan"
        )

    secret = _get_secret_key()
    redirect_url = _get_redirect_url()

    tx_ref = "gold-" + uuid.uuid4().hex

    row = Payment(
        user_id=user.id,
        tx_ref=tx_ref,
        plan_code=plan_code,
        amount=amount,
        currency=currency,
        status="PENDING",
    )

    db.session.add(row)
    db.session.commit()

    payload = {
        "tx_ref": tx_ref,
        "amount": str(amount),
        "currency": currency,
        "redirect_url": redirect_url,
        "customer": {
            "email": user.email,
        },
        "customizations": {
            "title": "Gold Mobile EA subscription",
            "description": f"{plan_code} subscription",
        },
    }

    payment_options = _get_payment_options()
    if payment_options:
        payload["payment_options"] = payment_options

    try:
        response = requests.post(
            f"{FLUTTERWAVE_API}/payments",
            headers={
                "Authorization": f"Bearer {secret}",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=(5, 20),
        )

        response.raise_for_status()

        body = response.json()

        if not isinstance(body, dict):
            raise RuntimeError(
                "invalid_flutterwave_initialization_response"
            )

        data = body.get("data") or {}
        checkout_url = data.get("link")

        if (
            body.get("status") != "success"
            or not isinstance(checkout_url, str)
            or not checkout_url.startswith("https://")
        ):
            raise RuntimeError(
                "flutterwave_initialization_failed"
            )

        return row, checkout_url

    except Exception:
        current_app.logger.exception(
            "Flutterwave payment initialization failed. "
            "Reference: %s",
            tx_ref,
        )

        try:
            row.status = "INIT_FAILED"
            db.session.commit()
        except Exception:
            db.session.rollback()

        raise


def verify_and_activate(tx_ref, transaction_id):
    """
    Verify a Flutterwave transaction and activate its subscription.

    Never trusts browser redirect parameters as proof of payment.
    """

    tx_ref = str(tx_ref or "").strip()
    transaction_id = str(transaction_id or "").strip()

    if not tx_ref or not transaction_id:
        raise ValueError(
            "transaction_reference_and_id_required"
        )

    if not transaction_id.isdigit():
        raise ValueError("invalid_provider_transaction_id")

    try:
        row = (
            Payment.query
            .filter_by(tx_ref=tx_ref)
            .with_for_update()
            .first()
        )

        if row is None:
            raise ValueError("unknown_transaction")

        # Idempotency: a previously verified transaction must match.
        if row.status == "SUCCESS":
            if str(row.provider_id or "") != transaction_id:
                raise ValueError(
                    "payment_already_verified_with_different_transaction"
                )

            db.session.commit()

            # This service must itself prevent duplicate wallet credits.
            from .wallet_service import post_verified_payment

            post_verified_payment(row, transaction_id)

            return row

        if row.status != "PENDING":
            raise ValueError("payment_not_pending")

        # Serialize all entitlement renewals for this customer. This prevents
        # two different successful payments from calculating the same renewal
        # start and overwriting one another's paid time.
        from ..licences.service import lock_user_entitlements
        lock_user_entitlements(row.user_id)

        plan = get_plan(row.plan_code)

        if row.currency != plan["currency"]:
            raise ValueError(
                "payment_currency_does_not_match_plan"
            )

        if Decimal(str(row.amount)) != plan["amount"]:
            raise ValueError(
                "payment_amount_does_not_match_plan"
            )

        # Ask Flutterwave directly to verify the transaction.
        from .transaction_verifier import verify_transaction

        verify_transaction(transaction_id, row)

        # Calculate the renewal start without removing remaining paid time.
        now = datetime.now(timezone.utc)

        from ..subscriptions.renewal_service import renewal_start
        from ..subscriptions.subscription_service import create_for_payment
        from ..licences.subscription_sync import sync_paid_entitlement

        start = renewal_start(row.user_id, now)

        subscription_expiry = start + timedelta(
            days=plan["duration_days"]
        )

        # Record the verified provider transaction.
        row.status = "SUCCESS"
        row.provider_id = transaction_id

        # Synchronize the paid licence and subscription history.
        sync_paid_entitlement(
            row.user_id,
            subscription_expiry,
        )

        create_for_payment(
            row,
            start,
            subscription_expiry,
        )

        # Save payment and subscription changes together.
        db.session.commit()

    except Exception:
        db.session.rollback()
        raise

    # Wallet crediting occurs after the payment transaction is committed.
    # The wallet service must enforce idempotency using the provider ID.
    from .wallet_service import post_verified_payment

    post_verified_payment(
        row,
        transaction_id,
    )

    # Notify the customer after successful activation.
    from .payment_notifications import notify_payment

    try:
        notify_payment(
            row.user_id,
            "SUCCESS",
            row.tx_ref,
            row.plan_code,
            subscription_expiry,
        )
    except Exception:
        current_app.logger.exception(
            "Payment succeeded but notification failed. "
            "Reference: %s",
            row.tx_ref,
        )

    return row
