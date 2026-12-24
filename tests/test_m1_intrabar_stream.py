from m1_intrabar_stream import M1IntrabarStream


def stream():
    return M1IntrabarStream({"EURUSD": 0.0001})


def test_aggregates_bid_ticks_into_utc_minute_candle():
    feed = stream()
    assert feed.on_spot_event(
        symbol="EURUSD", received_at=1201, event_timestamp=1201,
        bid=1.10000, ask=1.10010,
    ) is None
    assert feed.on_spot_event(
        symbol="EURUSD", received_at=1205, event_timestamp=1205,
        bid=1.10025, ask=1.10035,
    )["signal"] == "BUY"
    candle = feed.snapshot()["EURUSD"]["candle"]
    assert candle == {
        "timestamp": 1200, "open": 1.1, "high": 1.10025,
        "low": 1.1, "close": 1.10025,
        "ask_open": 1.1001, "ask_high": 1.10035,
        "ask_low": 1.1001, "ask_close": 1.10035,
        "complete": False,
    }


def test_falling_price_emits_sell_candidate():
    feed = stream()
    feed.on_spot_event(
        symbol="EURUSD", received_at=1201, event_timestamp=1201,
        bid=1.10000, ask=1.10010,
    )
    result = feed.on_spot_event(
        symbol="EURUSD", received_at=1205, event_timestamp=1205,
        bid=1.09975, ask=1.09985,
    )
    assert result["signal"] == "SELL"


def test_only_one_candidate_is_emitted_per_symbol_and_candle():
    feed = stream()
    feed.on_spot_event(
        symbol="EURUSD", received_at=1201, event_timestamp=1201,
        bid=1.10000, ask=1.10010,
    )
    first = feed.on_spot_event(
        symbol="EURUSD", received_at=1205, event_timestamp=1205,
        bid=1.10025, ask=1.10035,
    )
    second = feed.on_spot_event(
        symbol="EURUSD", received_at=1206, event_timestamp=1206,
        bid=1.10035, ask=1.10045,
    )
    assert first["signal"] == "BUY"
    assert second is None


def test_new_utc_minute_resets_candle_and_candidate_gate():
    feed = stream()
    feed.on_spot_event(
        symbol="EURUSD", received_at=1201, event_timestamp=1201,
        bid=1.10000, ask=1.10010,
    )
    feed.on_spot_event(
        symbol="EURUSD", received_at=1205, event_timestamp=1205,
        bid=1.10025, ask=1.10035,
    )
    next_minute = feed.on_spot_event(
        symbol="EURUSD", received_at=1261, event_timestamp=1261,
        bid=1.10030, ask=1.10040,
    )
    assert next_minute is None
    candle = feed.snapshot()["EURUSD"]["candle"]
    assert candle["timestamp"] == 1260
    assert candle["open"] == 1.10030


def test_out_of_order_old_minute_does_not_rewind_candle():
    feed = stream()
    feed.on_spot_event(
        symbol="EURUSD", received_at=1261, event_timestamp=1261,
        bid=1.10000, ask=1.10010,
    )
    feed.on_spot_event(
        symbol="EURUSD", received_at=1262, event_timestamp=1262,
        bid=1.10025, ask=1.10035,
    )
    assert feed.on_spot_event(
        symbol="EURUSD", received_at=1263, event_timestamp=1205,
        bid=1.09900, ask=1.09910,
    ) is None
    assert feed.snapshot()["EURUSD"]["candle"]["timestamp"] == 1260


def test_unknown_symbol_is_rejected():
    feed = stream()
    try:
        feed.on_spot_event(
            symbol="XAUUSD", received_at=1201, event_timestamp=1201,
            bid=1.0, ask=1.1,
        )
    except ValueError as exc:
        assert "universe" in str(exc)
    else:
        raise AssertionError("unknown symbols must be rejected")



def test_stream_persists_completed_bid_and_ask_candle_on_rollover():
    closed = []
    stream = M1IntrabarStream(
        pip_sizes={"EURUSD": 0.0001},
        on_candle_close=closed.append,
    )
    start = 1797703205
    stream.on_spot_event(
        symbol="EURUSD", received_at=start, event_timestamp=start,
        bid=1.1000, ask=1.1001,
    )
    stream.on_spot_event(
        symbol="EURUSD", received_at=start + 10, event_timestamp=start + 10,
        bid=1.1002, ask=1.1003,
    )
    # An ask-only update at the next minute must still close the previous bar.
    stream.on_spot_event(
        symbol="EURUSD", received_at=start + 60, event_timestamp=start + 60,
        ask=1.1004,
    )

    assert len(closed) == 1
    candle = closed[0]
    assert candle["symbol"] == "EURUSD"
    assert candle["timestamp"] == int(start // 60) * 60
    assert candle["complete"] is True
    assert candle["open"] == 1.1000
    assert candle["high"] == 1.1002
    assert candle["low"] == 1.1000
    assert candle["close"] == 1.1002
    assert candle["ask_open"] == 1.1001
    assert candle["ask_high"] == 1.1003
    assert candle["ask_low"] == 1.1001
    assert candle["ask_close"] == 1.1003

    stream.on_spot_event(
        symbol="EURUSD", received_at=start + 61, event_timestamp=start + 61,
        bid=1.1005,
    )
    next_candle = stream.snapshot()["EURUSD"]["candle"]
    assert next_candle["timestamp"] == int((start + 60) // 60) * 60
    assert next_candle["ask_open"] == 1.1004



def test_stream_discards_partial_candle_after_missing_minute_gap():
    closed = []
    stream = M1IntrabarStream(
        pip_sizes={"EURUSD": 0.0001},
        on_candle_close=closed.append,
    )
    start = 1797703205
    stream.on_spot_event(
        symbol="EURUSD", received_at=start, event_timestamp=start,
        bid=1.1, ask=1.1001,
    )
    # The next observation skips a full minute; the earlier candle is partial.
    stream.on_spot_event(
        symbol="EURUSD", received_at=start + 120, event_timestamp=start + 120,
        bid=1.1005, ask=1.1006,
    )
    assert closed == []
    current = stream.snapshot()["EURUSD"]["candle"]
    assert current["timestamp"] == int((start + 120) // 60) * 60
    assert current["open"] == 1.1005
