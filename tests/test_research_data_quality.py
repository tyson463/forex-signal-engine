import pytest

from research_data_quality import audit_observation_rows, audit_timestamp_gaps


def observation(ts=1_800_000_000, *, observed=None, candle=None, side="BUY"):
    candle = candle or {
        "timestamp": ts, "open": 1.1, "high": 1.102,
        "low": 1.099, "close": 1.101,
    }
    return {
        "symbol": "EURUSD",
        "strategy_version": "research-v1",
        "side": side,
        "candle_timestamp": ts,
        "observed_at": observed or ts + 120,
        "bid": 1.1000,
        "ask": 1.1001,
        "spread_price": 0.0001,
        "pip_size": 0.0001,
        "decision_context": {"candle": candle},
    }


def test_valid_observation_is_accepted_with_measured_lag():
    result = audit_observation_rows([observation()], now_timestamp=1_800_000_300)
    assert result["accepted_count"] == 1
    assert result["rows"][0]["observation_lag_seconds"] == 120
    assert result["orders_submitted"] is False


@pytest.mark.parametrize("candle,reason", [
    ({"timestamp": 1_800_000_000, "open": 1.1, "high": 1.0,
      "low": 1.09, "close": 1.1}, "inconsistent_ohlc"),
    ({"timestamp": 1_800_000_001, "open": 1.1, "high": 1.11,
      "low": 1.09, "close": 1.1}, "candle_timestamp_mismatch"),
    ({"timestamp": 1_800_000_000, "open": 1.1, "high": 1.11,
      "low": 1.09}, "invalid_ohlc_values"),
])
def test_invalid_candle_is_excluded_with_reason(candle, reason):
    result = audit_observation_rows([observation(candle=candle)])
    assert result["accepted_count"] == 0
    assert result["excluded_by_reason"][reason] == 1


def test_stale_future_and_invalid_quotes_are_flagged():
    stale = observation(observed=1_800_000_400)
    future = observation(ts=1_800_000_000, observed=1_799_999_990)
    bad_quote = observation()
    bad_quote["ask"] = bad_quote["bid"]
    result = audit_observation_rows(
        [stale, future, bad_quote],
        now_timestamp=1_800_000_500,
        max_observation_lag_seconds=300,
    )
    assert result["excluded_by_reason"]["stale_observation"] == 1
    assert result["excluded_by_reason"]["observation_precedes_candle"] == 1
    assert result["excluded_by_reason"]["invalid_bid_ask"] == 1


def test_missing_candle_context_is_not_silently_backtested():
    row = observation()
    row["decision_context"] = {"spread_pips": 1.0}
    result = audit_observation_rows([row])
    assert result["excluded_by_reason"]["missing_candle_ohlc"] == 1


def test_gap_audit_uses_distinct_timestamps_and_never_fills_gaps():
    rows = [
        observation(ts=1_800_000_000),
        observation(ts=1_800_000_000, side="SELL"),
        observation(ts=1_800_000_060),
        observation(ts=1_800_000_240),
    ]
    result = audit_timestamp_gaps(rows)
    pair = result["symbols"]["EURUSD"]
    assert pair["distinct_timestamps"] == 3
    assert pair["exact_expected_intervals"] == 1
    assert pair["missing_interval_gaps"] == 1
    assert pair["largest_gap_seconds"] == 180


def test_invalid_configuration_is_rejected():
    with pytest.raises(ValueError):
        audit_observation_rows([], max_observation_lag_seconds=0)
    with pytest.raises(ValueError):
        audit_timestamp_gaps([], expected_interval_seconds=0)
