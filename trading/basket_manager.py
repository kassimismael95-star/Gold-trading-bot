
"""
Gold Scalper AI
File: trading/basket_manager.py

Informational basket tracking and profit aggregation.

IMPORTANT:
- Does not open positions.
- Does not change original entry rules.
- Does not control lot sizing.
- Does not automatically close baskets.
- Does not automatically close individual positions.
- Does not introduce basket loss shutdowns.
- Broker-confirmed position state remains authoritative.

Basket targets are informational only.
Individual positions remain under the position-management system.
"""

import math
import threading

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Dict, Optional


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def _required_text(value, name):
    if value is None:
        raise ValueError(f"{name} is required")

    result = str(value).strip()

    if not result:
        raise ValueError(f"{name} is required")

    return result


def _finite_number(value, name):
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{name} must be numeric")

    if not math.isfinite(result):
        raise ValueError(f"{name} must be finite")

    return result


@dataclass
class TradingBasket:
    basket_id: str
    account_id: str
    symbol: str

    profit_target: float

    position_ids: list = field(default_factory=list)

    floating_profit: float = 0.0
    realised_profit: float = 0.0

    status: str = "ACTIVE"

    created_at: str = field(default_factory=utc_now)
    updated_at: str = field(default_factory=utc_now)

    # Retained for compatibility.
    # This manager never automatically requests basket closure.
    close_requested: bool = False
    close_reason: Optional[str] = None

    # Latest known floating P/L by broker position ID.
    _position_profits: dict = field(
        default_factory=dict,
        repr=False,
    )


class BasketManager:
    """
    Tracks baskets independently from individual positions.

    Position identity is account-scoped:
        (account_id, position_id)

    This prevents identical MT5 tickets from different accounts
    from colliding.
    """

    def __init__(self):
        self.baskets: Dict[str, TradingBasket] = {}

        # (account_id, position_id) -> basket_id
        self.position_to_basket: Dict[tuple, str] = {}

        self.lock = threading.RLock()

    # ========================================================
    # CREATE BASKET
    # ========================================================

    def create_basket(
        self,
        basket_id,
        account_id,
        symbol,
        profit_target,
    ):
        basket_id = _required_text(basket_id, "basket_id")
        account_id = _required_text(account_id, "account_id")
        symbol = _required_text(symbol, "symbol")

        profit_target = _finite_number(
            profit_target,
            "profit_target",
        )

        if profit_target < 0:
            raise ValueError(
                "Basket target cannot be negative"
            )

        with self.lock:

            if basket_id in self.baskets:
                raise ValueError(
                    "Basket already exists"
                )

            basket = TradingBasket(
                basket_id=basket_id,
                account_id=account_id,
                symbol=symbol,
                profit_target=profit_target,
            )

            self.baskets[basket_id] = basket

            return basket

    # ========================================================
    # ADD POSITION
    # ========================================================

    def add_position(
        self,
        basket_id,
        position_id,
    ):
        basket_id = _required_text(basket_id, "basket_id")
        position_id = _required_text(position_id, "position_id")

        with self.lock:

            basket = self._get_basket(basket_id)

            if basket.status != "ACTIVE":
                raise ValueError(
                    "Cannot add positions to an inactive basket"
                )

            position_key = (
                basket.account_id,
                position_id,
            )

            existing_basket = self.position_to_basket.get(
                position_key
            )

            if existing_basket is not None:

                if existing_basket == basket_id:
                    return basket

                raise ValueError(
                    "Position already belongs to another basket"
                )

            basket.position_ids.append(position_id)

            self.position_to_basket[position_key] = basket_id

            basket.updated_at = utc_now()

            return basket

    # ========================================================
    # REMOVE POSITION
    # ========================================================

    def remove_position(
        self,
        basket_id,
        position_id,
    ):
        basket_id = _required_text(basket_id, "basket_id")
        position_id = _required_text(position_id, "position_id")

        with self.lock:

            basket = self._get_basket(basket_id)

            if position_id in basket.position_ids:

                basket.position_ids.remove(position_id)

                previous_profit = basket._position_profits.pop(
                    position_id,
                    0.0,
                )

                basket.floating_profit -= previous_profit

            position_key = (
                basket.account_id,
                position_id,
            )

            if self.position_to_basket.get(position_key) == basket_id:
                del self.position_to_basket[position_key]

            basket.updated_at = utc_now()

            return basket

    # ========================================================
    # UPDATE FLOATING PROFIT
    # ========================================================

    def update_position_profit(
        self,
        position_id,
        floating_profit,
        account_id=None,
    ):
        position_id = _required_text(position_id, "position_id")

        floating_profit = _finite_number(
            floating_profit,
            "floating_profit",
        )

        with self.lock:

            basket = self._find_position_basket(
                position_id,
                account_id,
            )

            if basket is None:
                raise KeyError(
                    "Position is not assigned to a basket"
                )

            basket._position_profits[position_id] = floating_profit

            basket.floating_profit = sum(
                basket._position_profits.values()
            )

            if not math.isfinite(basket.floating_profit):
                raise ValueError(
                    "Basket floating profit exceeds numeric limits"
                )

            basket.updated_at = utc_now()

            return basket

    # ========================================================
    # ADD REALISED PROFIT
    # ========================================================

    def add_realised_profit(
        self,
        position_id,
        realised_profit,
        account_id=None,
    ):
        position_id = _required_text(position_id, "position_id")

        realised_profit = _finite_number(
            realised_profit,
            "realised_profit",
        )

        with self.lock:

            basket = self._find_position_basket(
                position_id,
                account_id,
            )

            if basket is None:
                raise KeyError(
                    "Position is not assigned to a basket"
                )

            new_total = basket.realised_profit + realised_profit

            if not math.isfinite(new_total):
                raise ValueError(
                    "Basket realised profit exceeds numeric limits"
                )

            basket.realised_profit = new_total
            basket.updated_at = utc_now()

            return basket

    # ========================================================
    # EVALUATE BASKET
    # ========================================================

    def evaluate_basket(self, basket_id):
        """
        Report basket profit progress.

        IMPORTANT:
        Reaching the basket target does not close positions
        and does not request a basket-wide close.

        Individual position management remains responsible
        for all position exit decisions.
        """
        with self.lock:

            basket = self._get_basket(basket_id)

            if basket.status != "ACTIVE":
                return {
                    "basket_id": basket.basket_id,
                    "account_id": basket.account_id,
                    "action": "none",
                    "reason": "basket_not_active",
                    "informational_only": True,
                }

            target_reached = (
                basket.floating_profit >= basket.profit_target
            )

            remaining = max(
                0.0,
                basket.profit_target - basket.floating_profit,
            )

            if target_reached:
                reason = "basket_target_reached_informational"
            else:
                reason = "basket_target_not_reached"

            # Never create an automatic close request.
            basket.close_requested = False
            basket.close_reason = None
            basket.updated_at = utc_now()

            return {
                "basket_id": basket.basket_id,
                "account_id": basket.account_id,
                "action": "continue",
                "reason": reason,
                "position_ids": list(basket.position_ids),
                "floating_profit": basket.floating_profit,
                "realised_profit": basket.realised_profit,
                "profit_target": basket.profit_target,
                "target_reached": target_reached,
                "remaining_to_target": remaining,
                "close_requested": False,
                "informational_only": True,
            }

    # ========================================================
    # BROKER-CONFIRMED CLOSURE
    # ========================================================

    def confirm_basket_closed(
        self,
        basket_id,
        broker_open_position_ids,
    ):
        """
        Record closure only after the caller supplies a broker
        snapshot confirming none of this basket's positions
        remain open.

        This method does not execute broker orders.
        """
        with self.lock:

            basket = self._get_basket(basket_id)

            if broker_open_position_ids is None:
                raise ValueError(
                    "Broker open-position snapshot is required"
                )

            broker_open_ids = {
                _required_text(position_id, "broker_position_id")
                for position_id in broker_open_position_ids
            }

            remaining = [
                position_id
                for position_id in basket.position_ids
                if position_id in broker_open_ids
            ]

            if remaining:
                raise RuntimeError(
                    "Basket still has broker-confirmed open positions"
                )

            basket.status = "CLOSED"
            basket.floating_profit = 0.0
            basket.close_requested = False
            basket.close_reason = None
            basket.updated_at = utc_now()

            for position_id in list(basket.position_ids):

                position_key = (
                    basket.account_id,
                    position_id,
                )

                if self.position_to_basket.get(position_key) == basket.basket_id:
                    del self.position_to_basket[position_key]

            basket.position_ids.clear()
            basket._position_profits.clear()

            return {
                "basket_id": basket.basket_id,
                "account_id": basket.account_id,
                "status": basket.status,
                "realised_profit": basket.realised_profit,
                "verified": True,
            }

    # ========================================================
    # RETRIEVAL
    # ========================================================

    def get_basket(self, basket_id):
        with self.lock:
            return self._get_basket(basket_id)

    def get_account_baskets(self, account_id):
        account_id = _required_text(account_id, "account_id")

        with self.lock:
            return {
                basket_id: basket
                for basket_id, basket in self.baskets.items()
                if basket.account_id == account_id
            }

    def get_active_baskets(self, account_id=None):

        if account_id is not None:
            account_id = _required_text(
                account_id,
                "account_id",
            )

        with self.lock:
            return {
                basket_id: basket
                for basket_id, basket in self.baskets.items()
                if basket.status == "ACTIVE"
                and (
                    account_id is None
                    or basket.account_id == account_id
                )
            }

    def get_position_basket(
        self,
        position_id,
        account_id=None,
    ):
        position_id = _required_text(
            position_id,
            "position_id",
        )

        with self.lock:

            basket = self._find_position_basket(
                position_id,
                account_id,
            )

            return basket

    # ========================================================
    # INTERNAL LOOKUPS
    # ========================================================

    def _find_position_basket(
        self,
        position_id,
        account_id=None,
    ):
        """
        Resolve position ownership.

        Without account_id, a position ticket must be unique
        across all registered accounts.
        """
        position_id = str(position_id)

        if account_id is not None:

            account_id = str(account_id)

            basket_id = self.position_to_basket.get(
                (account_id, position_id)
            )

            if basket_id is None:
                return None

            return self.baskets.get(basket_id)

        matches = [
            basket_id
            for (registered_account, registered_position), basket_id
            in self.position_to_basket.items()
            if registered_position == position_id
        ]

        if not matches:
            return None

        if len(matches) > 1:
            raise ValueError(
                "Position ID is ambiguous across accounts; "
                "provide account_id"
            )

        return self.baskets.get(matches[0])

    def _get_basket(self, basket_id):
        basket_id = str(basket_id)

        basket = self.baskets.get(basket_id)

        if basket is None:
            raise KeyError(
                f"Basket {basket_id} is not registered"
            )

        return basket
