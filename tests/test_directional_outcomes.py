from datetime import datetime, timezone

import pytest

from directional_outcomes import record_two_sided_observation, resolve_two_sided_observations


class Result:
    rowcount = 1


class Rows:
    def __init__(self, rows=()):
        self.rows = rows

    def fetchall(self):
        return self.rows


class Connection:
    def __init__(self):
        self.calls = []

    def execute(self, sql, params):
        self.calls.append((sql, params))
        if sql.lstrip().startswith("SELECT id, side"):
            return Rows([(1, "BUY", 1.1002, 0.0001), (2, "SELL", 1.1000, 0.0001)])
        return Result()


def test_records_both_executable_sides_even_when_engine_signal_is_wait():
    conn = Connection()
    now = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)
    inserted = record_two_sided_observation(
        conn, account_id=7, symbol="eurusd", strategy_version="m1-v1",
        candle_timestamp=123456, bid=1.1000, ask=1.1002,
        pip_size=0.0001, observed_at=now, engine_signal="BUY",
        decision_context={"body_ratio": 0.8, "close_location": 0.9},
    )
    assert inserted == 2
    assert [call[1][5] for call in conn.calls] == ["BUY", "SELL"]
    assert [call[1][11] for call in conn.calls] == ["BUY", "BUY"]
    import json
    assert json.loads(conn.calls[0][1][12]) == {"body_ratio": 0.8, "close_location": 0.9}
    assert [call[1][6] for call in conn.calls] == [1.1002, 1.1000]
    assert all("ON CONFLICT" in call[0] for call in conn.calls)


def test_resolves_both_directions_after_each_horizon_at_executable_exit_prices():
    conn = Connection()
    now = datetime(2026, 12, 21, 13, 0, tzinfo=timezone.utc)
    resolved = resolve_two_sided_observations(
        conn, account_id=7, symbol="EURUSD", bid=1.1010, ask=1.1012, now=now,
    )
    assert resolved == {"5m": 2, "15m": 2, "1h": 2, "4h": 2}
    updates = [
        params for sql, params in conn.calls
        if sql.lstrip().startswith("UPDATE directional_outcome_observations")
    ]
    assert updates[0][0] == pytest.approx(8.0)
    assert updates[1][0] == pytest.approx(-12.0)
    assert len(updates) == 8


def test_rejects_invalid_quotes_and_pip_size_without_writing():
    conn = Connection()
    with pytest.raises(ValueError, match="Valid account"):
        record_two_sided_observation(
            conn, account_id=7, symbol="EURUSD", strategy_version="m1-v1",
            candle_timestamp=1, bid=1.2, ask=1.1, pip_size=0.0001,
        )
    with pytest.raises(ValueError, match="valid bid/ask"):
        resolve_two_sided_observations(
            conn, account_id=7, symbol="EURUSD", bid=1.2, ask=1.1,
        )
    assert conn.calls == []
