import pytest
from ctrader_auth import CTraderAuthError
from research_history import fetch_demo_research_history, split_contiguous_segments


def candle(ts):
    return {"timestamp": ts, "open": 1.1, "high": 1.2,
            "low": 1.0, "close": 1.15, "complete": True}


def page(symbol, rows, has_more=True):
    return {symbol: {
        "mode": "DEMO", "read_only": True, "orders_submitted": False,
        "candles": rows, "has_more": has_more,
    }}


def test_segments_preserve_real_gaps_without_filling_them():
    rows = [candle(60), candle(120), candle(300), candle(360), candle(900)]
    segments = split_contiguous_segments(rows, period_seconds=60)
    assert [[row["timestamp"] for row in part] for part in segments] == [
        [60, 120], [300, 360], [900],
    ]


def test_segments_reject_duplicate_timestamps():
    import pytest
    with pytest.raises(ValueError):
        split_contiguous_segments([candle(60), candle(60)], period_seconds=60)


def test_history_pager_batches_pairs_with_independent_cursors_and_deduplicates():
    calls = []

    def fetcher(**kwargs):
        calls.append(kwargs)
        output = {}
        for symbol in kwargs["symbols"]:
            cursor = kwargs["to_timestamp_ms"][symbol]
            if symbol == "EURUSD" and len(calls) == 1:
                output.update(page(symbol, [candle(600), candle(660), candle(720)]))
            elif symbol == "EURUSD" and len(calls) == 2:
                output.update(page(symbol, [candle(480), candle(540), candle(600)], False))
            elif symbol == "GBPUSD" and len(calls) == 1:
                output.update(page(symbol, [candle(1200), candle(1260), candle(1320)]))
            elif symbol == "GBPUSD" and len(calls) == 2:
                output.update(page(symbol, [candle(1080), candle(1140), candle(1200)], False))
            else:
                output.update(page(symbol, [], False))
        return output

    result = fetch_demo_research_history(
        client_id="id", client_secret="secret", access_token="token",
        account_id=123, symbols=["EURUSD", "GBPUSD"], period="M1",
        count=200, pages=3, end_timestamp_ms=9999999, fetch_page=fetcher,
    )
    eur = result["history"]["EURUSD"]
    gbp = result["history"]["GBPUSD"]
    assert len(calls) == 3
    assert calls[1]["to_timestamp_ms"]["EURUSD"] == 599999
    assert calls[1]["to_timestamp_ms"]["GBPUSD"] == 1199999
    assert calls[2]["to_timestamp_ms"]["EURUSD"] == 479999
    assert calls[2]["to_timestamp_ms"]["GBPUSD"] == 1079999
    assert [row["timestamp"] for row in eur["candles"]] == [480, 540, 600, 660, 720]
    assert eur["pages_fetched"] == 2 and gbp["pages_fetched"] == 2
    assert result["orders_submitted"] is False


def test_history_pager_rejects_non_demo_or_order_capable_result():
    import pytest

    def fetcher(**kwargs):
        return {"EURUSD": {
            "mode": "LIVE", "read_only": False, "orders_submitted": True,
            "candles": [],
        }}

    with pytest.raises(CTraderAuthError):
        fetch_demo_research_history(
            client_id="id", client_secret="secret", access_token="token",
            account_id=123, symbols=["EURUSD"], count=200, pages=1,
            end_timestamp_ms=999999, fetch_page=fetcher,
        )


def test_history_preserves_verified_symbol_id_and_price_digits_for_tick_research():
    def fetcher(**kwargs):
        return {"EURUSD": {
            "mode": "DEMO", "read_only": True, "orders_submitted": False,
            "symbol_id": 321, "digits": 5,
            "candles": [candle(60), candle(120)], "has_more": False,
        }}

    result = fetch_demo_research_history(
        client_id="id", client_secret="secret", access_token="token",
        account_id=123, symbols=["EURUSD"], period="M1",
        count=200, pages=1, end_timestamp_ms=9999999, fetch_page=fetcher,
    )
    item = result["history"]["EURUSD"]
    assert item["symbol_id"] == 321
    assert item["digits"] == 5


def test_history_pager_continues_after_499_of_500_bars_even_when_has_more_false():
    calls = []
    first = [candle(100020 - i * 60) for i in range(499)]
    second = [candle(70020 - i * 60) for i in range(499)]

    def fetcher(**kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            return page("EURUSD", first, has_more=False)
        if len(calls) == 2:
            return page("EURUSD", second, has_more=False)
        return page("EURUSD", [], has_more=False)

    result = fetch_demo_research_history(
        client_id="id", client_secret="secret", access_token="token",
        account_id=123, symbols=["EURUSD"], period="M1", count=500,
        pages=4, end_timestamp_ms=999999999, fetch_page=fetcher,
    )
    item = result["history"]["EURUSD"]
    assert len(calls) == 3
    assert item["pages_fetched"] == 2
    assert item["candle_count"] == 998
    assert result["orders_submitted"] is False


def test_history_pager_invokes_safe_checkpoint_after_each_successful_page():
    checkpoints = []

    calls = []

    def fetcher(**kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            return page("EURUSD", [candle(600), candle(660)], has_more=False)
        return page("EURUSD", [], has_more=False)

    fetch_demo_research_history(
        client_id="id", client_secret="secret", access_token="token",
        account_id=123, symbols=["EURUSD"], period="M1",
        count=200, pages=2, end_timestamp_ms=9999999, fetch_page=fetcher,
        page_checkpoint=lambda symbol, page_number, cursor: checkpoints.append(
            (symbol, page_number, cursor)
        ),
    )
    assert len(calls) == 2
    assert checkpoints == [("EURUSD", 1, 599999)]


def test_history_resume_uses_durable_cursor_and_deduplicated_candles():
    calls = []
    def fetcher(**kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            return page("EURUSD", [candle(480), candle(540), candle(600)], has_more=False)
        return page("EURUSD", [], has_more=False)

    persisted = []
    result = fetch_demo_research_history(
        client_id="id", client_secret="secret", access_token="token",
        account_id=123, symbols=["EURUSD"], period="M1", count=200,
        pages=4, end_timestamp_ms=9999999, fetch_page=fetcher,
        resume_state={"EURUSD": {
            "pages_fetched": 1, "cursor": 599999,
            "candles": [candle(600), candle(660), candle(720)],
            "metadata": {}, "complete": False,
        }},
        page_persist=lambda *args, **kwargs: persisted.append((args, kwargs)),
    )
    assert calls[0]["to_timestamp_ms"]["EURUSD"] == 599999
    assert [x["timestamp"] for x in result["history"]["EURUSD"]["candles"]] == [
        480, 540, 600, 660, 720,
    ]
    assert result["history"]["EURUSD"]["pages_fetched"] == 2
    assert len(persisted) == 2
    assert persisted[-1][1]["complete"] is True



def test_history_reports_duplicates_invalid_bars_and_missing_coverage():
    def fetcher(**kwargs):
        incomplete = candle(180)
        incomplete["complete"] = False
        invalid = candle(300)
        invalid["high"] = 0.9
        return page("EURUSD", [candle(60), candle(120), candle(120), incomplete, candle(240), invalid])

    result = fetch_demo_research_history(
        client_id="id", client_secret="secret", access_token="token",
        account_id=123, symbols=["EURUSD"], period="M1", count=200, pages=1,
        end_timestamp_ms=9999999, fetch_page=fetcher,
    )
    item = result["history"]["EURUSD"]
    assert item["observed_bar_count"] == 3
    assert item["expected_bar_count"] == 4
    assert item["missing_bar_count"] == 1
    assert item["coverage_ratio"] == 0.75
    assert item["data_quality"]["received_candle_observations"] == 6
    assert item["data_quality"]["duplicate_timestamp_observations"] == 1
    assert item["data_quality"]["incomplete_candle_count"] == 1
    assert item["data_quality"]["invalid_ohlc_count"] == 1
    assert result["research_only"] is True
    assert result["execution_enabled"] is False
    assert result["orders_submitted"] is False


def test_history_counts_timestamp_alignment_violations_without_fabricating_bars():
    result = fetch_demo_research_history(
        client_id="id", client_secret="secret", access_token="token",
        account_id=123, symbols=["EURUSD"], period="M1", count=200, pages=1,
        end_timestamp_ms=9999999,
        fetch_page=lambda **kwargs: page("EURUSD", [candle(61), candle(121)]),
    )
    item = result["history"]["EURUSD"]
    assert item["observed_bar_count"] == 0
    assert item["data_quality"]["timestamp_alignment_violation_count"] == 2
    assert item["errors"] == ["page contained no valid complete OHLC candles"]



def _cached_history_state(symbol_id=11):
    candles = [
        {
            "timestamp": 900 * index,
            "open": 1.1, "high": 1.101, "low": 1.099, "close": 1.1,
            "complete": True,
        }
        for index in range(1, 201)
    ]
    return {
        "EURUSD": {
            "pages_fetched": 1,
            "cursor": candles[0]["timestamp"] * 1000 - 1,
            "candles": candles,
            "metadata": {"symbol_id": symbol_id, "digits": 5},
            "complete": True,
        }
    }


def test_shared_cache_refresh_requests_only_bars_after_cached_latest_timestamp():
    from research_history import refresh_cached_demo_history

    state = _cached_history_state()
    latest = state["EURUSD"]["candles"][-1]["timestamp"]
    calls = []
    persisted = []

    def fetch_page(**kwargs):
        calls.append(kwargs)
        return {
            "EURUSD": {
                "mode": "DEMO", "account_id": 123,
                "read_only": True, "orders_submitted": False,
                "symbol_id": 11, "digits": 5,
                "candles": [
                    {
                        "timestamp": latest + 900,
                        "open": 1.1, "high": 1.102, "low": 1.099, "close": 1.101,
                        "complete": True,
                    },
                    {
                        "timestamp": latest + 1800,
                        "open": 1.101, "high": 1.103, "low": 1.100, "close": 1.102,
                        "complete": True,
                    },
                ],
            }
        }

    refreshed = refresh_cached_demo_history(
        client_id="id", client_secret="secret", access_token="token",
        account_id=123, symbols=["EURUSD"], resume_state=state,
        period="M15", count=200, pages=1,
        end_timestamp_ms=(latest + 3600) * 1000,
        fetch_page=fetch_page,
        page_persist=lambda *args, **kwargs: persisted.append((args, kwargs)),
    )

    assert calls[0]["from_timestamp_ms"] == {"EURUSD": (latest + 900) * 1000}
    assert calls[0]["to_timestamp_ms"] == (latest + 3600) * 1000
    assert len(refreshed["EURUSD"]["candles"]) == 200
    assert refreshed["EURUSD"]["candles"][-1]["timestamp"] == latest + 1800
    assert refreshed["EURUSD"]["metadata"]["_cache_refresh_status"] == "updated_with_new_closed_bars"
    assert len(persisted) == 1


def test_shared_cache_refresh_marks_no_new_bars_without_requesting_old_history():
    from research_history import refresh_cached_demo_history

    state = _cached_history_state()
    latest = state["EURUSD"]["candles"][-1]["timestamp"]
    calls = []
    persisted = []

    refreshed = refresh_cached_demo_history(
        client_id="id", client_secret="secret", access_token="token",
        account_id=123, symbols=["EURUSD"], resume_state=state,
        period="M15", count=200, pages=1,
        end_timestamp_ms=(latest + 900) * 1000,
        fetch_page=lambda **kwargs: calls.append(kwargs) or {},
        page_persist=lambda *args, **kwargs: persisted.append((args, kwargs)),
    )

    assert calls == []
    assert refreshed["EURUSD"]["metadata"]["_cache_refresh_status"] == "no_new_closed_bars"
    assert len(persisted) == 1


def test_shared_cache_refresh_rejects_account_or_symbol_metadata_change():
    from research_history import refresh_cached_demo_history

    state = _cached_history_state()
    latest = state["EURUSD"]["candles"][-1]["timestamp"]

    def wrong_account(**kwargs):
        return {
            "EURUSD": {
                "mode": "DEMO", "account_id": 999,
                "read_only": True, "orders_submitted": False,
                "symbol_id": 11, "digits": 5, "candles": [],
            }
        }

    with pytest.raises(CTraderAuthError, match="same DEMO read-only account"):
        refresh_cached_demo_history(
            client_id="id", client_secret="secret", access_token="token",
            account_id=123, symbols=["EURUSD"], resume_state=state,
            period="M15", count=200, pages=1,
            end_timestamp_ms=(latest + 3600) * 1000,
            fetch_page=wrong_account,
        )



def test_shared_cache_refresh_rejects_duplicate_or_invalid_cached_candles():
    from research_history import refresh_cached_demo_history

    state = _cached_history_state()
    state["EURUSD"]["candles"][-1]["high"] = 0.5
    with pytest.raises(ValueError, match="inconsistent shared candle OHLC"):
        refresh_cached_demo_history(
            client_id="id", client_secret="secret", access_token="token",
            account_id=123, symbols=["EURUSD"], resume_state=state,
            period="M15", count=200, pages=1,
            end_timestamp_ms=999_999_999_999,
            fetch_page=lambda **kwargs: {},
        )

    state = _cached_history_state()
    state["EURUSD"]["candles"][-1]["timestamp"] = state["EURUSD"]["candles"][-2]["timestamp"]
    with pytest.raises(ValueError, match="duplicate shared candle timestamps"):
        refresh_cached_demo_history(
            client_id="id", client_secret="secret", access_token="token",
            account_id=123, symbols=["EURUSD"], resume_state=state,
            period="M15", count=200, pages=1,
            end_timestamp_ms=999_999_999_999,
            fetch_page=lambda **kwargs: {},
        )
