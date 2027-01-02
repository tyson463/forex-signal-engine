from types import SimpleNamespace

import pytest

from ctrader_tick_data import (
    MAX_TICK_WINDOW_MS, build_tick_request, decode_tick_series,
    next_tick_page_to_timestamp, pair_bid_ask_ticks, summarize_bid_ask_tick_maps,
)


def test_tick_request_rejects_invalid_scope_and_windows():
    with pytest.raises(ValueError):
        build_tick_request(0, 1, "BID", 1000, 2000)
    with pytest.raises(ValueError):
        build_tick_request(123, 1, "MID", 1000, 2000)
    with pytest.raises(ValueError):
        build_tick_request(123, 1, "BID", 2000, 1000)
    with pytest.raises(ValueError):
        build_tick_request(123, 1, "ASK", 0, MAX_TICK_WINDOW_MS + 1)


def test_tick_decoder_accumulates_signed_newest_first_timestamp_deltas():
    decoded = decode_tick_series([
        SimpleNamespace(timestamp=1_800_000_000_200, tick=110020),
        SimpleNamespace(timestamp=-100, tick=110010),
        SimpleNamespace(timestamp=-100, tick=110000),
    ], digits=5)
    assert decoded == [
        {"timestamp_ms": 1_800_000_000_000, "price": 1.1, "raw_tick": 110000},
        {"timestamp_ms": 1_800_000_000_100, "price": 1.1001, "raw_tick": 110010},
        {"timestamp_ms": 1_800_000_000_200, "price": 1.1002, "raw_tick": 110020},
    ]


def test_tick_decoder_rejects_bad_precision():
    with pytest.raises(ValueError):
        decode_tick_series([], digits=-1)


def test_bid_ask_pairing_uses_only_recent_prior_opposite_quote():
    bids = [
        {"timestamp_ms": 1000, "price": 1.1000},
        {"timestamp_ms": 3000, "price": 1.1001},
    ]
    asks = [
        {"timestamp_ms": 950, "price": 1.1002},
        {"timestamp_ms": 2900, "price": 1.1003},
    ]
    rows = pair_bid_ask_ticks(bids, asks, digits=5, pip_size=0.0001, max_quote_age_ms=200)
    assert [row["timestamp_ms"] for row in rows] == [1000, 3000]
    assert rows[0]["spread_pips"] == pytest.approx(2.0)
    assert rows[1]["quote_age_ms"] == 100


def test_bid_ask_pairing_rejects_crossed_or_stale_quotes():
    bids = [{"timestamp_ms": 1000, "price": 1.1003}]
    asks = [{"timestamp_ms": 1000, "price": 1.1002}, {"timestamp_ms": 5000, "price": 1.1004}]
    assert pair_bid_ask_ticks(bids, asks, digits=5, pip_size=0.0001, max_quote_age_ms=100) == []



def test_tick_pagination_uses_oldest_timestamp_as_inclusive_cursor():
    page = [{"timestamp_ms": 900}, {"timestamp_ms": 1000}, {"timestamp_ms": 1100}]
    assert next_tick_page_to_timestamp(1200, page, has_more=True) == 900
    assert next_tick_page_to_timestamp(1200, page, has_more=False) is None


def test_tick_pagination_rejects_empty_or_nonprogressing_page():
    with pytest.raises(ValueError):
        next_tick_page_to_timestamp(1200, [], has_more=True)
    with pytest.raises(ValueError):
        next_tick_page_to_timestamp(1000, [{"timestamp_ms": 1000}], has_more=True)


def test_spread_distribution_reports_empirical_tail_costs_by_utc_hour():
    from ctrader_tick_data import summarize_spread_distribution
    rows = [
        {"timestamp_ms": 0, "spread_pips": 1.0},
        {"timestamp_ms": 1, "spread_pips": 2.0},
        {"timestamp_ms": 3_600_000, "spread_pips": 5.0},
        {"timestamp_ms": 7_200_000, "spread_pips": 99.0},
        {"timestamp_ms": 10, "spread_pips": float("nan")},
    ]
    result = summarize_spread_distribution(rows)
    assert result["overall"] == {
        "sample_count": 4, "p50": 2.0, "p90": 99.0, "p95": 99.0, "max": 99.0
    }
    assert result["by_utc_hour"]["0"]["sample_count"] == 2
    assert result["by_utc_hour"]["1"]["p50"] == 5.0


def test_spread_distribution_empty_data_is_explicit():
    from ctrader_tick_data import summarize_spread_distribution
    assert summarize_spread_distribution([])["overall"]["sample_count"] == 0


def test_tick_request_builds_official_bid_and_ask_protobuf_messages():
    bid = build_tick_request(123, 456, "BID", 1_800_000_000_000, 1_800_000_001_000)
    ask = build_tick_request(123, 456, "ASK", 1_800_000_000_000, 1_800_000_001_000)
    assert bid.ctidTraderAccountId == 123
    assert ask.ctidTraderAccountId == 123
    assert bid.symbolId == ask.symbolId == 456
    assert bid.type != ask.type
    assert bid.fromTimestamp == ask.fromTimestamp == 1_800_000_000_000
    assert bid.toTimestamp == ask.toTimestamp == 1_800_000_001_000




def test_tick_prices_are_absolute_while_only_timestamps_are_delta_encoded():
    decoded = decode_tick_series([
        SimpleNamespace(timestamp=1_800_000_000_200, tick=110020),
        SimpleNamespace(timestamp=-100, tick=110010),
    ], digits=5)
    assert decoded == [
        {"timestamp_ms": 1_800_000_000_100, "price": 1.1001, "raw_tick": 110010},
        {"timestamp_ms": 1_800_000_000_200, "price": 1.1002, "raw_tick": 110020},
    ]



def test_streaming_spread_summary_matches_materialized_pairing_exactly():
    from ctrader_tick_data import (
        pair_bid_ask_ticks, summarize_spread_distribution,
        summarize_bid_ask_tick_maps,
    )
    bids = {
        1000: 1.1000, 2000: 1.1001, 4000: 1.1000,
        7000: 1.1004, 9000: 1.1003,
    }
    asks = {
        950: 1.1002, 2100: 1.1003, 4050: 1.1002,
        7100: 1.1005, 12000: 1.1006,
    }
    legacy = pair_bid_ask_ticks(
        [{"timestamp_ms": ts, "price": price} for ts, price in bids.items()],
        [{"timestamp_ms": ts, "price": price} for ts, price in asks.items()],
        digits=5, pip_size=0.0001, max_quote_age_ms=1000,
    )
    expected = summarize_spread_distribution(legacy)
    actual = summarize_bid_ask_tick_maps(
        bids, asks, pip_size=0.0001, max_quote_age_ms=1000,
    )
    assert {key: actual[key] for key in expected} == expected
    assert actual["data_quality"]["quote_event_count"] == 10
    assert actual["data_quality"]["positive_spread_quote_count"] == actual["overall"]["sample_count"]


def test_streaming_spread_summary_handles_missing_opposite_side_and_crossed_quotes():
    from ctrader_tick_data import summarize_bid_ask_tick_maps
    empty = summarize_bid_ask_tick_maps(
        {1000: 1.1}, {}, pip_size=0.0001,
    )
    assert empty["overall"]["sample_count"] == 0
    crossed = summarize_bid_ask_tick_maps(
        {1000: 1.1003}, {1000: 1.1002}, pip_size=0.0001,
    )
    assert crossed["overall"]["sample_count"] == 0



def test_split_tick_windows_covers_range_without_gaps_or_oversized_windows():
    from ctrader_tick_data import split_tick_windows
    day_ms = 24 * 60 * 60 * 1000
    windows = split_tick_windows(1000, 1000 + 7 * day_ms + 123, day_ms)
    assert len(windows) == 8
    assert windows[0][0] == 1000
    assert windows[-1][1] == 1000 + 7 * day_ms + 123
    assert all(left[1] == right[0] for left, right in zip(windows, windows[1:]))
    assert all(0 < end - start <= day_ms for start, end in windows)


def test_split_tick_windows_rejects_invalid_or_overlong_window_size():
    from ctrader_tick_data import MAX_TICK_WINDOW_MS, split_tick_windows
    import pytest
    with pytest.raises(ValueError):
        split_tick_windows(1000, 2000, 0)
    with pytest.raises(ValueError):
        split_tick_windows(1000, 2000, MAX_TICK_WINDOW_MS + 1)



def test_tick_decoder_keeps_newest_tick_when_timestamps_share_a_millisecond():
    decoded = decode_tick_series([
        SimpleNamespace(timestamp=1_800_000_000_200, tick=110020),
        SimpleNamespace(timestamp=0, tick=110010),
        SimpleNamespace(timestamp=-100, tick=110000),
    ], digits=5)
    assert decoded == [
        {"timestamp_ms": 1_800_000_000_100, "price": 1.1, "raw_tick": 110000},
        {"timestamp_ms": 1_800_000_000_200, "price": 1.1002, "raw_tick": 110020},
    ]



def test_historical_cost_percentiles_exclude_zero_width_quotes():
    from ctrader_tick_data import summarize_bid_ask_tick_maps

    result = summarize_bid_ask_tick_maps(
        {1000: 1.1000, 2000: 1.1000, 3000: 1.1000, 4000: 1.1000},
        {1000: 1.1000, 2000: 1.1000, 3000: 1.1001, 4000: 1.1002},
        pip_size=0.0001,
        max_quote_age_ms=1000,
    )
    assert result["zero_spread_count"] == 2
    assert result["overall"]["sample_count"] == 2
    assert result["overall"]["p90"] == pytest.approx(2.0)
    assert result["method"] == "nearest_rank_empirical_positive_spreads"


def test_all_zero_width_quotes_do_not_become_a_zero_cost_estimate():
    from ctrader_tick_data import summarize_bid_ask_tick_maps

    result = summarize_bid_ask_tick_maps(
        {1000: 1.1000, 2000: 1.1000},
        {1000: 1.1000, 2000: 1.1000},
        pip_size=0.0001,
    )
    assert result["zero_spread_count"] == 2
    assert result["overall"]["sample_count"] == 0
    assert result["overall"]["p90"] is None


def test_materialized_spread_summary_also_excludes_zero_width_quotes():
    from ctrader_tick_data import summarize_spread_distribution

    result = summarize_spread_distribution([
        {"timestamp_ms": 1000, "spread_pips": 0.0},
        {"timestamp_ms": 2000, "spread_pips": 1.0},
        {"timestamp_ms": 3000, "spread_pips": 0.0},
        {"timestamp_ms": 4000, "spread_pips": 2.0},
    ])
    assert result["zero_spread_count"] == 2
    assert result["overall"]["sample_count"] == 2
    assert result["overall"]["p90"] == pytest.approx(2.0)



def test_streaming_spread_summary_counts_stale_crossed_zero_and_valid_quotes():
    result = summarize_bid_ask_tick_maps(
        {1000: 1.1003, 2000: 1.1000, 5000: 1.1000, 6000: 1.1000},
        {1000: 1.1002, 2000: 1.1000, 5000: 1.1002},
        pip_size=0.0001, max_quote_age_ms=100,
    )
    quality = result["data_quality"]
    assert quality["quote_event_count"] == 4
    assert quality["aligned_quote_event_count"] == 3
    assert quality["crossed_quote_event_count"] == 1
    assert quality["stale_or_unmatched_event_count"] == 1
    assert quality["positive_spread_quote_count"] == 1
    assert result["zero_spread_count"] == 1


def test_streaming_spread_summary_counts_event_before_first_opposite_quote():
    result = summarize_bid_ask_tick_maps(
        {1000: 1.1, 2000: 1.1}, {2000: 1.1002},
        pip_size=0.0001, max_quote_age_ms=100,
    )
    assert result["data_quality"]["quote_event_count"] == 2
    assert result["data_quality"]["stale_or_unmatched_event_count"] == 1
    assert result["data_quality"]["positive_spread_quote_count"] == 1


def test_historical_spread_estimators_exclude_impossible_major_fx_outliers():
    from ctrader_tick_data import summarize_spread_distribution

    bids = {1000: 1.1000, 2000: 1.1000}
    asks = {1000: 2.37583, 2000: 1.1002}
    streaming = summarize_bid_ask_tick_maps(
        bids, asks, pip_size=0.0001, max_quote_age_ms=100,
    )
    assert streaming["overall"]["sample_count"] == 1
    assert streaming["overall"]["p90"] == pytest.approx(2.0)
    assert streaming["data_quality"]["implausible_spread_quote_count"] == 1

    materialized = summarize_spread_distribution([
        {"timestamp_ms": 1000, "spread_pips": 12758.3},
        {"timestamp_ms": 2000, "spread_pips": 2.0},
    ])
    assert materialized["overall"]["sample_count"] == 1
    assert materialized["overall"]["p90"] == pytest.approx(2.0)
