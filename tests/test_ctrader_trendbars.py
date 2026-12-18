from types import SimpleNamespace

import pytest

from ctrader_auth import CTraderAuthError
from ctrader_trendbars import build_trendbars_request, decode_trendbars


def test_trendbar_request_is_bounded_and_account_scoped():
    request = build_trendbars_request(
        49889986, 1, "H1", count=200, to_timestamp_ms=1_800_000_000_000
    )
    assert request.ctidTraderAccountId == 49889986
    assert request.symbolId == 1
    assert request.count == 200
    assert request.toTimestamp == 1_800_000_000_000
    assert request.fromTimestamp < request.toTimestamp


@pytest.mark.parametrize("args", [
    (0, 1, "H1"), (49889986, 0, "H1"),
    (49889986, 1, "M5"), (49889986, 1, "H1"),
])
def test_trendbar_request_rejects_invalid_scope_or_count(args):
    if args[-1] == "H1" and args[0] == 49889986 and args[1] == 1:
        with pytest.raises(CTraderAuthError):
            build_trendbars_request(*args, count=10)
    else:
        with pytest.raises(CTraderAuthError):
            build_trendbars_request(*args)


def test_decoder_converts_relative_ohlc_and_excludes_open_bar():
    now_ms = 1_800_000_000_000
    closed_start = (now_ms // 60000 - 120) // 60 * 60
    open_start = now_ms // 60000 - 30
    response = SimpleNamespace(trendbar=[
        SimpleNamespace(
            utcTimestampInMinutes=closed_start // 60,
            low=110000, deltaOpen=20, deltaClose=40, deltaHigh=60, volume=12,
        ),
        SimpleNamespace(
            utcTimestampInMinutes=open_start,
            low=110000, deltaOpen=20, deltaClose=40, deltaHigh=60, volume=8,
        ),
    ])

    candles = decode_trendbars(
        response, digits=5, period="H1", now_timestamp_ms=now_ms
    )

    assert len(candles) == 1
    assert candles[0] == {
        "timestamp": closed_start,
        "low": 1.1,
        "open": 1.1002,
        "close": 1.1004,
        "high": 1.1006,
        "volume": 12,
        "complete": True,
    }


def test_decoder_sorts_bars_and_rejects_invalid_precision():
    now_ms = 1_800_000_000_000
    base = now_ms // 60000 - 600
    rows = [
        SimpleNamespace(utcTimestampInMinutes=base + 60, low=110000,
                       deltaOpen=20, deltaClose=40, deltaHigh=60, volume=2),
        SimpleNamespace(utcTimestampInMinutes=base, low=110000,
                       deltaOpen=20, deltaClose=40, deltaHigh=60, volume=1),
    ]
    candles = decode_trendbars(
        SimpleNamespace(trendbar=rows), digits=5, period="M15",
        now_timestamp_ms=now_ms,
    )
    assert candles[0]["timestamp"] < candles[1]["timestamp"]

    with pytest.raises(CTraderAuthError):
        decode_trendbars(SimpleNamespace(trendbar=[]), digits=-1, period="H1")



def test_m1_trendbar_request_uses_one_minute_window():
    end_ms = 1_800_000_000_000
    request = build_trendbars_request(
        49889986, 1, "M1", count=200, to_timestamp_ms=end_ms
    )
    assert request.fromTimestamp == end_ms - 200 * 60 * 1000
    assert request.toTimestamp == end_ms


def test_m1_decoder_excludes_current_unfinished_minute():
    now_ms = 1_800_000_000_000
    closed_start = now_ms // 60000 - 2
    open_start = now_ms // 60000
    rows = [
        SimpleNamespace(utcTimestampInMinutes=closed_start, low=110000,
                       deltaOpen=20, deltaClose=40, deltaHigh=60, volume=2),
        SimpleNamespace(utcTimestampInMinutes=open_start, low=110000,
                       deltaOpen=20, deltaClose=40, deltaHigh=60, volume=1),
    ]
    candles = decode_trendbars(
        SimpleNamespace(trendbar=rows), digits=5, period="M1",
        now_timestamp_ms=now_ms,
    )
    assert len(candles) == 1
    assert candles[0]["timestamp"] == closed_start * 60
    assert candles[0]["complete"] is True
