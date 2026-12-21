from datetime import datetime, timezone

import pytest

from mtf_directional_journal import record_mtf_candidate_observation


class Result:
    rowcount = 1


class Rows:
    def fetchall(self):
        return []


class Connection:
    def __init__(self):
        self.calls = []

    def execute(self, sql, params=None):
        self.calls.append((sql, params))
        if sql.lstrip().startswith("SELECT id, side"):
            return Rows()
        return Result()


def features():
    return {
        "H4": {
            "last_timestamp": 1000, "last_close": 1.2,
            "ema50": 1.19, "ema200": 1.18, "rsi14": 58,
            "atr14": 0.01, "atr_pct": 0.8, "completed_candles": 250,
            "market_structure": {"direction": "BULLISH", "previous_high": 1.18,
                                 "previous_low": 1.15, "recent_high": 1.2,
                                 "recent_low": 1.17},
        },
        "H1": {
            "last_timestamp": 2000, "last_close": 1.2,
            "ema50": 1.19, "ema200": 1.18, "rsi14": 57,
            "atr14": 0.005, "atr_pct": 0.4, "completed_candles": 250,
            "market_structure": {"direction": "BULLISH", "previous_high": 1.19,
                                 "previous_low": 1.17, "recent_high": 1.2,
                                 "recent_low": 1.18},
        },
        "M15": {
            "last_timestamp": 3000, "last_close": 1.2,
            "ema50": 1.19, "ema200": 1.18, "rsi14": 56,
            "atr14": 0.002, "atr_pct": 0.16, "completed_candles": 250,
            "market_structure": {"direction": "BULLISH", "previous_high": 1.19,
                                 "previous_low": 1.18, "recent_high": 1.2,
                                 "recent_low": 1.19},
        },
    }


def test_records_both_sides_and_full_mtf_context_for_candidate():
    conn = Connection()
    now = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)
    result = record_mtf_candidate_observation(
        conn, account_id=7, symbol="eurusd",
        candidate={
            "candidate": True, "signal": "BUY", "score": 80,
            "classification": "STRONG", "orders_submitted": False,
            "strategy_gate": {"required_direction": "BUY"},
            "directional_intelligence": {"preferred_direction": "BUY"},
        },
        features_by_timeframe=features(), bid=1.1, ask=1.1002,
        pip_position=4, observed_at=now,
    )

    inserts = [(sql, params) for sql, params in conn.calls
               if sql.lstrip().startswith("INSERT INTO directional_outcome_observations")]
    assert result["inserted"] == 2
    assert result["engine_signal"] == "BUY"
    assert [params[5] for _, params in inserts] == ["BUY", "SELL"]
    assert [params[6] for _, params in inserts] == [1.1002, 1.1]
    assert all(params[2] == "mtf-confluence-0.2" for _, params in inserts)
    import json
    context = json.loads(inserts[0][1][12])
    assert context["features_by_timeframe"]["H4"]["ema50"] == 1.19
    assert context["mtf_required_direction"] == "BUY"
    assert context["orders_submitted"] is False


def test_records_wait_candidate_without_inventing_an_executed_signal():
    conn = Connection()
    result = record_mtf_candidate_observation(
        conn, account_id=7, symbol="GBPUSD",
        candidate={
            "candidate": False, "signal": "WAIT", "score": 60,
            "orders_submitted": False,
            "strategy_gate": {"required_direction": "SELL"},
        },
        features_by_timeframe=features(), bid=1.25, ask=1.2502,
        pip_position=4,
    )
    inserts = [params for sql, params in conn.calls
               if sql.lstrip().startswith("INSERT INTO directional_outcome_observations")]
    assert result["engine_signal"] == "WAIT"
    assert [params[11] for params in inserts] == ["WAIT", "WAIT"]


def test_rejects_candidate_with_execution_or_submitted_orders():
    conn = Connection()
    candidate = {"candidate": True, "signal": "BUY", "orders_submitted": True}
    with pytest.raises(ValueError, match="non-submitted"):
        record_mtf_candidate_observation(
            conn, account_id=7, symbol="EURUSD", candidate=candidate,
            features_by_timeframe=features(), bid=1.1, ask=1.1002,
            pip_position=4,
        )
    assert not conn.calls


def test_rejects_missing_m15_time_or_invalid_pip_position():
    conn = Connection()
    broken = features()
    broken["M15"].pop("last_timestamp")
    candidate = {"candidate": False, "signal": "WAIT", "orders_submitted": False}
    with pytest.raises(ValueError, match="M15 last_timestamp"):
        record_mtf_candidate_observation(
            conn, account_id=7, symbol="EURUSD", candidate=candidate,
            features_by_timeframe=broken, bid=1.1, ask=1.1002,
            pip_position=4,
        )
    with pytest.raises(ValueError, match="pip_position"):
        record_mtf_candidate_observation(
            conn, account_id=7, symbol="EURUSD", candidate=candidate,
            features_by_timeframe=features(), bid=1.1, ask=1.1002,
            pip_position=0,
        )
    assert not conn.calls
