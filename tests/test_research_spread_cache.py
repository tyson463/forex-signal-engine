import pytest

from research_spread_cache import candle_history_fingerprint


def _history(rows=None):
    return {
        "candles": rows if rows is not None else [
            {"timestamp": 900, "open": 1.1, "high": 1.12, "low": 1.09, "close": 1.11, "complete": True},
            {"timestamp": 1800, "open": 1.11, "high": 1.13, "low": 1.10, "close": 1.12, "complete": True},
        ]
    }


def test_candle_history_fingerprint_is_deterministic_and_order_independent():
    first = _history()
    reversed_rows = _history(list(reversed(first["candles"])))
    assert candle_history_fingerprint(first) == candle_history_fingerprint(reversed_rows)


def test_candle_history_fingerprint_changes_when_any_price_changes():
    first = _history()
    changed = _history()
    changed["candles"][1]["close"] = 1.121
    assert candle_history_fingerprint(first) != candle_history_fingerprint(changed)


@pytest.mark.parametrize("rows", [
    [],
    [{"timestamp": 900, "open": 1.1, "high": 1.0, "low": 1.09, "close": 1.11}],
    [{"timestamp": True, "open": 1.1, "high": 1.12, "low": 1.09, "close": 1.11}],
    [
        {"timestamp": 900, "open": 1.1, "high": 1.12, "low": 1.09, "close": 1.11},
        {"timestamp": 900, "open": 1.1, "high": 1.12, "low": 1.09, "close": 1.11},
    ],
])
def test_candle_history_fingerprint_rejects_invalid_history(rows):
    with pytest.raises(ValueError):
        candle_history_fingerprint(_history(rows))
