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
