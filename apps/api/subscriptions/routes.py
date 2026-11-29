"""Public subscription plans and authenticated subscription status."""

import json
import math
from pathlib import Path
from datetime import datetime, timezone

from flask import Blueprint, jsonify, current_app
from flask_jwt_extended import jwt_required

from ..security import current_user
from ..models import Subscription


bp = Blueprint("subscriptions", __name__, url_prefix="/api")

PLANS_FILE = (
    Path(__file__).resolve().parents[3]
    / "config"
    / "subscription_plans.json"
)


def _utc(value):
    if value is None:
        return None

    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)

    return value.astimezone(timezone.utc)


def load_plans():
    """Load and validate subscription plans."""

    with PLANS_FILE.open("r", encoding="utf-8") as file:
        configured = json.load(file)

    if not isinstance(configured, dict):
        raise ValueError("Invalid subscription plan configuration")

    plans = []

    for code, plan in configured.items():
        if not isinstance(code, str) or not code.strip():
            raise ValueError("Invalid subscription plan code")

        if not isinstance(plan, dict):
            raise ValueError(f"Invalid subscription plan: {code}")

        amount = float(plan["amount"])
        currency = str(plan["currency"]).strip().upper()
        duration_days = int(plan["duration_days"])

        if not math.isfinite(amount) or amount <= 0:
            raise ValueError(f"Invalid subscription amount: {code}")

        if not currency or len(currency) != 3:
            raise ValueError(f"Invalid subscription currency: {code}")

        if duration_days <= 0:
            raise ValueError(f"Invalid subscription duration: {code}")

        plans.append({
            "code": code,
            "amount": amount,
            "currency": currency,
            "duration_days": duration_days,
        })

    return plans


@bp.get("/plans")
def plans():
    try:
        return jsonify(plans=load_plans()), 200

    except Exception:
        current_app.logger.exception(
            "Could not load subscription plans"
        )
        return jsonify(error="plans_unavailable"), 500


@bp.get("/subscriptions/status")
@jwt_required()
def subscription_status():
    user = current_user()

    if user is None:
        return jsonify(error="user_not_found"), 401

    now = datetime.now(timezone.utc)

    rows = (
        Subscription.query
        .filter_by(
            user_id=user.id,
            status="ACTIVE",
        )
        .all()
    )

    active = []

    for row in rows:
        expiry = _utc(row.expires_at)

        if expiry is None or expiry <= now:
            continue

        active.append((row, expiry))

    if not active:
        return jsonify(
            active=False,
            subscription=None,
        ), 200

    row, expiry = max(
        active,
        key=lambda item: item[1],
    )

    starts_at = _utc(row.starts_at)

    return jsonify(
        active=True,
        subscription={
            "plan_code": row.plan_code,
            "status": row.status,
            "starts_at": (
                starts_at.isoformat()
                if starts_at else None
            ),
            "expires_at": expiry.isoformat(),
            "days_remaining": max(
                0,
                (expiry - now).days,
            ),
        },
    ), 200
