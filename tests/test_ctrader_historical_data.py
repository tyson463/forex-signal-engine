from types import SimpleNamespace

from ctrader_historical_data import (
    _resolve_authorized_accounts, _map_broker_symbol_ids,
    _map_broker_symbol_digits,
)


def test_historical_fetch_reuses_preverified_demo_accounts(monkeypatch):
    accounts = [{"ctidTraderAccountId": 123, "isLive": False}]

    def unexpected_discovery(**kwargs):
        raise AssertionError("account discovery should be reused, not repeated")

    selected = {}
    def capture_selection(rows, account_id):
        selected["rows"] = rows
        selected["account_id"] = account_id

    monkeypatch.setattr("ctrader_historical_data.discover_authorized_accounts", unexpected_discovery)
    monkeypatch.setattr("ctrader_historical_data.select_demo_account", capture_selection)

    result = _resolve_authorized_accounts(
        client_id="client",
        client_secret="secret",
        access_token="token",
        account_id=123,
        timeout=25,
        authorized_accounts=accounts,
    )

    assert result is accounts
    assert selected == {"rows": accounts, "account_id": 123}


def test_historical_fetch_discovers_accounts_when_no_verified_list_is_supplied(monkeypatch):
    accounts = [{"ctidTraderAccountId": 456, "isLive": False}]
    calls = []
    selected = {}

    def discovery(**kwargs):
        calls.append(kwargs)
        return {"accounts": accounts}

    def capture_selection(rows, account_id):
        selected["rows"] = rows
        selected["account_id"] = account_id

    monkeypatch.setattr("ctrader_historical_data.discover_authorized_accounts", discovery)
    monkeypatch.setattr("ctrader_historical_data.select_demo_account", capture_selection)

    result = _resolve_authorized_accounts(
        client_id="client",
        client_secret="secret",
        access_token="token",
        account_id=456,
        timeout=25,
    )

    assert result is accounts
    assert len(calls) == 1
    assert selected == {"rows": accounts, "account_id": 456}



def test_batch_history_maps_each_requested_pair_to_one_broker_symbol_id():
    rows = [
        SimpleNamespace(symbolName="EURUSD", symbolId=1),
        SimpleNamespace(symbolName="GBP/USD", symbolId=2),
        SimpleNamespace(symbolName="USDJPY", symbolId=3),
    ]
    ids, errors = _map_broker_symbol_ids(rows, ("EURUSD", "GBPUSD", "USDJPY"))
    assert ids == {"EURUSD": 1, "GBPUSD": 2, "USDJPY": 3}
    assert errors == {}


def test_batch_history_rejects_missing_or_ambiguous_symbol_ids():
    rows = [
        SimpleNamespace(symbolName="EURUSD", symbolId=1),
        SimpleNamespace(symbolName="EUR/USD", symbolId=2),
    ]
    ids, errors = _map_broker_symbol_ids(rows, ("EURUSD", "GBPUSD"))
    assert ids == {}
    assert errors == {
        "EURUSD": "Broker symbol was not found uniquely.",
        "GBPUSD": "Broker symbol was not found uniquely.",
    }


def test_batch_history_maps_only_unique_valid_price_precision():
    rows = [
        SimpleNamespace(symbolId=1, digits=5),
        SimpleNamespace(symbolId=2, digits=3),
        SimpleNamespace(symbolId=3, digits=12),
        SimpleNamespace(symbolId=4, digits=5),
        SimpleNamespace(symbolId=4, digits=5),
    ]
    digits, errors = _map_broker_symbol_digits(
        rows, {"EURUSD": 1, "USDJPY": 2, "GBPUSD": 3, "USDCHF": 4},
    )
    assert digits == {"EURUSD": 5, "USDJPY": 3}
    assert errors == {
        "GBPUSD": "Broker returned invalid price precision.",
        "USDCHF": "Broker price precision was not returned uniquely.",
    }


def test_tick_page_response_is_account_scoped_and_decodes_ticks():
    from ctrader_historical_data import _decode_demo_tick_page_response
    response = SimpleNamespace(
        ctidTraderAccountId=123,
        hasMore=True,
        tickData=[
            SimpleNamespace(timestamp=1_800_000_000_100, tick=110020),
            SimpleNamespace(timestamp=-100, tick=110010),
        ],
    )
    page = _decode_demo_tick_page_response(response, account_id=123, digits=5)
    assert page["has_more"] is True
    assert page["ticks"] == [
        {"timestamp_ms": 1_800_000_000_000, "price": 1.1001, "raw_tick": 110010},
        {"timestamp_ms": 1_800_000_000_100, "price": 1.1002, "raw_tick": 110020},
    ]


def test_tick_page_response_rejects_wrong_account_and_missing_pagination():
    import pytest
    from ctrader_auth import CTraderAuthError
    from ctrader_historical_data import _decode_demo_tick_page_response
    with pytest.raises(CTraderAuthError, match="different account"):
        _decode_demo_tick_page_response(
            SimpleNamespace(ctidTraderAccountId=999, hasMore=False, tickData=[]),
            account_id=123, digits=5,
        )
    with pytest.raises(CTraderAuthError, match="pagination flag"):
        _decode_demo_tick_page_response(
            SimpleNamespace(ctidTraderAccountId=123, hasMore=None, tickData=[]),
            account_id=123, digits=5,
        )


def test_quote_history_accepts_ranges_longer_than_31_days_and_still_validates_auth(monkeypatch):
    import pytest
    import ctrader_historical_data as historical_data
    from ctrader_auth import CTraderAuthError

    def auth_reached(**kwargs):
        raise CTraderAuthError("auth_stage_reached")

    monkeypatch.setattr(historical_data, "_resolve_authorized_accounts", auth_reached)
    for fetcher in (
        historical_data.fetch_demo_historical_quote_history,
        historical_data.fetch_demo_historical_quote_history_resumable,
    ):
        with pytest.raises(CTraderAuthError, match="auth_stage_reached"):
            fetcher(
                client_id="client", client_secret="secret", access_token="token",
                account_id=123, symbol_id=10, digits=5, pip_size=0.0001,
                from_timestamp_ms=1_700_000_000_000,
                to_timestamp_ms=1_700_000_000_000 + 90 * 24 * 60 * 60 * 1000,
            )


def test_quote_history_rejects_unbounded_page_configuration_before_broker_access():
    import pytest
    from ctrader_auth import CTraderAuthError
    from ctrader_historical_data import fetch_demo_historical_quote_history

    with pytest.raises(CTraderAuthError, match="Total page limit"):
        fetch_demo_historical_quote_history(
            client_id="client", client_secret="secret", access_token="token",
            account_id=123, symbol_id=10, digits=5, pip_size=0.0001,
            from_timestamp_ms=1_700_000_000_000,
            to_timestamp_ms=1_700_000_000_000 + 60_000,
            max_total_pages=5000,
        )


def test_quote_history_rejects_invalid_symbol_and_quote_age_before_broker_access():
    import pytest
    from ctrader_auth import CTraderAuthError
    from ctrader_historical_data import fetch_demo_historical_quote_history
    kwargs = dict(
        client_id="client", client_secret="secret", access_token="token",
        account_id=123, digits=5, pip_size=0.0001,
        from_timestamp_ms=1_800_000_000_000,
        to_timestamp_ms=1_800_000_060_000,
    )
    with pytest.raises(CTraderAuthError, match="symbol ID"):
        fetch_demo_historical_quote_history(symbol_id=0, **kwargs)
    with pytest.raises(CTraderAuthError, match="Quote alignment age"):
        fetch_demo_historical_quote_history(
            symbol_id=10, max_quote_age_ms=60001, **kwargs,
        )


def test_resumable_quote_history_checkpoints_between_independent_pages(monkeypatch):
    from ctrader_historical_data import fetch_demo_historical_quote_history_resumable

    accounts = [{"ctidTraderAccountId": 123, "isLive": False}]
    monkeypatch.setattr(
        "ctrader_historical_data._resolve_authorized_accounts",
        lambda **kwargs: accounts,
    )
    requests = []
    def page_fetcher(**kwargs):
        requests.append((kwargs["quote_type"], kwargs["to_timestamp_ms"]))
        # Two pages per side: the first page is truncated, the second exhausts the request.
        side = kwargs["quote_type"]
        if kwargs["to_timestamp_ms"] == 2000:
            ticks = [{"timestamp_ms": 1500, "price": 1.1002}]
            more = True
        else:
            ticks = [{"timestamp_ms": 1000, "price": 1.1001}]
            more = False
        return {
            "mode": "DEMO", "account_id": 123, "read_only": True,
            "orders_submitted": False, "quote_type": side,
            "ticks": ticks, "has_more": more,
        }
    monkeypatch.setattr(
        "ctrader_historical_data.fetch_demo_historical_tick_page", page_fetcher,
    )
    checkpoints = []
    result = fetch_demo_historical_quote_history_resumable(
        client_id="id", client_secret="secret", access_token="token",
        account_id=123, symbol_id=12, digits=5, pip_size=0.0001,
        from_timestamp_ms=1000, to_timestamp_ms=2000,
        window_size_ms=10000,
        page_checkpoint=lambda state: checkpoints.append(state),
    )
    assert result["complete"] is True
    assert result["page_count"] == 4
    assert requests == [
        ("BID", 2000), ("BID", 1500),
        ("ASK", 2000), ("ASK", 1500),
    ]
    assert len(checkpoints) == 4
    assert checkpoints[0]["cursor"] == 1500
    assert checkpoints[-1]["window_index"] == 1


def test_resumable_quote_history_restores_page_checkpoint_without_refetch(monkeypatch):
    from ctrader_historical_data import fetch_demo_historical_quote_history_resumable

    accounts = [{"ctidTraderAccountId": 123, "isLive": False}]
    monkeypatch.setattr(
        "ctrader_historical_data._resolve_authorized_accounts",
        lambda **kwargs: accounts,
    )
    saved = {}
    def interrupt_after_first_page(state):
        saved.update(state)
        raise RuntimeError("simulated worker interruption")
    def first_page(**kwargs):
        return {
            "mode": "DEMO", "account_id": 123, "read_only": True,
            "orders_submitted": False, "quote_type": "BID",
            "ticks": [{"timestamp_ms": 1500, "price": 1.1002}],
            "has_more": True,
        }
    monkeypatch.setattr(
        "ctrader_historical_data.fetch_demo_historical_tick_page", first_page,
    )
    import pytest
    kwargs = dict(
        client_id="id", client_secret="secret", access_token="token",
        account_id=123, symbol_id=12, digits=5, pip_size=0.0001,
        from_timestamp_ms=1000, to_timestamp_ms=2000, window_size_ms=10000,
    )
    with pytest.raises(RuntimeError, match="simulated"):
        fetch_demo_historical_quote_history_resumable(
            **kwargs, page_checkpoint=interrupt_after_first_page,
        )
    assert saved["total_pages"] == 1
    assert saved["cursor"] == 1500

    calls = []
    def resumed_page(**kwargs):
        calls.append((kwargs["quote_type"], kwargs["to_timestamp_ms"]))
        if kwargs["quote_type"] == "BID":
            return {
                "mode": "DEMO", "account_id": 123, "read_only": True,
                "orders_submitted": False, "quote_type": "BID",
                "ticks": [{"timestamp_ms": 1000, "price": 1.1001}],
                "has_more": False,
            }
        return {
            "mode": "DEMO", "account_id": 123, "read_only": True,
            "orders_submitted": False, "quote_type": "ASK",
            "ticks": [{"timestamp_ms": 1500, "price": 1.1004}],
            "has_more": False,
        }
    monkeypatch.setattr(
        "ctrader_historical_data.fetch_demo_historical_tick_page", resumed_page,
    )
    result = fetch_demo_historical_quote_history_resumable(
        **kwargs, resume_state=saved,
    )
    assert result["complete"] is True
    assert result["page_count"] == 3
    assert calls == [("BID", 1500), ("ASK", 2000)]


def test_resumable_quote_history_filters_impossible_prices_and_cleans_saved_checkpoint(monkeypatch):
    from ctrader_historical_data import fetch_demo_historical_quote_history_resumable

    monkeypatch.setattr(
        "ctrader_historical_data._resolve_authorized_accounts",
        lambda **kwargs: [{"ctidTraderAccountId": 123, "isLive": False}],
    )
    def page_fetcher(**kwargs):
        side = kwargs["quote_type"]
        valid_price = 1.1000 if side == "BID" else 1.1002
        ticks = (
            [
                {"timestamp_ms": 1500, "price": valid_price},
                {"timestamp_ms": 1600, "price": 0.00001},
            ]
            if kwargs["to_timestamp_ms"] == 2000
            else [{"timestamp_ms": 1500, "price": valid_price}]
        )
        return {
            "mode": "DEMO", "account_id": 123, "read_only": True,
            "orders_submitted": False, "quote_type": side,
            "has_more": kwargs["to_timestamp_ms"] == 2000,
            "ticks": ticks,
        }
    monkeypatch.setattr(
        "ctrader_historical_data.fetch_demo_historical_tick_page", page_fetcher,
    )
    result = fetch_demo_historical_quote_history_resumable(
        client_id="id", client_secret="secret", access_token="token",
        account_id=123, symbol_id=12, digits=5, pip_size=0.0001,
        from_timestamp_ms=1000, to_timestamp_ms=2000, window_size_ms=10000,
        reference_price_min=1.0, reference_price_max=1.2,
    )
    assert result["paired_quote_count"] == 1
    assert result["bid_count"] == 1
    assert result["ask_count"] == 1
    assert result["price_out_of_range_tick_count"] == 2
    assert result["tick_count_seen"] == 6
    assert result["tick_count_accepted"] == 4
    assert result["tick_count_rejected_price_guard"] == 2
    assert result["price_guard_rejected_min"] == 0.00001
    assert result["price_guard_rejected_max"] == 0.00001
    assert result["price_guard_rejected_samples"] == [0.00001, 0.00001]


def test_resumable_quote_history_sanitizes_legacy_checkpoint_before_pairing(monkeypatch):
    from ctrader_historical_data import fetch_demo_historical_quote_history_resumable

    monkeypatch.setattr(
        "ctrader_historical_data._resolve_authorized_accounts",
        lambda **kwargs: [{"ctidTraderAccountId": 123, "isLive": False}],
    )
    saved = {
        "account_id": 123, "symbol_id": 12, "digits": 5,
        "from_timestamp_ms": 1000, "to_timestamp_ms": 2000,
        "window_size_ms": 10000, "pip_size": 0.0001,
        "max_quote_age_ms": 1000, "max_pages_per_quote_window": 12,
        "max_total_pages": 128, "pagination_mode": "backward_until_empty_page_v1",
        "window_index": 1, "side_index": 0,
        "cursor": None, "page_count": 0, "total_pages": 4,
        "bid_ticks": [[1500, 0.00001], [1600, 1.1000]],
        "ask_ticks": [[1500, 0.00001], [1600, 1.1002]],
    }
    result = fetch_demo_historical_quote_history_resumable(
        client_id="id", client_secret="secret", access_token="token",
        account_id=123, symbol_id=12, digits=5, pip_size=0.0001,
        from_timestamp_ms=1000, to_timestamp_ms=2000, window_size_ms=10000,
        reference_price_min=1.0, reference_price_max=1.2,
        resume_state=saved,
    )
    assert result["paired_quote_count"] == 1
    assert result["price_out_of_range_tick_count"] == 2
    assert result["tick_count_seen"] == 4
    assert result["tick_count_accepted"] == 2
    assert result["tick_count_rejected_price_guard"] == 2
