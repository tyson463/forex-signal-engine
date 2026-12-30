from research_satan_outcomes import (
    _row, SATAN_STRATEGIES, persist_research_satan_outcomes,
)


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


def test_persist_uses_cursor_executemany():
    class FakeCursor:
        def __init__(self):
            self.calls = []

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def executemany(self, sql, rows):
            self.calls.append((sql, rows))

    class FakeConnection:
        def __init__(self):
            self.fake_cursor = FakeCursor()

        def cursor(self):
            return self.fake_cursor

    conn = FakeConnection()
    trade = {
        "strategy": "satan_displacement_retest",
        "strategy_version": "test:0.1",
        "symbol": "EURUSD",
        "timeframe": "M15",
        "direction": "BUY",
        "regime": "TREND",
        "entry_timestamp": 1000,
        "entry_price": 1.1,
        "exit_timestamp": 1900,
        "exit_price": 1.101,
        "exit_profile": "fixed_1_5r",
        "gross_pips": 10.0,
        "costs_pips": 0.4,
        "net_r": 0.8,
    }

    count = persist_research_satan_outcomes(
        conn, job_id="test-job", trades=[trade]
    )

    assert count == 1
    assert len(conn.fake_cursor.calls) == 1
    sql, rows = conn.fake_cursor.calls[0]
    assert "INSERT INTO research_satan_outcomes" in sql
    assert len(rows) == 1
