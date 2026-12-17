from datetime import datetime, timezone

import pytest

from strategy_observations import record_strategy_observations


class Result:
    rowcount = 1


class Connection:
    def __init__(self):
        self.calls = []

    def execute(self, sql, params):
        self.calls.append((sql, params))
        return Result()


def research():
    return {
        "strategy_lab_version": "strategy-lab-0.2",
        "spread_to_atr": 0.02,
        "signals": {
            "trend_continuation": {"signal": "BUY"},
            "breakout": {"signal": "WAIT"},
            "range_reversion": {"signal": "SELL"},
        },
        "research_only": True,
        "execution_enabled": False,
        "orders_submitted": False,
    }


def test_records_each_active_strategy_separately_at_executable_quote_side():
    conn = Connection()
    inserted = record_strategy_observations(
        conn, account_id=7, symbol="eurusd", strategy_research=research(),
        m15_timestamp=1234, bid=1.1, ask=1.1002,
        observed_at=datetime(2026, 12, 17, tzinfo=timezone.utc),
    )
    assert inserted == 2
    assert len(conn.calls) == 2
    assert [call[1][3] for call in conn.calls] == ["BUY", "SELL"]
    assert [call[1][7] for call in conn.calls] == [1.1002, 1.1]


def test_rejects_any_strategy_result_not_explicitly_research_only():
    conn = Connection()
    result = research()
    result["execution_enabled"] = True
    with pytest.raises(ValueError, match="execution must remain disabled"):
        record_strategy_observations(
            conn, account_id=7, symbol="EURUSD", strategy_research=result,
            m15_timestamp=1234, bid=1.1, ask=1.1002,
        )
    assert not conn.calls


def test_wait_signals_are_not_counted_as_entries():
    conn = Connection()
    result = research()
    result["signals"] = {"breakout": {"signal": "WAIT"}}
    assert record_strategy_observations(
        conn, account_id=7, symbol="EURUSD", strategy_research=result,
        m15_timestamp=1234, bid=1.1, ask=1.1002,
    ) == 0
    assert not conn.calls



class OutcomeConnection:
    def __init__(self):
        self.calls = []

    def execute(self, sql, params):
        self.calls.append((sql, params))
        if sql.lstrip().startswith("SELECT id, side"):
            return OutcomeRows([(1, "BUY", 1.1002), (2, "SELL", 1.1000)])
        return OutcomeRows([])


class OutcomeRows:
    def __init__(self, rows):
        self.rows = rows

    def fetchall(self):
        return self.rows


def test_resolves_matured_signals_at_executable_quote_sides_for_each_horizon():
    from strategy_observations import resolve_strategy_observations

    conn = OutcomeConnection()
    resolved = resolve_strategy_observations(
        conn, account_id=7, symbol="EURUSD", bid=1.1010, ask=1.1012,
        now=datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc),
    )
    assert resolved == {"15m": 2, "1h": 2, "4h": 2}
    updates = [
        (sql, params) for sql, params in conn.calls
        if sql.lstrip().startswith("UPDATE strategy_observations")
        and "SET outcome_" in sql
        and "SET outcome_status" not in sql
    ]
    assert updates[0][1][0] == pytest.approx(8.0)   # BUY: exit at bid, entry at ask
    assert updates[1][1][0] == pytest.approx(-12.0) # SELL: exit at ask, entry at bid
    assert "EXTRACT(EPOCH FROM (%s - observed_at))" in updates[0][0]
    assert updates[0][1][2] == datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
    assert len(updates) == 6


def test_resolver_rejects_invalid_market_quotes():
    from strategy_observations import resolve_strategy_observations

    with pytest.raises(ValueError, match="valid bid/ask"):
        resolve_strategy_observations(
            OutcomeConnection(), account_id=7, symbol="EURUSD", bid=1.2, ask=1.1,
        )
