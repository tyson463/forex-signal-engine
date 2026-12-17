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
        "strategy_lab_version": "strategy-lab-0.1",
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
