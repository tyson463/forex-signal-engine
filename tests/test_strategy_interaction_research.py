from market_intelligence_research import build_market_intelligence_report
from strategy_interaction_research import build_strategy_interaction_report


def _row(strategy, direction, timestamp, result, regime="TREND"):
    return {
        "symbol": "EURUSD", "timeframe": "M15", "strategy": strategy,
        "direction": direction, "regime": regime, "signal_timestamp": timestamp,
        "entry_timestamp": timestamp + 900, "exit_timestamp": timestamp + 1800,
        "exit_profile": "fixed_1_5r", "net_r": result,
        "independence_group": f"event-{timestamp}", "session": "LONDON_UTC",
        "market_context": {
            "atr_fast_to_slow_ratio": 1.1,
            "ema_separation_atr": 0.5,
            "ema20_slope_5bar_atr": 0.2,
            "directional_efficiency_10bar": 0.7,
            "rsi14": 60,
            "close_position_20bar_range": 0.8,
            "body_to_range": 0.6,
            "upper_wick_to_range": 0.1,
            "lower_wick_to_range": 0.1,
        },
    }


def test_strategy_interactions_compare_only_same_pair_same_signal_events():
    rows = [
        _row("alpha", "BUY", 1000, 1.0),
        _row("beta", "BUY", 1000, 0.5),
        _row("alpha", "BUY", 2000, -1.0),
        _row("gamma", "SELL", 2000, -0.5),
    ]
    report = build_strategy_interaction_report(rows, strategy_universe=("alpha", "beta", "gamma"))
    ab = next(x for x in report["interactions"]
              if x["strategy_a"] == "alpha" and x["strategy_b"] == "beta")
    assert ab["shared_event_count"] == 1
    assert ab["matched_a_outcomes"]["mean_net_r"] == 1.0
    assert report["directional_conflicts"]
    assert report["execution_enabled"] is False


def test_market_intelligence_uses_signal_time_context_and_stays_descriptive():
    report = build_market_intelligence_report([
        _row("alpha", "BUY", 1000, 1.0),
        _row("alpha", "BUY", 2000, -1.0),
        _row("alpha", "BUY", 3000, 0.5),
    ])
    assert report["status"] == "FEATURE_CONTEXT_AVAILABLE"
    cell = report["cells"][0]
    assert cell["context_features"]["rsi14"]["status"] == "DESCRIPTIVE_ONLY"
    assert report["execution_enabled"] is False
