from trading.risk_engine import RiskEngine


def test_risk_engine_does_not_apply_an_independent_drawdown_breaker():
    # drawdown_limit remains for compatibility.
    # The project policy does not add a fixed equity-drawdown
    # entry stop independent of the strategy/intelligence layer.
    engine = RiskEngine(drawdown_limit=20)

    assert engine.allow_entry(
        1000, 700, 0, 100, 10, 1, 0, 10
    )


def test_risk_engine_allows_safe_entry():
    engine = RiskEngine(
        drawdown_limit=35,
        max_positions=2,
        max_cost_ratio=0.2,
    )

    assert engine.allow_entry(
        1000, 990, 0, 100, 10, 0.1, 0, 2
    )
