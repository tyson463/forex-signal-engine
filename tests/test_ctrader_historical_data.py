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
        {"timestamp_ms": 1_800_000_000_000, "price": 1.1001},
        {"timestamp_ms": 1_800_000_000_100, "price": 1.1002},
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


def test_quote_history_rejects_unbounded_ranges_before_broker_access():
    import pytest
    from ctrader_auth import CTraderAuthError
    from ctrader_historical_data import fetch_demo_historical_quote_history

    with pytest.raises(CTraderAuthError, match="31 days"):
        fetch_demo_historical_quote_history(
            client_id="client", client_secret="secret", access_token="token",
            account_id=123, symbol_id=10, digits=5, pip_size=0.0001,
            from_timestamp_ms=1_700_000_000_000,
            to_timestamp_ms=1_700_000_000_000 + 32 * 24 * 60 * 60 * 1000,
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
            max_total_pages=1000,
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
