from apps.api.payments.flutterwave import load_plans


def test_configured_subscription_plan_amounts_and_durations():
    plans = load_plans()
    assert str(plans["PLAN_15D"]["amount"]) == "25"
    assert plans["PLAN_15D"]["duration_days"] == 15
    assert plans["PLAN_33D"]["duration_days"] == 33
    assert plans["PLAN_70D"]["duration_days"] == 70
