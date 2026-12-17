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
            return OutcomeRows([(1, "BUY", 1.1002, 0.0001), (2, "SELL", 1.1000, 0.0001)])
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



def test_strategy_summary_is_split_by_symbol_and_reports_sample_quality():
    from strategy_observations import get_strategy_observation_summary

    class SummaryRows:
        def fetchall(self):
            return [(
                "trend_continuation", "BUY", "EURUSD", 10,
                8, 1.2, 6, 1800.0,
                7, 1.0, 5, 4000.0,
                4, 0.5, 3, 16000.0,
            )]

    class SummaryConnection:
        def execute(self, sql, params):
            assert "GROUP BY strategy_name, side, symbol" in sql
            assert params == (7,)
            return SummaryRows()

    result = get_strategy_observation_summary(SummaryConnection(), account_id=7)
    assert result[0]["symbol"] == "EURUSD"
    assert result[0]["outcomes"]["15m"]["samples"] == 8
    assert result[0]["outcomes"]["15m"]["average_spread_adjusted_pips"] == 1.2
    assert result[0]["outcomes"]["15m"]["positive_rate"] == 0.75
    assert result[0]["outcomes"]["15m"]["average_elapsed_seconds"] == 1800.0


def test_gold_observations_require_and_store_broker_pip_precision():
    conn = Connection()
    with pytest.raises(ValueError, match="broker-reported pip_position"):
        record_strategy_observations(
            conn, account_id=7, symbol="XAUUSD", strategy_research=research(),
            m15_timestamp=1234, bid=2000.0, ask=2000.2,
        )
    assert not conn.calls
    inserted = record_strategy_observations(
        conn, account_id=7, symbol="XAUUSD", strategy_research=research(),
        m15_timestamp=1234, bid=2000.0, ask=2000.2, pip_position=2,
    )
    assert inserted == 2
    assert all(call[1][12] == pytest.approx(0.01) for call in conn.calls)


def test_gold_markouts_use_the_saved_broker_pip_size():
    from strategy_observations import resolve_strategy_observations

    class GoldRows:
        def __init__(self):
            self.calls = []
        def execute(self, sql, params):
            self.calls.append((sql, params))
            if sql.lstrip().startswith("SELECT id, side"):
                return OutcomeRows([(1, "BUY", 2000.2, 0.01), (2, "SELL", 2000.0, 0.01)])
            return OutcomeRows([])

    conn = GoldRows()
    resolved = resolve_strategy_observations(
        conn, account_id=7, symbol="XAUUSD", bid=2000.3, ask=2000.1,
        now=datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc),
    )
    assert resolved == {"15m": 2, "1h": 2, "4h": 2}
    updates = [params[0] for sql, params in conn.calls
               if sql.lstrip().startswith("UPDATE strategy_observations")
               and "SET outcome_" in sql and "SET outcome_status" not in sql]
    assert updates[0] == pytest.approx(10.0)
    assert updates[1] == pytest.approx(-10.0)
