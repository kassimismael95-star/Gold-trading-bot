
"""Fetch and record Flutterwave merchant balance observations.

Provider balances are observations only. They never overwrite the
internal wallet ledger or independently authorize payments.
"""

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

import requests
from flask import current_app

from ..extensions import db
from ..models import WalletBalanceSnapshot, WalletReconciliation


FLUTTERWAVE_BALANCE_URL = (
    "https://api.flutterwave.com/v3/balances"
)

MAX_BALANCE = Decimal("999999999999.99")


def _money(value, error_code):
    """Parse a safe amount compatible with Numeric(14, 2)."""
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError(error_code)

    if (
        not amount.is_finite()
        or amount < 0
        or amount > MAX_BALANCE
        or amount.as_tuple().exponent < -2
    ):
        raise ValueError(error_code)

    return amount


def _currency(value):
    currency = str(value or "").strip().upper()

    if (
        len(currency) != 3
        or not currency.isascii()
        or not currency.isalpha()
    ):
        raise ValueError("invalid_provider_currency")

    return currency


def read_flutterwave_balances():
    """Fetch merchant balances directly from Flutterwave."""

    secret = str(
        current_app.config.get("FLW_SECRET_KEY") or ""
    ).strip()

    if not secret:
        raise RuntimeError(
            "FLW_SECRET_KEY_not_configured"
        )

    response = requests.get(
        FLUTTERWAVE_BALANCE_URL,
        headers={
            "Authorization": f"Bearer {secret}",
            "Accept": "application/json",
        },
        timeout=(5, 20),
    )

    response.raise_for_status()

    try:
        body = response.json()
    except ValueError as exc:
        raise RuntimeError(
            "flutterwave_balance_response_invalid"
        ) from exc

    if (
        not isinstance(body, dict)
        or body.get("status") != "success"
        or not isinstance(body.get("data"), list)
    ):
        raise RuntimeError(
            "flutterwave_balance_response_invalid"
        )

    result = {}

    for item in body["data"]:
        if not isinstance(item, dict):
            raise RuntimeError(
                "flutterwave_balance_response_invalid"
            )

        try:
            currency = _currency(item.get("currency"))

            available = _money(
                item.get("available_balance", 0),
                "flutterwave_balance_amount_invalid",
            )

            ledger = _money(
                item.get("ledger_balance", available),
                "flutterwave_balance_amount_invalid",
            )

        except ValueError as exc:
            raise RuntimeError(str(exc)) from exc

        if currency in result:
            raise RuntimeError(
                "flutterwave_duplicate_balance_currency"
            )

        result[currency] = {
            "available_balance": available,
            "ledger_balance": ledger,
        }

    if not result:
        raise RuntimeError(
            "flutterwave_balance_currency_list_empty"
        )

    return result


def _record_provider_balance(
    currency,
    amount,
    available_balance=None,
    provider="flutterwave",
):
    """Create snapshot and reconciliation without committing."""

    currency = _currency(currency)

    amount = _money(
        amount,
        "invalid_provider_balance",
    )

    available = (
        amount
        if available_balance is None
        else _money(
            available_balance,
            "invalid_provider_balance",
        )
    )

    provider = str(provider or "").strip().lower()

    if not provider or len(provider) > 40:
        raise ValueError("invalid_balance_provider")

    from .wallet_service import merchant_wallet

    wallet = merchant_wallet(currency)

    ledger = _money(
        wallet.ledger_balance or 0,
        "invalid_internal_ledger_balance",
    )

    snapshot = WalletBalanceSnapshot(
        wallet_id=wallet.id,
        currency=currency,
        provider_balance=amount,
        available_balance=available,
        ledger_balance=ledger,
        provider=provider,
        checked_at=datetime.now(timezone.utc),
    )

    db.session.add(snapshot)
    db.session.flush()

    reconciliation = WalletReconciliation(
        snapshot_id=snapshot.id,
        currency=currency,
        provider_balance=amount,
        ledger_balance=ledger,
        difference=amount - ledger,
        status=(
            "MATCHED"
            if amount == ledger
            else "UNMATCHED"
        ),
        note=(
            "Provider balance observed. Differences may result "
            "from settlement timing, fees, refunds or transfers. "
            "No internal ledger adjustment was made."
        ),
    )

    db.session.add(reconciliation)

    return snapshot, reconciliation


def record_provider_balance(
    currency,
    amount,
    available_balance=None,
    provider="flutterwave",
):
    """Record one provider balance observation."""

    try:
        result = _record_provider_balance(
            currency,
            amount,
            available_balance,
            provider,
        )

        db.session.commit()
        return result

    except Exception:
        db.session.rollback()
        raise


def configured_balance_reader():
    """Return an injected reader or the real Flutterwave reader."""

    reader = current_app.extensions.get(
        "merchant_balance_reader"
    )

    if callable(reader):
        return reader

    return read_flutterwave_balances


def sync_all_provider_balances():
    """Record all returned currency observations atomically."""

    reader = configured_balance_reader()
    balances = reader()

    if not isinstance(balances, dict) or not balances:
        raise RuntimeError(
            "flutterwave_balance_currency_list_empty"
        )

    snapshots = []

    try:
        for currency, values in balances.items():
            if not isinstance(values, dict):
                raise RuntimeError(
                    "flutterwave_balance_response_invalid"
                )

            if "ledger_balance" not in values:
                raise RuntimeError(
                    "flutterwave_balance_response_invalid"
                )

            snapshot, _ = _record_provider_balance(
                currency,
                values["ledger_balance"],
                values.get("available_balance"),
                provider="flutterwave",
            )

            snapshots.append(snapshot)

        # One commit for every currency in this sync.
        db.session.commit()

        return snapshots

    except Exception:
        db.session.rollback()
        raise
