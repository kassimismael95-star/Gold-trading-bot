
import json
import math
import sqlite3
import threading

from datetime import datetime, timezone
from pathlib import Path


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def _required_id(value, name):
    if value is None:
        raise ValueError(f"{name} is required")

    result = str(value).strip()

    if not result or result.lower() == "none":
        raise ValueError(f"{name} is required")

    return result


def _finite_number(value, name, allow_none=False):
    if value is None and allow_none:
        return None

    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{name} must be a valid number")

    if not math.isfinite(number):
        raise ValueError(f"{name} must be finite")

    return number


class TradingLearningEngine:
    """
    Observation-only trading learning engine.

    Records:
    - Completed trade outcomes.
    - Broker-confirmed management events.
    - Historical performance statistics.
    - Learning observations for later human review.

    This engine cannot:
    - Rewrite trading strategy code.
    - Change original signal calculations.
    - Change lot sizing.
    - Increase trading risk.
    - Modify live broker positions.
    - Block, approve, delay or reject entries.
    - Override the original entry engine.

    Learning records are informational only.
    """

    def __init__(self, database_path="data/trading_learning.db"):
        if not database_path:
            raise ValueError("database_path is required")

        self.database_path = str(database_path)
        self.lock = threading.RLock()

        Path(self.database_path).parent.mkdir(
            parents=True,
            exist_ok=True
        )

        self.learning_mode = "OBSERVATION_ONLY"

        self._initialise_database()

    def _connect(self):
        connection = sqlite3.connect(
            self.database_path,
            timeout=30
        )

        connection.row_factory = sqlite3.Row

        return connection

    def _initialise_database(self):
        with self.lock:
            connection = self._connect()

            try:
                connection.execute("""
                    CREATE TABLE IF NOT EXISTS trade_outcomes (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        account_id TEXT NOT NULL,
                        position_id TEXT NOT NULL,
                        symbol TEXT,
                        direction TEXT,
                        entry_price REAL,
                        exit_price REAL,
                        volume REAL,
                        realised_profit REAL,
                        entry_confidence REAL,
                        momentum_state TEXT,
                        reversal_state TEXT,
                        exit_reason TEXT,
                        market_context TEXT,
                        opened_at TEXT,
                        closed_at TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        UNIQUE(account_id, position_id)
                    )
                """)

                connection.execute("""
                    CREATE TABLE IF NOT EXISTS management_events (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        account_id TEXT NOT NULL,
                        position_id TEXT NOT NULL,
                        event_type TEXT NOT NULL,
                        event_reason TEXT,
                        previous_stop_loss REAL,
                        new_stop_loss REAL,
                        previous_take_profit REAL,
                        new_take_profit REAL,
                        volume_before REAL,
                        volume_after REAL,
                        realised_profit REAL,
                        market_context TEXT,
                        created_at TEXT NOT NULL
                    )
                """)

                connection.execute("""
                    CREATE TABLE IF NOT EXISTS learning_observations (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        account_id TEXT NOT NULL,
                        observation_type TEXT NOT NULL,
                        observation TEXT NOT NULL,
                        sample_size INTEGER NOT NULL,
                        created_at TEXT NOT NULL
                    )
                """)

                connection.execute("""
                    CREATE INDEX IF NOT EXISTS idx_trade_account
                    ON trade_outcomes(account_id)
                """)

                connection.execute("""
                    CREATE INDEX IF NOT EXISTS idx_trade_symbol
                    ON trade_outcomes(symbol)
                """)

                connection.execute("""
                    CREATE INDEX IF NOT EXISTS idx_events_position
                    ON management_events(position_id)
                """)

                connection.execute("""
                    CREATE INDEX IF NOT EXISTS idx_events_account
                    ON management_events(account_id)
                """)

                connection.execute("""
                    CREATE INDEX IF NOT EXISTS idx_observations_account
                    ON learning_observations(account_id)
                """)

                connection.commit()

            except Exception:
                connection.rollback()
                raise

            finally:
                connection.close()

    @staticmethod
    def _json(value):
        return json.dumps(
            value if value is not None else {},
            default=str,
            separators=(",", ":"),
            allow_nan=False
        )

    @staticmethod
    def _optional_number(value, name):
        return _finite_number(
            value,
            name,
            allow_none=True
        )

    def record_trade_outcome(
        self,
        account_id,
        position_id,
        symbol,
        direction,
        entry_price,
        exit_price,
        volume,
        realised_profit,
        entry_confidence=None,
        momentum_state=None,
        reversal_state=None,
        exit_reason=None,
        market_context=None,
        opened_at=None,
        closed_at=None
    ):
        """
        Store a completed position outcome.

        Repeated reports for the same account and position update
        the existing outcome instead of creating duplicate trades.

        The broker remains the source of truth for trade completion.
        """
        account_id = _required_id(account_id, "account_id")
        position_id = _required_id(position_id, "position_id")

        if symbol is None or not str(symbol).strip():
            raise ValueError("symbol is required")

        direction = str(direction).strip().upper()

        if direction not in {"BUY", "SELL"}:
            raise ValueError("direction must be BUY or SELL")

        entry_price = _finite_number(
            entry_price,
            "entry_price"
        )

        exit_price = _finite_number(
            exit_price,
            "exit_price"
        )

        volume = _finite_number(volume, "volume")

        realised_profit = _finite_number(
            realised_profit,
            "realised_profit"
        )

        if entry_price <= 0:
            raise ValueError("entry_price must be positive")

        if exit_price <= 0:
            raise ValueError("exit_price must be positive")

        if volume <= 0:
            raise ValueError("volume must be positive")

        entry_confidence = self._optional_number(
            entry_confidence,
            "entry_confidence"
        )

        if entry_confidence is not None:
            if not 0 <= entry_confidence <= 100:
                raise ValueError(
                    "entry_confidence must be between 0 and 100"
                )

        closed_at = closed_at or utc_now()

        values = (
            account_id,
            position_id,
            str(symbol).strip(),
            direction,
            entry_price,
            exit_price,
            volume,
            realised_profit,
            entry_confidence,
            momentum_state,
            reversal_state,
            exit_reason,
            self._json(market_context),
            opened_at,
            closed_at,
            utc_now()
        )

        with self.lock:
            connection = self._connect()

            try:
                connection.execute("""
                    INSERT INTO trade_outcomes (
                        account_id,
                        position_id,
                        symbol,
                        direction,
                        entry_price,
                        exit_price,
                        volume,
                        realised_profit,
                        entry_confidence,
                        momentum_state,
                        reversal_state,
                        exit_reason,
                        market_context,
                        opened_at,
                        closed_at,
                        created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)

                    ON CONFLICT(account_id, position_id)
                    DO UPDATE SET
                        exit_price = excluded.exit_price,
                        realised_profit = excluded.realised_profit,
                        momentum_state = excluded.momentum_state,
                        reversal_state = excluded.reversal_state,
                        exit_reason = excluded.exit_reason,
                        market_context = excluded.market_context,
                        closed_at = excluded.closed_at
                """, values)

                connection.commit()

            except Exception:
                connection.rollback()
                raise

            finally:
                connection.close()

        return {
            "recorded": True,
            "account_id": account_id,
            "position_id": position_id
        }

    def record_management_event(
        self,
        account_id,
        position_id,
        event_type,
        event_reason=None,
        previous_stop_loss=None,
        new_stop_loss=None,
        previous_take_profit=None,
        new_take_profit=None,
        volume_before=None,
        volume_after=None,
        realised_profit=None,
        market_context=None
    ):
        """
        Record an actual or broker-confirmed management event.

        This method only records the event.
        It does not execute or approve broker operations.
        """
        account_id = _required_id(account_id, "account_id")
        position_id = _required_id(position_id, "position_id")

        if event_type is None or not str(event_type).strip():
            raise ValueError("event_type is required")

        numeric_values = {
            "previous_stop_loss": previous_stop_loss,
            "new_stop_loss": new_stop_loss,
            "previous_take_profit": previous_take_profit,
            "new_take_profit": new_take_profit,
            "volume_before": volume_before,
            "volume_after": volume_after,
            "realised_profit": realised_profit
        }

        validated = {
            name: self._optional_number(value, name)
            for name, value in numeric_values.items()
        }

        for name in ("volume_before", "volume_after"):
            value = validated[name]

            if value is not None and value < 0:
                raise ValueError(f"{name} cannot be negative")

        with self.lock:
            connection = self._connect()

            try:
                cursor = connection.execute("""
                    INSERT INTO management_events (
                        account_id,
                        position_id,
                        event_type,
                        event_reason,
                        previous_stop_loss,
                        new_stop_loss,
                        previous_take_profit,
                        new_take_profit,
                        volume_before,
                        volume_after,
                        realised_profit,
                        market_context,
                        created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    account_id,
                    position_id,
                    str(event_type).strip(),
                    event_reason,
                    validated["previous_stop_loss"],
                    validated["new_stop_loss"],
                    validated["previous_take_profit"],
                    validated["new_take_profit"],
                    validated["volume_before"],
                    validated["volume_after"],
                    validated["realised_profit"],
                    self._json(market_context),
                    utc_now()
                ))

                connection.commit()

                event_id = cursor.lastrowid

            except Exception:
                connection.rollback()
                raise

            finally:
                connection.close()

        return {
            "recorded": True,
            "event_id": event_id
        }

    def get_account_performance(self, account_id):
        """
        Calculate realised trading performance for one account.

        Break-even trades remain included in total trades but are
        not counted as wins or losses.
        """
        account_id = _required_id(account_id, "account_id")

        with self.lock:
            connection = self._connect()

            try:
                rows = connection.execute("""
                    SELECT
                        COUNT(*) AS total_trades,

                        SUM(CASE
                            WHEN realised_profit > 0 THEN 1
                            ELSE 0
                        END) AS winning_trades,

                        SUM(CASE
                            WHEN realised_profit < 0 THEN 1
                            ELSE 0
                        END) AS losing_trades,

                        SUM(realised_profit) AS total_realised_profit,
                        AVG(realised_profit) AS average_profit,
                        MAX(realised_profit) AS best_trade,
                        MIN(realised_profit) AS worst_trade

                    FROM trade_outcomes
                    WHERE account_id = ?
                """, (account_id,)).fetchone()

            finally:
                connection.close()

        total = rows["total_trades"] or 0
        wins = rows["winning_trades"] or 0
        losses = rows["losing_trades"] or 0

        return {
            "account_id": account_id,
            "total_trades": total,
            "winning_trades": wins,
            "losing_trades": losses,
            "break_even_trades": total - wins - losses,
            "win_rate": (
                wins / total
                if total else None
            ),
            "total_realised_profit": (
                rows["total_realised_profit"] or 0.0
            ),
            "average_profit": rows["average_profit"],
            "best_trade": rows["best_trade"],
            "worst_trade": rows["worst_trade"],
            "learning_mode": self.learning_mode
        }

    def get_symbol_performance(self, account_id):
        """
        Compare realised outcomes by traded symbol.
        """
        account_id = _required_id(account_id, "account_id")

        with self.lock:
            connection = self._connect()

            try:
                rows = connection.execute("""
                    SELECT
                        symbol,
                        COUNT(*) AS total_trades,

                        SUM(CASE
                            WHEN realised_profit > 0 THEN 1
                            ELSE 0
                        END) AS winning_trades,

                        SUM(realised_profit) AS total_profit,
                        AVG(realised_profit) AS average_profit

                    FROM trade_outcomes
                    WHERE account_id = ?
                    GROUP BY symbol
                    ORDER BY total_profit DESC
                """, (account_id,)).fetchall()

            finally:
                connection.close()

        return [
            {
                "symbol": row["symbol"],
                "total_trades": row["total_trades"],
                "winning_trades": row["winning_trades"],
                "total_profit": row["total_profit"] or 0.0,
                "average_profit": row["average_profit"]
            }
            for row in rows
        ]

    def create_learning_observation(
        self,
        account_id,
        observation_type,
        observation,
        sample_size
    ):
        """
        Save an observation for later review.

        An observation is not an approved trading-rule change.
        """
        account_id = _required_id(account_id, "account_id")

        if observation_type is None or not str(
            observation_type
        ).strip():
            raise ValueError("observation_type is required")

        if isinstance(sample_size, bool):
            raise ValueError("sample_size must be a non-negative integer")

        try:
            sample_size = int(sample_size)
        except (TypeError, ValueError, OverflowError):
            raise ValueError(
                "sample_size must be a non-negative integer"
            )

        if sample_size < 0:
            raise ValueError("sample_size cannot be negative")

        observation_json = self._json(observation)

        with self.lock:
            connection = self._connect()

            try:
                cursor = connection.execute("""
                    INSERT INTO learning_observations (
                        account_id,
                        observation_type,
                        observation,
                        sample_size,
                        created_at
                    )
                    VALUES (?, ?, ?, ?, ?)
                """, (
                    account_id,
                    str(observation_type).strip(),
                    observation_json,
                    sample_size,
                    utc_now()
                ))

                connection.commit()

                observation_id = cursor.lastrowid

            except Exception:
                connection.rollback()
                raise

            finally:
                connection.close()

        return {
            "recorded": True,
            "observation_id": observation_id,
            "mode": self.learning_mode
        }

    def get_learning_observations(self, account_id):
        account_id = _required_id(account_id, "account_id")

        with self.lock:
            connection = self._connect()

            try:
                rows = connection.execute("""
                    SELECT *
                    FROM learning_observations
                    WHERE account_id = ?
                    ORDER BY id DESC
                """, (account_id,)).fetchall()

            finally:
                connection.close()

        results = []

        for row in rows:
            item = dict(row)

            try:
                item["observation"] = json.loads(
                    item["observation"]
                )
            except (TypeError, ValueError):
                pass

            results.append(item)

        return results

    def get_recent_trades(self, account_id, limit=100):
        """
        Retrieve recent completed trades for analysis.
        """
        account_id = _required_id(account_id, "account_id")

        if isinstance(limit, bool):
            raise ValueError("limit must be an integer")

        try:
            limit = int(limit)
        except (TypeError, ValueError, OverflowError):
            raise ValueError("limit must be an integer")

        limit = max(1, min(limit, 1000))

        with self.lock:
            connection = self._connect()

            try:
                rows = connection.execute("""
                    SELECT *
                    FROM trade_outcomes
                    WHERE account_id = ?
                    ORDER BY id DESC
                    LIMIT ?
                """, (account_id, limit)).fetchall()

            finally:
                connection.close()

        results = []

        for row in rows:
            item = dict(row)

            try:
                item["market_context"] = json.loads(
                    item["market_context"]
                )
            except (TypeError, ValueError):
                pass

            results.append(item)

        return results

    def get_status(self):
        return {
            "learning_mode": self.learning_mode,
            "automatic_strategy_changes": False,
            "automatic_risk_increases": False,
            "automatic_entry_changes": False,
            "live_position_modification": False,
            "database": self.database_path
        }
