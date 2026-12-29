from portfolio_cooperation_research import build_portfolio_cooperation_report


def _trade(strategy, signal_time, result=1.0, *, direction="BUY", exit_profile="fixed",
           group=None, duration=1800, regime="TREND"):
    return {
        "strategy": strategy, "symbol": "EURUSD", "direction": direction,
        "regime": regime, "exit_profile": exit_profile,
        "signal_timestamp": signal_time, "entry_timestamp": signal_time + 900,
        "exit_timestamp": signal_time + 900 + duration, "net_r": result,
        "independence_group": group or f"g{signal_time}",
    }


def test_portfolio_replay_has_later_holdout_and_standalone_baselines():
    rows = []
    for i in range(12):
        t = 1_000 + i * 3_600
        rows.extend((_trade("alpha", t, 1.0), _trade("beta", t, 0.5)))
    report = build_portfolio_cooperation_report(rows, strategy_universe=("alpha", "beta"))
    assert report["status"] == "PORTFOLIO_REPLAY_AVAILABLE"
    policy = next(p for p in report["policies"] if p["policy"] == "AND")
    partitions = policy["chronological_partitions"]
    assert partitions["method"].startswith("60_20_20")
    assert partitions["untouched_later_holdout"]["candidate_events"] > 0
    assert set(policy["standalone_full_period"]) == {"alpha", "beta"}
    assert policy["no_combination_baseline"]["accepted_positions"] == 0
    assert policy["holdout_comparison"]["status"] in {"SCORABLE_HOLDOUT", "INSUFFICIENT_HOLDOUT_POSITIONS"}
    assert "delta_vs_a_r" in policy["holdout_comparison"]
    assert "pair_direction_regime_breakdown" in policy
    assert report["execution_enabled"] is False
    assert report["promotion_authorized"] is False


def test_overlapping_positions_are_capped_and_opposite_direction_is_blocked():
    rows = []
    for i in range(8):
        t = 10_000 + i * 300
        rows.extend((_trade("alpha", t, 1.0, duration=1800),
                     _trade("beta", t, 1.0, duration=1800)))
    report = build_portfolio_cooperation_report(
        rows, strategy_universe=("alpha", "beta"), max_concurrent_positions=1,
    )
    policy = next(p for p in report["policies"] if p["policy"] == "AND")
    metrics = policy["full_period_diagnostic"]
    assert metrics["accepted_positions"] < metrics["candidate_events"]
    assert metrics["blocked_by_position_limit"] > 0
    assert metrics["per_position_risk_r"] == 1.0


def test_same_event_opposite_direction_abstains_instead_of_netting_votes():
    rows = [
        _trade("alpha", 50_000, 1.0, direction="BUY"),
        _trade("beta", 50_000, -1.0, direction="SELL"),
    ]
    report = build_portfolio_cooperation_report(rows, strategy_universe=("alpha", "beta"))
    policy = next(p for p in report["policies"] if p["policy"] == "OR")
    assert policy["signal_conflicts_abstained"] == 1
    assert policy["event_count"] == 0



def test_exit_profiles_are_separate_strata_not_duplicate_votes():
    rows = []
    for i in range(6):
        t = 80_000 + i * 3_600
        for profile in ("fixed_1r", "fixed_1_5r", "fixed_2r"):
            rows.extend((
                _trade("alpha", t, 1.0, exit_profile=profile),
                _trade("beta", t, 0.5, exit_profile=profile),
            ))
    report = build_portfolio_cooperation_report(rows, strategy_universe=("alpha", "beta"))
    and_policies = [p for p in report["policies"] if p["policy"] == "AND"]
    assert {p["exit_profile"] for p in and_policies} == {"fixed_1r", "fixed_1_5r", "fixed_2r"}
    assert all(p["event_count"] == 6 for p in and_policies)
