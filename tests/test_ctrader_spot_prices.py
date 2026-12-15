from types import SimpleNamespace

from ctrader_spot_prices import _merge_spot_quote


def test_bid_and_ask_can_arrive_in_separate_spot_events():
    bid_event = SimpleNamespace(bid=110000)
    first = _merge_spot_quote(bid_event, 5)
    assert first == {"bid": 1.1}

    ask_event = SimpleNamespace(ask=110010)
    merged = _merge_spot_quote(ask_event, 5, first)

    assert merged == {
        "bid": 1.1,
        "ask": 1.1001,
        "spread": 0.0001,
    }


def test_partial_event_preserves_existing_other_side():
    previous = {"bid": 1.1, "ask": 1.1002, "spread": 0.0002}
    event = SimpleNamespace(bid=110005)

    merged = _merge_spot_quote(event, 5, previous)

    assert merged["bid"] == 1.10005
    assert merged["ask"] == 1.1002
    assert merged["spread"] == 0.00015


def test_invalid_merged_spread_is_rejected():
    previous = {"bid": 1.2}
    event = SimpleNamespace(ask=119990)

    assert _merge_spot_quote(event, 5, previous) is None


def test_bid_and_ask_freshness_are_tracked_independently():
    first = _merge_spot_quote(
        SimpleNamespace(bid=110000, timestamp=1000), 5,
    )
    merged = _merge_spot_quote(
        SimpleNamespace(ask=110010, timestamp=2000), 5, first,
    )
    assert merged["bid_timestamp"] == 1000
    assert merged["ask_timestamp"] == 2000
    assert merged["event_timestamp"] == 2000
