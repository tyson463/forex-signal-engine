from ctrader_auth import CTraderAuthError
from research_history import fetch_demo_research_history, split_contiguous_segments


def candle(ts):
    return {
        "timestamp": ts, "open": 1.1, "high": 1.2,
        "low": 1.0, "close": 1.15, "complete": True,
    }


def page(symbol, rows):
    return {
        symbol: {
            "mode": "DEMO", "read_only": True, "orders_submitted": False,
            "candles": rows, "has_more": True,
        }
    }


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


def test_history_pager_moves_backwards_deduplicates_overlap_and_reports_gaps():
    calls = []
    responses = [
        page("EURUSD", [candle(600), candle(660), candle(720)]),
        page("EURUSD", [candle(480), candle(540), candle(600)]),
        page("EURUSD", [candle(300), candle(360)]),
    ]

    def fetcher(**kwargs):
        calls.append(kwargs)
        return responses[len(calls) - 1]

    result = fetch_demo_research_history(
        client_id="id", client_secret="secret", access_token="token",
        account_id=123, symbols=["EURUSD"], period="M1", count=200,
        pages=3, end_timestamp_ms=999999, fetch_page=fetcher,
    )
    item = result["history"]["EURUSD"]
    assert [row["timestamp"] for row in item["candles"]] == [
        300, 360, 480, 540, 600, 660, 720,
    ]
    assert item["candle_count"] == 7
    assert item["gap_count"] == 1
    assert item["segment_lengths"] == [2, 5]
    assert calls[1]["to_timestamp_ms"] == 599999
    assert calls[2]["to_timestamp_ms"] == 479999
    assert item["orders_submitted"] is False


def test_history_pager_keeps_symbol_cursors_independent():
    cursors = {}

    def fetcher(**kwargs):
        symbol = kwargs["symbols"][0]
        n = cursors.get(symbol, 0)
        cursors[symbol] = n + 1
        base = 1000 if symbol == "EURUSD" else 2000
        return page(symbol, [candle(base - n * 120), candle(base - n * 120 + 60)])

    result = fetch_demo_research_history(
        client_id="id", client_secret="secret", access_token="token",
        account_id=123, symbols=["EURUSD", "GBPUSD"], period="M1",
        count=200, pages=2, end_timestamp_ms=9999999, fetch_page=fetcher,
    )
    assert result["history"]["EURUSD"]["pages_fetched"] == 2
    assert result["history"]["GBPUSD"]["pages_fetched"] == 2
    assert result["history"]["EURUSD"]["candles"][0]["timestamp"] != result["history"]["GBPUSD"]["candles"][0]["timestamp"]


def test_history_pager_rejects_non_demo_or_order_capable_result():
    import pytest

    def fetcher(**kwargs):
        return {"EURUSD": {"mode": "LIVE", "read_only": False, "orders_submitted": True, "candles": []}}

    with pytest.raises(CTraderAuthError):
        fetch_demo_research_history(
            client_id="id", client_secret="secret", access_token="token",
            account_id=123, symbols=["EURUSD"], count=200, pages=1,
            end_timestamp_ms=999999, fetch_page=fetcher,
        )
