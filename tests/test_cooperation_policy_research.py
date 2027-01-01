from cooperation_policy_research import build_cooperation_policy_report


def _trade(strategy, timestamp, result, group):
    return {
        "symbol": "EURUSD", "strategy": strategy, "direction": "BUY",
        "regime": "TREND", "exit_profile": "fixed_1_5r",
        "signal_timestamp": timestamp, "entry_timestamp": timestamp + 900,
        "net_r": result, "independence_group": group,
    }


def test_and_or_policy_proxies_use_same_event_intersection_and_union():
    rows = [
        _trade("alpha", 1000, 1.0, "g1"),
        _trade("beta", 1000, 0.5, "g1"),
        _trade("alpha", 2000, -1.0, "g2"),
        _trade("beta", 3000, 2.0, "g3"),
    ]
    report = build_cooperation_policy_report(rows, strategy_universe=("alpha", "beta"))
    assert report["status"] == "POLICY_PROXIES_AVAILABLE"
    policy = report["policies"][0]
    assert policy["shared_event_count"] == 1
    assert policy["union_event_count"] == 3
    assert policy["and_intersection"]["opportunities"] == 1
    assert policy["or_union"]["opportunities"] == 3
    assert policy["status"] == "DESCRIPTIVE_POLICY_REPLAY_ONLY_NOT_OOS_QUALIFIED"
    assert report["promotion_authorized"] is False


def test_no_coemission_does_not_fabricate_and_outcomes():
    rows = [
        _trade("alpha", 1000, 1.0, "g1"),
        _trade("beta", 2000, -1.0, "g2"),
    ]
    report = build_cooperation_policy_report(rows, strategy_universe=("alpha", "beta"))
    policy = report["policies"][0]
    assert policy["shared_event_count"] == 0
    assert policy["and_intersection"]["opportunities"] == 0
    assert policy["and_intersection"]["expectancy_net_r"] is None
