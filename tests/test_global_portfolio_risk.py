from global_portfolio_risk import build_global_portfolio_risk_report


def trade(symbol, t, direction="BUY", result=1.0, group=None, duration=1800, strategy="s"):
    return {
        "symbol": symbol, "signal_timestamp": t, "entry_timestamp": t + 60,
        "exit_timestamp": t + 60 + duration, "direction": direction,
        "regime": "TREND", "exit_profile": "fixed", "strategy": strategy,
        "net_r": result, "independence_group": group or f"g{t}",
    }


def test_one_global_budget_and_currency_gross_cap_across_symbols():
    rows = [
        trade("EURUSD", 1000), trade("GBPUSD", 1000),
        trade("USDJPY", 1000),
    ]
    report = build_global_portfolio_risk_report(
        rows, max_concurrent_positions=3, currency_gross_limit_r=0.5,
    )
    metrics = report["exit_profile_policy_reports"][0]["training"]
    # The simultaneous USD quote/base exposure would exceed the 0.5R cap.
    assert metrics["accepted_positions"] == 0
    assert metrics["blocked_positions"]["currency_gross_limit"] == 3
    assert report["global_portfolio_policy"]["one_shared_risk_budget_across_all_symbols_per_exit_profile"] == 1.0


def test_concurrent_limit_is_global_not_per_pair():
    rows = [trade("EURUSD", 1000), trade("GBPUSD", 1000)]
    report = build_global_portfolio_risk_report(rows, max_concurrent_positions=1)
    assert report["exit_profile_policy_reports"][0]["training"]["accepted_positions"] == 0
    assert report["exit_profile_policy_reports"][0]["training"]["blocked_positions"]["concurrent_position_limit"] == 2


def test_same_pair_duplicate_strategy_emissions_become_one_position():
    rows = [
        trade("EURUSD", 1000, result=1.0, strategy="a"),
        trade("EURUSD", 1000, result=0.5, strategy="b"),
    ]
    report = build_global_portfolio_risk_report(rows)
    assert report["event_count"] == 1
    assert report["exit_profile_policy_reports"][0]["training"]["candidate_positions"] == 1
    assert report["exit_profile_policy_reports"][0]["training"]["accepted_positions"] == 1


def test_conflicting_same_pair_signal_abstains():
    rows = [trade("EURUSD", 1000), trade("EURUSD", 1000, direction="SELL", strategy="b")]
    report = build_global_portfolio_risk_report(rows)
    assert report["event_count"] == 0
    assert report["ambiguous_signal_groups_abstained"] == 1


def test_group_purge_and_safety_flags():
    rows = [trade("EURUSD", 1000 + i * 3600, group=f"g{i}") for i in range(12)]
    report = build_global_portfolio_risk_report(rows)
    assert report["exit_profile_policy_reports"][0]["partition_status"] == "CHRONOLOGICAL_GROUP_PURGED"
    assert report["exit_profile_policy_reports"][0]["untouched_later_holdout"]["candidate_positions"] > 0
    assert report["execution_enabled"] is False
    assert report["orders_submitted"] is False
    assert report["promotion_authorized"] is False
