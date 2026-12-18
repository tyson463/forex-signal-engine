import pytest

from m1_candle_builder import M1BidCandleBuilder


def test_emits_only_after_next_minute_tick_and_uses_bid_ohlc():
    builder = M1BidCandleBuilder()
    assert builder.update("EURUSD", timestamp_ms=120_010, bid=1.1000) is None
    assert builder.update("EURUSD", timestamp_ms=130_000, bid=1.1010) is None
    assert builder.update("EURUSD", timestamp_ms=159_999, bid=1.0990) is None

    candle = builder.update("EURUSD", timestamp_ms=180_000, bid=1.1020)
    assert candle == {
        "timestamp": 120,
        "open": 1.1000,
        "high": 1.1010,
        "low": 1.0990,
        "close": 1.0990,
        "complete": True,
        "source": "ctrader_spot_bid",
    }


def test_symbols_are_aggregated_independently():
    builder = M1BidCandleBuilder()
    builder.update("EURUSD", timestamp_ms=60_000, bid=1.1)
    builder.update("GBPUSD", timestamp_ms=60_000, bid=1.2)
    assert builder.update("EURUSD", timestamp_ms=120_000, bid=1.11)["close"] == 1.1
    assert builder.update("GBPUSD", timestamp_ms=120_000, bid=1.21)["close"] == 1.2


def test_out_of_order_ticks_are_ignored_and_gaps_are_not_filled():
    builder = M1BidCandleBuilder()
    builder.update("USDJPY", timestamp_ms=60_000, bid=150.0)
    # This tick belongs to the previous minute and must not alter the candle.
    builder.update("USDJPY", timestamp_ms=59_000, bid=149.0)
    candle = builder.update("USDJPY", timestamp_ms=240_000, bid=151.0)
    assert candle["high"] == 150.0
    assert candle["low"] == 150.0
    assert candle["close"] == 150.0
    assert candle["timestamp"] == 60


def test_out_of_order_tick_inside_same_minute_cannot_rewrite_close():
    builder = M1BidCandleBuilder()
    builder.update("EURUSD", timestamp_ms=60_000, bid=1.1000)
    builder.update("EURUSD", timestamp_ms=80_000, bid=1.1010)
    # Older tick, but still inside the same minute: must be ignored entirely.
    builder.update("EURUSD", timestamp_ms=70_000, bid=1.0900)
    candle = builder.update("EURUSD", timestamp_ms=120_000, bid=1.1020)
    assert candle["open"] == 1.1000
    assert candle["high"] == 1.1010
    assert candle["low"] == 1.1000
    assert candle["close"] == 1.1010


def test_invalid_ticks_rejected_and_reset_is_symbol_scoped():
    builder = M1BidCandleBuilder()
    with pytest.raises(ValueError):
        builder.update("EURUSD", timestamp_ms=0, bid=1.1)
    with pytest.raises(ValueError):
        builder.update("EURUSD", timestamp_ms=60_000, bid=float("nan"))

    builder.update("EURUSD", timestamp_ms=60_000, bid=1.1)
    builder.update("GBPUSD", timestamp_ms=60_000, bid=1.2)
    builder.reset("EURUSD")
    assert builder.update("EURUSD", timestamp_ms=120_000, bid=1.11) is None
    assert builder.update("GBPUSD", timestamp_ms=120_000, bid=1.21)["close"] == 1.2
