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


def test_spot_snapshot_waits_when_one_quote_side_is_stale():
    from ctrader_spot_prices import _quote_has_fresh_sides

    quote = {"bid_timestamp": 969, "ask_timestamp": 995}
    assert _quote_has_fresh_sides(quote, now_timestamp=1000, max_age_seconds=30) is False


def test_spot_snapshot_accepts_fresh_independent_quote_sides():
    from ctrader_spot_prices import _quote_has_fresh_sides

    quote = {"bid_timestamp": 980, "ask_timestamp": 995}
    assert _quote_has_fresh_sides(quote, now_timestamp=1000, max_age_seconds=30) is True


def test_spot_snapshot_rejects_future_timestamp():
    from ctrader_spot_prices import _quote_has_fresh_sides

    quote = {"bid_timestamp": 1001, "ask_timestamp": 995}
    assert _quote_has_fresh_sides(quote, now_timestamp=1000, max_age_seconds=30) is False


def test_spot_snapshot_normalises_millisecond_timestamps():
    from ctrader_spot_prices import _quote_has_fresh_sides

    quote = {"bid_timestamp": 999999980000, "ask_timestamp": 999999995000}
    assert _quote_has_fresh_sides(quote, now_timestamp=1000000000, max_age_seconds=30) is True

def test_spot_snapshot_default_freshness_matches_m1_strategy_limit():
    from ctrader_spot_prices import _quote_has_fresh_sides

    quote = {"bid_timestamp": 985, "ask_timestamp": 995}
    assert _quote_has_fresh_sides(quote, now_timestamp=1000) is False

    fresh_quote = {"bid_timestamp": 991, "ask_timestamp": 995}
    assert _quote_has_fresh_sides(fresh_quote, now_timestamp=1000) is True


def test_spot_snapshot_uses_receive_time_not_last_price_change_time():
    from ctrader_spot_prices import _quote_has_fresh_sides

    quote = {
        "bid_timestamp": 700,
        "ask_timestamp": 710,
        "bid_received_at": 999,
        "ask_received_at": 999.5,
    }
    assert _quote_has_fresh_sides(quote, now_timestamp=1000) is True


def test_spot_snapshot_rejects_old_received_snapshot_even_if_broker_time_is_new():
    from ctrader_spot_prices import _quote_has_fresh_sides

    quote = {
        "bid_timestamp": 999,
        "ask_timestamp": 999,
        "bid_received_at": 970,
        "ask_received_at": 970,
    }
    assert _quote_has_fresh_sides(quote, now_timestamp=1000) is False


def test_spot_merge_tracks_local_receive_time_per_side():
    bid = _merge_spot_quote(
        SimpleNamespace(bid=110000, timestamp=1000), 5, received_at=2000,
    )
    merged = _merge_spot_quote(
        SimpleNamespace(ask=110010, timestamp=1010), 5, bid, received_at=2001,
    )
    assert merged["bid_timestamp"] == 1000
    assert merged["ask_timestamp"] == 1010
    assert merged["bid_received_at"] == 2000
    assert merged["ask_received_at"] == 2001



def test_spot_fetch_reuses_preverified_demo_accounts(monkeypatch):
    from ctrader_spot_prices import _resolve_authorized_accounts

    accounts = [{"ctidTraderAccountId": 123, "isLive": False}]
    selected = {}

    def unexpected_discovery(**kwargs):
        raise AssertionError("account discovery should be reused, not repeated")

    def capture_selection(rows, account_id):
        selected["rows"] = rows
        selected["account_id"] = account_id

    monkeypatch.setattr("ctrader_spot_prices.discover_authorized_accounts", unexpected_discovery)
    monkeypatch.setattr("ctrader_spot_prices.select_demo_account", capture_selection)

    result = _resolve_authorized_accounts(
        client_id="client", client_secret="secret", access_token="token",
        account_id=123, timeout=15, authorized_accounts=accounts,
    )

    assert result is accounts
    assert selected == {"rows": accounts, "account_id": 123}


def test_spot_fetch_discovers_accounts_if_no_verified_list_is_supplied(monkeypatch):
    from ctrader_spot_prices import _resolve_authorized_accounts

    accounts = [{"ctidTraderAccountId": 456, "isLive": False}]
    calls = []
    selected = {}

    def discovery(**kwargs):
        calls.append(kwargs)
        return {"accounts": accounts}

    def capture_selection(rows, account_id):
        selected["rows"] = rows
        selected["account_id"] = account_id

    monkeypatch.setattr("ctrader_spot_prices.discover_authorized_accounts", discovery)
    monkeypatch.setattr("ctrader_spot_prices.select_demo_account", capture_selection)

    result = _resolve_authorized_accounts(
        client_id="client", client_secret="secret", access_token="token",
        account_id=456, timeout=15,
    )

    assert result is accounts
    assert len(calls) == 1
    assert selected == {"rows": accounts, "account_id": 456}


def test_snapshot_availability_rechecks_freshness_after_collection():
    from ctrader_spot_prices import _quote_is_snapshot_available

    quote = {
        "bid": 1.1, "ask": 1.1001,
        "bid_timestamp": 900, "ask_timestamp": 900,
        "bid_received_at": 970, "ask_received_at": 970,
    }
    assert _quote_is_snapshot_available(quote, now_timestamp=1000) is False
    quote["bid_received_at"] = 995
    quote["ask_received_at"] = 996
    assert _quote_is_snapshot_available(quote, now_timestamp=1000) is True


def test_partial_transport_can_keep_only_complete_fresh_symbol_quotes():
    from ctrader_spot_prices import _has_any_fresh_quote

    fresh = {
        "bid": 1.1, "ask": 1.1001,
        "bid_timestamp": 1, "ask_timestamp": 1,
        "bid_received_at": 999, "ask_received_at": 999,
    }
    stale = {
        "bid": 1.2, "ask": 1.2001,
        "bid_timestamp": 1, "ask_timestamp": 1,
        "bid_received_at": 970, "ask_received_at": 970,
    }

    assert _has_any_fresh_quote({"EURUSD": fresh, "GBPUSD": stale}, now_timestamp=1000) is True
    assert _has_any_fresh_quote({"GBPUSD": stale}, now_timestamp=1000) is False
    assert _has_any_fresh_quote({}, now_timestamp=1000) is False
