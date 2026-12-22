from historical_tick_collector import collect_historical_quote_ticks


def test_collector_pages_both_sides_and_deduplicates_inclusive_boundaries():
    calls = []
    def fetch(account, symbol, side, start, end):
        calls.append((side, start, end))
        if end == 3000:
            return {"ticks": [
                {"timestamp_ms": 2000, "price": 1.1},
                {"timestamp_ms": 3000, "price": 1.2},
            ], "has_more": True}
        return {"ticks": [
            {"timestamp_ms": 1000, "price": 1.0},
            {"timestamp_ms": 2000, "price": 1.1},
        ], "has_more": False}

    result = collect_historical_quote_ticks(
        fetch, account_id=123, symbol_id=9,
        from_timestamp_ms=1000, to_timestamp_ms=3000,
    )
    assert len(calls) == 4
    assert [x["timestamp_ms"] for x in result["BID"]] == [1000, 2000, 3000]
    assert [x["timestamp_ms"] for x in result["ASK"]] == [1000, 2000, 3000]


def test_collector_splits_ranges_into_seven_day_windows():
    from ctrader_tick_data import MAX_TICK_WINDOW_MS
    calls = []
    def fetch(account, symbol, side, start, end):
        calls.append((side, start, end))
        return {"ticks": [], "has_more": False}

    result = collect_historical_quote_ticks(
        fetch, account_id=1, symbol_id=2,
        from_timestamp_ms=1000,
        to_timestamp_ms=1000 + MAX_TICK_WINDOW_MS + 50,
    )
    assert len(calls) == 4
    assert calls[0][1:] == (1000, 1000 + MAX_TICK_WINDOW_MS)
    assert calls[2][1:] == (1000 + MAX_TICK_WINDOW_MS, 1000 + MAX_TICK_WINDOW_MS + 50)
    assert result == {"BID": [], "ASK": []}


def test_collector_fails_closed_on_page_limit_or_invalid_ticks():
    def endless(account, symbol, side, start, end):
        return {"ticks": [{"timestamp_ms": end - 1, "price": 1.0}], "has_more": True}
    import pytest
    with pytest.raises(ValueError, match="page safety"):
        collect_historical_quote_ticks(
            endless, account_id=1, symbol_id=2,
            from_timestamp_ms=1000, to_timestamp_ms=3000,
            max_pages_per_quote_window=2,
        )

    def invalid(account, symbol, side, start, end):
        return {"ticks": [{"timestamp_ms": end + 1, "price": 1.0}], "has_more": False}
    with pytest.raises(ValueError, match="outside"):
        collect_historical_quote_ticks(
            invalid, account_id=1, symbol_id=2,
            from_timestamp_ms=1000, to_timestamp_ms=3000,
        )
