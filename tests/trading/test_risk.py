from trading.broker_calculator import calculate_dynamic_tp_sl
from trading.lot_calculator import calculate_video_dynamic_burst, calculate_added_position_lot


def test_original_dynamic_stop_and_target_calculator():
    result = calculate_dynamic_tp_sl("BUY", 2000.0, 1.0, 8, 1, 0.30)
    assert result["stop_loss"] < 2000.0
    assert result["take_profit"] > 2000.0
    assert result["reward_risk_ratio"] >= 1.0


def test_original_equity_tier_lot_and_position_rules():
    lot, max_positions, basket_target = calculate_video_dynamic_burst(1000, 1000, 8)
    assert lot == 0.35
    assert max_positions == 18
    assert basket_target == 60.0
    assert calculate_added_position_lot(1000, 1000, 8, 3) == 0.36
from trading.risk_engine import RiskEngine


def test_risk_engine_does_not_apply_an_independent_drawdown_breaker():
    # The drawdown_limit argument remains for compatibility. The project
    # policy leaves trade decisions to the strategy/intelligence layer and
    # does not add a fixed equity-drawdown entry stop.
    engine = RiskEngine(drawdown_limit=20)
    assert engine.allow_entry(1000, 700, 0, 100, 10, 1, 0, 10)


def test_risk_engine_allows_safe_entry():
    engine = RiskEngine(drawdown_limit=35, max_positions=2, max_cost_ratio=.2)
    assert engine.allow_entry(1000, 990, 0, 100, 10, .1, 0, 2)
