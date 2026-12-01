
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
import inspect
import math
from typing import Optional


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def _finite_positive(value, name):
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{name} must be a valid number")

    if not math.isfinite(number) or number <= 0:
        raise ValueError(f"{name} must be finite and positive")

    return number


@dataclass
class MarketObservation:
    timestamp: str
    bid: float
    ask: float
    mid: float
    spread: float


class MarketIntelligence:
    """
    Live market observation and existing-position assessment layer.

    Responsibilities:
    - Record broker market observations.
    - Maintain isolated history by account and symbol.
    - Calculate individual position metrics.
    - Request independent position-management assessments.
    - Record observational account assessments.

    This class NEVER:
    - Opens a position.
    - Changes the original entry strategy.
    - Blocks or delays an entry.
    - Approves or rejects an entry.
    - Closes an account basket.
    - Reduces account exposure automatically.
    - Introduces arbitrary spread or drawdown thresholds.

    Actual broker actions belong to the separate position-management
    controller and must be verified against broker state.
    """

    def __init__(
        self,
        position_policy=None,
        account_policy=None,
        history_size=500
    ):
        if isinstance(history_size, bool):
            raise ValueError("history_size must be an integer")

        try:
            history_size = int(history_size)
        except (TypeError, ValueError, OverflowError):
            raise ValueError("history_size must be an integer")

        if history_size < 3:
            raise ValueError(
                "Market history must hold at least 3 observations"
            )

        self.position_policy = position_policy
        self.account_policy = account_policy
        self.history_size = history_size

        self.market_history = {}
        self.last_position_decisions = {}
        self.last_account_decisions = {}

    @staticmethod
    def _identity(value, name):
        if value is None:
            raise ValueError(f"{name} is required")

        result = str(value).strip()

        if not result:
            raise ValueError(f"{name} is required")

        return result

    def _history(self, account_id, symbol):
        account_id = self._identity(account_id, "account_id")
        symbol = self._identity(symbol, "symbol")

        key = (account_id, symbol)

        if key not in self.market_history:
            self.market_history[key] = deque(
                maxlen=self.history_size
            )

        return self.market_history[key]

    def record_tick(self, account_id, symbol, bid, ask):
        """
        Record a valid broker tick.

        Bid and ask are retained separately so position management
        can use the correct executable side of the market.
        """
        account_id = self._identity(account_id, "account_id")
        symbol = self._identity(symbol, "symbol")

        bid = _finite_positive(bid, "bid")
        ask = _finite_positive(ask, "ask")

        if ask < bid:
            raise ValueError("Ask cannot be lower than bid")

        observation = MarketObservation(
            timestamp=utc_now(),
            bid=bid,
            ask=ask,
            mid=(bid + ask) / 2.0,
            spread=ask - bid
        )

        self._history(account_id, symbol).append(observation)

        return observation

    def get_market_snapshot(self, account_id, symbol):
        """
        Return the latest market observation and available history.
        """
        account_id = self._identity(account_id, "account_id")
        symbol = self._identity(symbol, "symbol")

        history = self._history(account_id, symbol)

        if not history:
            return None

        observations = list(history)
        latest = observations[-1]

        prices = [item.mid for item in observations]

        return {
            "account_id": account_id,
            "symbol": symbol,
            "timestamp": latest.timestamp,
            "bid": latest.bid,
            "ask": latest.ask,
            "mid": latest.mid,
            "spread": latest.spread,
            "history_count": len(observations),
            "prices": prices,
            "observations": [
                {
                    "timestamp": item.timestamp,
                    "bid": item.bid,
                    "ask": item.ask,
                    "mid": item.mid,
                    "spread": item.spread
                }
                for item in observations
            ]
        }

    @staticmethod
    def calculate_price_changes(snapshot):
        """
        Calculate observed price changes without imposing
        a directional trading threshold.
        """
        if not isinstance(snapshot, dict):
            raise TypeError("snapshot must be a dictionary")

        prices = snapshot.get("prices", [])

        if not isinstance(prices, (list, tuple)):
            raise TypeError("snapshot prices must be a sequence")

        prices = [
            _finite_positive(price, "market price")
            for price in prices
        ]

        if len(prices) < 2:
            return {
                "latest_change": None,
                "total_change": None,
                "highest_price": None,
                "lowest_price": None
            }

        return {
            "latest_change": prices[-1] - prices[-2],
            "total_change": prices[-1] - prices[0],
            "highest_price": max(prices),
            "lowest_price": min(prices)
        }

    @staticmethod
    def calculate_position_metrics(position, snapshot):
        """
        Calculate the live price relationship for one position.

        BUY positions are assessed against bid.
        SELL positions are assessed against ask.

        Midpoint remains available for general market analysis.
        """
        if not isinstance(snapshot, dict):
            raise TypeError("snapshot must be a dictionary")

        bid = _finite_positive(snapshot.get("bid"), "snapshot bid")
        ask = _finite_positive(snapshot.get("ask"), "snapshot ask")

        if ask < bid:
            raise ValueError("Snapshot ask cannot be lower than bid")

        entry_price = _finite_positive(
            position.entry_price,
            "position entry_price"
        )

        direction = str(position.direction).upper()

        if direction == "BUY":
            current_price = bid
            favourable_move = current_price - entry_price
            adverse_move = entry_price - current_price
            favourable_extreme = position.highest_favourable_price

        elif direction == "SELL":
            current_price = ask
            favourable_move = entry_price - current_price
            adverse_move = current_price - entry_price
            favourable_extreme = position.lowest_favourable_price

        else:
            raise ValueError("Unknown position direction")

        return {
            "position_id": str(position.position_id),
            "account_id": str(position.account_id),
            "symbol": str(position.symbol),
            "direction": direction,
            "entry_price": entry_price,
            "current_price": current_price,
            "bid": bid,
            "ask": ask,
            "mid": (bid + ask) / 2.0,
            "volume": position.volume,
            "favourable_price_movement": favourable_move,
            "adverse_price_movement": adverse_move,
            "favourable_extreme": favourable_extreme,
            "current_unrealised_profit": (
                position.current_unrealised_profit
            ),
            "maximum_unrealised_profit": (
                position.maximum_unrealised_profit
            ),
            "current_stop_loss": position.current_stop_loss,
            "current_take_profit": position.current_take_profit,
            "market": snapshot
        }

    async def evaluate_position(self, position, snapshot):
        """
        Ask the configured position policy to assess one existing
        position.

        This method does not execute broker actions or modify entries.
        """
        if self.position_policy is None:
            raise RuntimeError(
                "Position intelligence policy is not configured"
            )

        metrics = self.calculate_position_metrics(
            position,
            snapshot
        )

        decision = self.position_policy(metrics)

        if inspect.isawaitable(decision):
            decision = await decision

        if not isinstance(decision, dict):
            raise TypeError(
                "Position policy must return a dictionary"
            )

        allowed_fields = {
            "momentum_state",
            "reversal_state",
            "stop_loss",
            "take_profit",
            "partial_close_volume",
            "close_position",
            "reason"
        }

        unknown_fields = set(decision) - allowed_fields

        if unknown_fields:
            raise ValueError(
                "Unsupported position decision fields: "
                f"{sorted(unknown_fields)}"
            )

        result = {
            "position_id": str(position.position_id),
            "account_id": str(position.account_id),
            "symbol": str(position.symbol),
            "metrics": metrics,
            "decision": dict(decision),
            "evaluated_at": utc_now()
        }

        position_id = str(position.position_id)
        self.last_position_decisions[position_id] = result

        return decision

    async def evaluate_account(self, account_snapshot):
        """
        Produce an observational account assessment only.

        Account policies are not allowed to block entries, reduce
        exposure, close positions, or close baskets.

        Account-level assessment must never interfere with the
        original entry strategy or independently execute trades.
        """
        if self.account_policy is None:
            raise RuntimeError(
                "Account intelligence policy is not configured"
            )

        if not isinstance(account_snapshot, dict):
            raise TypeError("account_snapshot must be a dictionary")

        account_id = self._identity(
            account_snapshot.get("account_id"),
            "account_id"
        )

        decision = self.account_policy(account_snapshot)

        if inspect.isawaitable(decision):
            decision = await decision

        if not isinstance(decision, dict):
            raise TypeError(
                "Account policy must return a dictionary"
            )

        action = str(
            decision.get("action", "none")
        ).strip().lower()

        # Account-wide execution actions are deliberately prohibited.
        if action != "none":
            raise ValueError(
                "Account intelligence is observational only. "
                "Entry blocking, exposure reduction, position closing "
                "and basket closing are not permitted."
            )

        result = {
            "account_id": account_id,
            "action": "none",
            "reason": decision.get("reason"),
            "position_ids": [],
            "reductions": None,
            "assessment": {
                key: value
                for key, value in decision.items()
                if key not in {
                    "action",
                    "position_ids",
                    "reductions"
                }
            },
            "evaluated_at": utc_now()
        }

        self.last_account_decisions[account_id] = result

        return result

    def get_last_position_decision(self, position_id):
        return self.last_position_decisions.get(str(position_id))

    def get_last_account_decision(self, account_id):
        return self.last_account_decisions.get(str(account_id))

    def clear_account_history(self, account_id):
        account_id = self._identity(account_id, "account_id")

        keys = [
            key
            for key in self.market_history
            if key[0] == account_id
        ]

        for key in keys:
            del self.market_history[key]

        position_ids = [
            position_id
            for position_id, result in self.last_position_decisions.items()
            if result["account_id"] == account_id
        ]

        for position_id in position_ids:
            del self.last_position_decisions[position_id]

        self.last_account_decisions.pop(account_id, None)
