import pytest

from market_context import assess_market_context


def _candles(count=110, *, step=0.0001, volatility=0.0002):
    rows = []
    price = 1.1000
    for index in range(count):
        open_price = price
        direction = 1 if index % 5 else -1
        close = open_price + direction * step
        high = max(open_price, close) + volatility
        low = min(open_price, close) - volatility
        rows.append({
            "timestamp": 1_800_000_000 + index * 60,
            "open": open_price, "high": high, "low": low,
            "close": close, "complete": True,
        })
        price = close
    return rows


def test_returns_research_only_market_context_and_no_execution():
    result = assess_market_context(_candles())
    assert result["status"] == "ASSESSED"
    assert result["research_only"] is True
    assert result["execution_enabled"] is False
    assert result["orders_submitted"] is False
    assert result["timeframe_alignment"] == "NOT_AVAILABLE"
    assert result["volatility"]["state"] in {"COMPRESSION", "NORMAL", "EXPANSION"}


def test_detects_and_reports_higher_timeframe_context():
    result = assess_market_context(
        _candles(110, step=0.0002),
        higher_timeframe_candles=_candles(70, step=0.0004),
    )
    assert result["higher_timeframe"]["state"] in {"TRENDING", "RANGE", "TRANSITION"}
    assert result["timeframe_alignment"] in {"ALIGNED", "OPPOSED", "MIXED_OR_UNCLEAR"}


def test_insufficient_history_is_rejected():
    with pytest.raises(ValueError, match="at least"):
        assess_market_context(_candles(60))


def test_incomplete_or_non_chronological_data_is_rejected():
    rows = _candles()
    rows[-1]["complete"] = False
    with pytest.raises(ValueError, match="completed"):
        assess_market_context(rows)
    rows[-1]["complete"] = True
    rows[-1]["timestamp"] = rows[-2]["timestamp"]
    with pytest.raises(ValueError, match="strictly increasing"):
        assess_market_context(rows)


def test_invalid_threshold_parameters_are_rejected():
    with pytest.raises(ValueError, match="volatility_lookback"):
        assess_market_context(_candles(), volatility_lookback=5)

def _monotonic(count=110, *, rising=True):
    rows = []
    price = 1.1000
    step = 0.0002 if rising else -0.0002
    for index in range(count):
        close = price + step
        rows.append({
            "timestamp": 1_800_000_000 + index * 60,
            "open": price,
            "high": max(price, close) + 0.0001,
            "low": min(price, close) - 0.0001,
            "close": close,
            "complete": True,
        })
        price = close
    return rows


def test_identifies_same_direction_higher_timeframe_alignment():
    result = assess_market_context(
        _monotonic(rising=True),
        higher_timeframe_candles=_monotonic(70, rising=True),
    )
    assert result["trend"]["state"] == "TRENDING"
    assert result["trend"]["direction"] == "UP"
    assert result["higher_timeframe"]["direction"] == "UP"
    assert result["timeframe_alignment"] == "ALIGNED"


def test_identifies_opposed_higher_timeframe_direction():
    result = assess_market_context(
        _monotonic(rising=True),
        higher_timeframe_candles=_monotonic(70, rising=False),
    )
    assert result["trend"]["direction"] == "UP"
    assert result["higher_timeframe"]["direction"] == "DOWN"
    assert result["timeframe_alignment"] == "OPPOSED"
