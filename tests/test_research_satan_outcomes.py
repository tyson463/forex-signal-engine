from research_satan_outcomes import _row, SATAN_STRATEGIES


def test_satan_research_row_preserves_spread_proxy_and_unknown_all_in_costs():
    trade = {
        "strategy": "satan_displacement_retest",
        "strategy_version": "candidate-generator:test:0.1",
        "symbol": "eurusd", "timeframe": "M15", "direction": "BUY",
        "regime": "TREND", "entry_timestamp": 1000, "entry_price": 1.1,
        "exit_timestamp": 1900, "exit_price": 1.101,
        "exit_profile": "fixed_1_5r", "gross_pips": 10.0,
        "costs_pips": 0.4, "net_r": 0.8,
        "independence_group": "EURUSD|900|1000",
        "market_context": {"rsi14": 60},
    }
    row = _row("job-1", trade)
    assert row[3] == "EURUSD"
    assert row[13] == 0.4
    assert row[17] == 9.6
    assert row[18] is None
    assert row[19] == 0.8


def test_non_satan_trade_is_not_persisted_to_satan_table():
    assert _row("job-1", {"strategy": "trend_pullback"}) is None
    assert len(SATAN_STRATEGIES) == 3
