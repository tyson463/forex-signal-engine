import pytest

from daily_profit_objective import evaluate_daily_profit_objective


def test_usd_target_is_met_at_twenty_and_has_no_profit_ceiling():
    at_target = evaluate_daily_profit_objective(
        daily_net_pnl=20, currency="USD", verified=True
    )
    above_target = evaluate_daily_profit_objective(
        daily_net_pnl=37.50, currency="USD", verified=True
    )
    assert at_target["status"] == "TARGET_MET"
    assert at_target["remaining_to_target"] == 0
    assert above_target["status"] == "TARGET_MET"
    assert above_target["daily_net_pnl"] == 37.50


def test_below_target_reports_gap_without_forcing_trades():
    result = evaluate_daily_profit_objective(
        daily_net_pnl=7.25, currency="USD", verified=True
    )
    assert result["status"] == "BELOW_TARGET"
    assert result["remaining_to_target"] == pytest.approx(12.75)
    assert result["execution_policy"] == "NO_FORCED_TRADES"


def test_unverified_or_wrong_currency_never_claims_target_met():
    for kwargs in (
        {"daily_net_pnl": 100, "currency": "USD", "verified": False},
        {"daily_net_pnl": 100, "currency": "KES", "verified": True},
        {"daily_net_pnl": 100, "currency": None, "verified": True},
    ):
        result = evaluate_daily_profit_objective(**kwargs)
        assert result["target_met"] is False
        assert result["daily_net_pnl"] is None
        assert result["remaining_to_target"] is None


def test_non_finite_profit_is_unverified():
    result = evaluate_daily_profit_objective(
        daily_net_pnl=float("nan"), currency="USD", verified=True
    )
    assert result["status"] == "UNVERIFIED"
    assert result["target_met"] is False


def test_currency_source_is_preserved_for_user_confirmed_demo_currency():
    result = evaluate_daily_profit_objective(
        daily_net_pnl=-3.16, currency="USD", verified=True,
        currency_source="USER_CONFIRMED",
    )
    assert result["status"] == "BELOW_TARGET"
    assert result["target_currency"] == "USD"
    assert result["currency_source"] == "USER_CONFIRMED"
    assert result["remaining_to_target"] == pytest.approx(23.16)
