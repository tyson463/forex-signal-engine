import pytest

from ctrader_connection_lock import (
    CTraderConnectionBusy,
    acquire_persistent_stream_lease,
    persistent_stream_lease_active,
    release_persistent_stream_lease,
    serialize_ctrader_connection,
)
from ctrader_persistent_m1_session import CTraderPersistentM1Session


class FakeDeferred:
    def addErrback(self, callback):
        self.errback = callback
        return self


class FakeClient:
    def __init__(self):
        self.requests = []
        self.isConnected = False

    def setConnectedCallback(self, callback):
        self.connected_callback = callback

    def setDisconnectedCallback(self, callback):
        self.disconnected_callback = callback

    def setMessageReceivedCallback(self, callback):
        self.message_callback = callback

    def startService(self):
        self.isConnected = True
        self.connected_callback(self)

    def send(self, request, **kwargs):
        self.requests.append((request, kwargs))
        return FakeDeferred()

    def emit(self, payload_type, payload, *, client_msg_id=None):
        if client_msg_id is None and payload_type != 77 and self.requests:
            client_msg_id = self.requests[-1][1].get("clientMsgId")
        self.message_callback(self, type("Message", (), {
            "payloadType": payload_type,
            "payload": payload,
            "clientMsgId": client_msg_id,
        })())

    def disconnect(self, reason=None):
        self.isConnected = False
        self.disconnected_callback(self, reason or RuntimeError("connection lost"))

    def reconnect(self):
        self.isConnected = True
        self.connected_callback(self)


class FakeReactor:
    def callFromThread(self, callback, *args):
        callback(*args)

    def callLater(self, _delay, callback, *args):
        callback(*args)


class FakeProtobuf:
    @staticmethod
    def extract(message):
        return message.payload


def message_type(payload_type):
    return type("PayloadType", (), {"payloadType": payload_type})


def fake_request_types():
    return {
        "application_auth": message_type(10),
        "account_list": message_type(11),
        "account_auth": message_type(12),
        "symbols": message_type(13),
        "metadata": message_type(14),
        "subscribe": message_type(15),
        "error": message_type(99),
        "spot": message_type(77),
        "trendbars": message_type(88),
        "trader": message_type(20),
        "reconcile": message_type(21),
        "pnl": message_type(22),
        "assets": message_type(23),
        "conversion_chain": message_type(24),
        "deals": message_type(25),
        "cashflows": message_type(26),
        "execution": message_type(27),
        "order_error": message_type(28),
        "new_order": message_type(30),
        "close_position": message_type(31),
        "cancel_order": message_type(32),
    }


def make_session(client, access_token_provider=None, intent_verifier=None, on_candle=None, symbols=("EURUSD", "USDJPY")):
    return CTraderPersistentM1Session(
        client_id="app-id",
        client_secret="app-secret",
        access_token="access-token",
        access_token_provider=access_token_provider,
        intent_verifier=intent_verifier,
        on_candle=on_candle,
        client_factory=lambda: client,
        protobuf=FakeProtobuf,
        request_types=fake_request_types(),
        reactor=FakeReactor(),
        symbols=symbols,
    )


def test_persistent_session_starts_one_demo_client_and_owns_connection_lease():
    client = FakeClient()
    session = make_session(client)
    assert session.start() is True
    assert persistent_stream_lease_active()
    assert session.health()["state"] == "application_auth"
    assert session.health()["execution_enabled"] is False
    assert session.health()["orders_submitted"] is False
    assert len(client.requests) == 1
    assert client.requests[0][0].clientId == "app-id"
    assert client.requests[0][1]["clientMsgId"].startswith("fse-1-")

    @serialize_ctrader_connection
    def one_shot():
        return True

    with pytest.raises(CTraderConnectionBusy, match="persistent"):
        one_shot()

    assert session.stop() is True
    assert not persistent_stream_lease_active()
    assert session.health()["state"] == "stopped"


def test_persistent_session_rejects_invalid_symbol_universe_before_connecting():
    with pytest.raises(ValueError, match="watchlist"):
        CTraderPersistentM1Session(
            client_id="id", client_secret="secret", access_token="token",
            symbols=("XAUUSD",),
        )


def test_persistent_session_refuses_to_start_when_another_owner_has_lease():
    assert acquire_persistent_stream_lease()
    try:
        session = make_session(FakeClient())
        assert session.start() is False
        assert session.health()["state"] == "stopped"
        assert session.health()["execution_enabled"] is False
    finally:
        assert release_persistent_stream_lease()



def test_persistent_session_authenticates_demo_discovers_symbols_and_subscribes():
    client = FakeClient()
    session = make_session(client)
    assert session.start() is True

    class Account:
        ctidTraderAccountId = 123
        isLive = False

        @staticmethod
        def HasField(name):
            return name == "isLive"

    class AccountList:
        ctidTraderAccount = [Account()]
        permissionScope = 1

        @staticmethod
        def HasField(name):
            return name == "permissionScope"

    class AccountScoped:
        ctidTraderAccountId = 123

    class Symbol:
        def __init__(self, name, symbol_id, digits=None):
            self.symbolName = name
            self.symbolId = symbol_id
            if digits is not None:
                self.digits = digits

    client.emit(10, object())
    client.emit(11, AccountList())
    client.emit(12, AccountScoped())
    client.emit(13, type("Symbols", (), {
        "ctidTraderAccountId": 123,
        "symbol": [Symbol("EURUSD", 1), Symbol("USDJPY", 2)],
    })())
    client.emit(14, type("Metadata", (), {
        "ctidTraderAccountId": 123,
        "symbol": [Symbol("", 1, 5), Symbol("", 2, 3)],
    })())
    client.emit(15, AccountScoped())

    assert session.health()["state"] == "streaming"
    assert session.health()["subscribed"] is True
    assert session.health()["symbol_count"] == 2
    assert len(client.requests) == 6

    class Spot:
        ctidTraderAccountId = 123
        symbolId = 1
        timestamp = 1797703205
        bid = 110000
        ask = 110010

        @staticmethod
        def HasField(name):
            return name in {"timestamp", "bid", "ask"}

    client.emit(77, Spot())
    assert session.health()["tick_count"] == 1
    assert session.health()["last_tick_age_seconds"] is not None
    snapshot = session.market_snapshot()
    assert snapshot["EURUSD"]["bid"] == 1.1
    assert snapshot["EURUSD"]["ask"] == 1.1001
    assert snapshot["EURUSD"]["event_timestamp"] == 1797703205
    assert session.health()["execution_enabled"] is False
    snapshot = session.spot_snapshot(account_id=123, symbols=("EURUSD",))
    assert snapshot["mode"] == "DEMO"
    assert snapshot["read_only"] is True
    assert snapshot["prices"][0]["status"] == "available"
    assert snapshot["prices"][0]["bid"] == 1.1
    assert snapshot["prices"][0]["ask"] == 1.1001
    state = session._adapter.stream._states["EURUSD"]
    state.bid_received_at -= 20
    state.ask_received_at -= 20
    stale = session.spot_snapshot(account_id=123, symbols=("EURUSD",))
    assert stale["prices"][0]["status"] == "unavailable"
    assert stale["prices"][0]["bid"] is None
    with pytest.raises(Exception, match="does not match"):
        session.spot_snapshot(account_id=999)
    session.stop()


def test_stale_generation_response_is_ignored_after_reconnect():
    from concurrent.futures import Future

    session = make_session(FakeClient())
    session._generation = 2
    session._stage = "streaming"
    future = Future()
    future.set_result(object())
    called = []
    session._complete_request(future, lambda _response: called.append(True), generation=1)
    assert called == []
    assert session.health()["state"] == "streaming"


def test_persistent_session_reauthenticates_and_resubscribes_after_disconnect():
    client = FakeClient()
    session = make_session(client)
    assert session.start() is True
    assert len(client.requests) == 1

    client.disconnect()
    assert session.health()["state"] == "reconnecting"
    client.reconnect()
    assert session.health()["state"] == "application_auth"
    assert len(client.requests) == 2
    assert session.health()["execution_enabled"] is False
    session.stop()


def test_persistent_session_rejects_live_account_before_account_authentication():
    client = FakeClient()
    session = make_session(client)
    assert session.start() is True

    class LiveAccount:
        ctidTraderAccountId = 987
        isLive = True

        @staticmethod
        def HasField(name):
            return name == "isLive"

    client.emit(10, object())
    client.emit(11, type("AccountList", (), {
        "ctidTraderAccount": [LiveAccount()]
    })())

    assert session.health()["state"] == "failed"
    # Only application auth and account-list requests were sent.
    assert len(client.requests) == 2
    assert not persistent_stream_lease_active()


def test_access_token_provider_runs_on_initial_connect_and_each_reconnect():
    import threading

    client = FakeClient()
    called = [threading.Event(), threading.Event()]
    counter = [0]

    def token_provider():
        index = counter[0]
        counter[0] += 1
        called[index].set()
        return f"rotated-token-{index + 1}"

    session = make_session(client, access_token_provider=token_provider)
    assert session.start() is True
    assert called[0].wait(timeout=2)

    import time
    deadline = time.monotonic() + 2
    while len(client.requests) < 1 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert len(client.requests) == 1

    client.emit(10, object())
    assert client.requests[1][0].accessToken == "rotated-token-1"

    client.disconnect()
    client.reconnect()
    assert called[1].wait(timeout=2)
    deadline = time.monotonic() + 2
    while len(client.requests) < 3 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert len(client.requests) == 3
    client.emit(10, object())
    assert client.requests[3][0].accessToken == "rotated-token-2"
    session.stop()



def test_persistent_session_refreshes_access_token_provider_on_each_connection():
    import time

    client = FakeClient()
    calls = []
    session = CTraderPersistentM1Session(
        client_id="app-id",
        client_secret="app-secret",
        access_token="",
        access_token_provider=lambda: calls.append("refresh") or "fresh-access-token",
        client_factory=lambda: client,
        protobuf=FakeProtobuf,
        request_types=fake_request_types(),
        reactor=FakeReactor(),
        symbols=("EURUSD",),
    )
    assert session.start() is True
    deadline = time.monotonic() + 2
    while not client.requests and time.monotonic() < deadline:
        time.sleep(0.01)
    assert calls == ["refresh"]
    assert len(client.requests) == 1
    assert client.requests[0][0].clientId == "app-id"
    assert session.access_token == "fresh-access-token"
    session.stop()



def test_persistent_session_accepts_queued_authenticated_read_on_same_socket():
    client = FakeClient()
    session = make_session(client)
    assert session.start() is True

    class Account:
        ctidTraderAccountId = 123
        isLive = False

        @staticmethod
        def HasField(name):
            return name == "isLive"

    class AccountList:
        ctidTraderAccount = [Account()]

    class AccountScoped:
        ctidTraderAccountId = 123

    class Symbol:
        def __init__(self, name, symbol_id, digits=None):
            self.symbolName = name
            self.symbolId = symbol_id
            if digits is not None:
                self.digits = digits

    client.emit(10, object())
    client.emit(11, AccountList())
    client.emit(12, AccountScoped())
    client.emit(13, type("Symbols", (), {
        "ctidTraderAccountId": 123,
        "symbol": [Symbol("EURUSD", 1), Symbol("USDJPY", 2)]
    })())
    client.emit(14, type("Metadata", (), {
        "ctidTraderAccountId": 123,
        "symbol": [Symbol("", 1, 5), Symbol("", 2, 3)]
    })())
    client.emit(15, AccountScoped())
    assert session.health()["state"] == "streaming"

    request = type("ReadRequest", (), {"name": "read-only"})()
    pending = session.submit_request(
        request, expected_payload_type=16, timeout=10
    )
    assert len(client.requests) == 7
    assert client.requests[-1][0] is request
    assert session.health()["pending_request_count"] == 1
    client.emit(16, AccountScoped())
    assert session.health()["pending_request_count"] == 0
    assert pending.result(timeout=1).ctidTraderAccountId == 123
    assert session.health()["execution_enabled"] is False
    session.stop()


def test_persistent_session_rejects_queued_read_until_stream_is_authenticated():
    client = FakeClient()
    session = make_session(client)
    assert session.start() is True
    pending = session.submit_request(
        object(), expected_payload_type=16, timeout=10
    )
    with pytest.raises(Exception, match="not authenticated and streaming"):
        pending.result(timeout=1)
    assert len(client.requests) == 1
    session.stop()



def test_historical_candles_are_requested_through_the_persistent_socket():
    import threading
    import time

    client = FakeClient()
    session = make_session(client, symbols=("EURUSD",))
    assert session.start() is True

    class Account:
        ctidTraderAccountId = 123
        isLive = False

        @staticmethod
        def HasField(name):
            return name == "isLive"

    class AccountList:
        ctidTraderAccount = [Account()]

    class AccountScoped:
        ctidTraderAccountId = 123

    class Symbol:
        symbolName = "EURUSD"
        symbolId = 1
        digits = 5

    client.emit(10, object())
    client.emit(11, AccountList())
    client.emit(12, AccountScoped())
    client.emit(13, type("Symbols", (), {
        "ctidTraderAccountId": 123, "symbol": [Symbol()]
    })())
    client.emit(14, type("Metadata", (), {
        "ctidTraderAccountId": 123, "symbol": [Symbol()]
    })())
    client.emit(15, AccountScoped())

    result = []
    errors = []

    def fetch():
        try:
            result.append(session.historical_candles(
                account_id=123, symbol="EURUSD", period="M1", count=200
            ))
        except Exception as exc:
            errors.append(exc)

    worker = threading.Thread(target=fetch)
    worker.start()
    deadline = time.monotonic() + 2
    while len(client.requests) < 7 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert len(client.requests) == 7
    request = client.requests[-1][0]
    bar = type("Trendbar", (), {
        "utcTimestampInMinutes": int(time.time() // 60) - 2,
        "low": 110000,
        "deltaOpen": 0,
        "deltaClose": 10,
        "deltaHigh": 20,
        "volume": 12,
    })()
    response = type("Trendbars", (), {
        "ctidTraderAccountId": 123,
        "period": request.period,
        "trendbar": [bar],
        "hasMore": False,
    })()
    client.emit(88, response)
    worker.join(timeout=2)

    assert not worker.is_alive()
    assert errors == []
    assert result[0]["source"] == "persistent_demo_session"
    assert result[0]["returned_count"] == 1
    assert result[0]["candles"][0]["close"] == 1.1001
    assert session.health()["execution_enabled"] is False
    session.stop()



def test_account_state_reads_are_queued_on_the_persistent_demo_socket(monkeypatch):
    import threading
    import time
    import ctrader_account_state

    monkeypatch.setattr(
        ctrader_account_state,
        "summarise_account_state",
        lambda trader, reconcile, pnl, assets: {
            "mode": "DEMO", "read_only": True,
            "orders_submitted": False, "open_positions_count": 0,
            "assets_received": len(assets),
        },
    )
    client = FakeClient()
    session = make_session(client)
    assert session.start() is True

    class Account:
        ctidTraderAccountId = 123
        isLive = False

        @staticmethod
        def HasField(name):
            return name == "isLive"

    class AccountList:
        ctidTraderAccount = [Account()]
        permissionScope = 1

        @staticmethod
        def HasField(name):
            return name == "permissionScope"

    class AccountScoped:
        ctidTraderAccountId = 123

    class Symbol:
        def __init__(self, name, symbol_id, digits):
            self.symbolName = name
            self.symbolId = symbol_id
            self.digits = digits

    client.emit(10, object())
    client.emit(11, AccountList())
    client.emit(12, AccountScoped())
    client.emit(13, type("Symbols", (), {
        "ctidTraderAccountId": 123,
        "symbol": [Symbol("EURUSD", 1, 5), Symbol("USDJPY", 2, 3)],
    })())
    client.emit(14, type("Metadata", (), {
        "ctidTraderAccountId": 123,
        "symbol": [Symbol("", 1, 5), Symbol("", 2, 3)],
    })())
    client.emit(15, AccountScoped())
    assert session.health()["state"] == "streaming"

    results = []
    errors = []

    def fetch():
        try:
            results.append(session.account_state_snapshot(account_id=123))
        except Exception as exc:
            errors.append(exc)

    worker = threading.Thread(target=fetch)
    worker.start()
    deadline = time.monotonic() + 2
    while len(client.requests) < 7 and not errors and time.monotonic() < deadline:
        time.sleep(0.01)
    assert errors == []
    assert len(client.requests) == 7

    class Trader:
        ctidTraderAccountId = 123
        trader = object()

    class Assets:
        ctidTraderAccountId = 123
        asset = []

    for index, (payload_type, payload) in enumerate((
        (20, Trader()),
        (21, AccountScoped()),
        (22, AccountScoped()),
        (23, Assets()),
    )):
        client.emit(payload_type, payload)
        if index < 3:
            deadline = time.monotonic() + 2
            expected_requests = 8 + index
            while len(client.requests) < expected_requests and time.monotonic() < deadline:
                time.sleep(0.01)
            assert len(client.requests) == expected_requests

    worker.join(timeout=2)
    assert not worker.is_alive()
    assert errors == []
    assert results == [{
        "mode": "DEMO", "read_only": True,
        "orders_submitted": False, "open_positions_count": 0,
        "assets_received": 0,
        "source": "persistent_demo_session",
        "permission_scope": 1,
        "token_trade_permission_confirmed": True,
        "execution_enabled": False,
        "live_trading_enabled": False,
    }]
    session.stop()



def test_conversion_quotes_use_broker_chain_and_live_cache_on_same_socket():
    import threading
    import time

    client = FakeClient()
    session = make_session(client)
    assert session.start() is True

    class Account:
        ctidTraderAccountId = 123
        isLive = False

        @staticmethod
        def HasField(name):
            return name == "isLive"

    class AccountList:
        ctidTraderAccount = [Account()]

    class AccountScoped:
        ctidTraderAccountId = 123

    class Symbol:
        def __init__(self, name, symbol_id, digits=None):
            self.symbolName = name
            self.symbolId = symbol_id
            if digits is not None:
                self.digits = digits

    client.emit(10, object())
    client.emit(11, AccountList())
    client.emit(12, AccountScoped())
    client.emit(13, type("Symbols", (), {
        "ctidTraderAccountId": 123,
        "symbol": [Symbol("EURUSD", 1, 5), Symbol("USDJPY", 2, 3)],
    })())
    client.emit(14, type("Metadata", (), {
        "ctidTraderAccountId": 123,
        "symbol": [Symbol("", 1, 5), Symbol("", 2, 3)],
    })())
    client.emit(15, AccountScoped())

    class Spot:
        ctidTraderAccountId = 123
        symbolId = 1
        timestamp = int(time.time())
        bid = 110000
        ask = 110010

        @staticmethod
        def HasField(name):
            return name in {"timestamp", "bid", "ask"}

    client.emit(77, Spot())
    results = []
    errors = []

    def fetch():
        try:
            results.append(session.conversion_quotes(
                account_id=123,
                source_asset_id=10,
                deposit_asset_id=20,
            ))
        except Exception as exc:
            errors.append(exc)

    worker = threading.Thread(target=fetch)
    worker.start()
    deadline = time.monotonic() + 2
    while len(client.requests) < 7 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert len(client.requests) == 7

    class ConversionSymbol:
        symbolId = 1
        symbolName = "EURUSD"
        baseAssetId = 10
        quoteAssetId = 20

    client.emit(24, type("ConversionChain", (), {
        "ctidTraderAccountId": 123,
        "symbol": [ConversionSymbol()],
    })())
    worker.join(timeout=2)

    assert not worker.is_alive()
    assert errors == []
    assert results[0]["source"] == "persistent_demo_session"
    assert results[0]["conversion_rate"] == 1.1
    assert results[0]["quotes"][0]["direction"] == "BASE_TO_QUOTE"
    session.stop()


def test_same_currency_conversion_does_not_send_a_broker_request():
    client = FakeClient()
    session = make_session(client)
    session._stage = "streaming"
    session._account_id = 123
    result = session.conversion_quotes(
        account_id=123, source_asset_id=20, deposit_asset_id=20
    )
    assert result["conversion_rate"] == 1.0
    assert result["same_currency"] is True
    assert client.requests == []


def test_daily_deals_and_cashflows_use_the_persistent_demo_request_queue():
    import threading
    import time

    client = FakeClient()
    session = make_session(client)
    assert session.start() is True

    class Account:
        ctidTraderAccountId = 123
        isLive = False

        @staticmethod
        def HasField(name):
            return name == "isLive"

    class AccountList:
        ctidTraderAccount = [Account()]

    class AccountScoped:
        ctidTraderAccountId = 123

    class Symbol:
        def __init__(self, name, symbol_id, digits):
            self.symbolName = name
            self.symbolId = symbol_id
            self.digits = digits

    client.emit(10, object())
    client.emit(11, AccountList())
    client.emit(12, AccountScoped())
    client.emit(13, type("Symbols", (), {
        "ctidTraderAccountId": 123,
        "symbol": [Symbol("EURUSD", 1, 5), Symbol("USDJPY", 2, 3)],
    })())
    client.emit(14, type("Metadata", (), {
        "ctidTraderAccountId": 123,
        "symbol": [Symbol("", 1, 5), Symbol("", 2, 3)],
    })())
    client.emit(15, AccountScoped())

    now_ms = int(time.time() * 1000)
    results = []
    errors = []

    def fetch():
        try:
            results.append(session.daily_history(
                account_id=123,
                from_timestamp=now_ms - 3_600_000,
                to_timestamp=now_ms,
            ))
        except Exception as exc:
            errors.append(exc)

    worker = threading.Thread(target=fetch)
    worker.start()
    deadline = time.monotonic() + 2
    while len(client.requests) < 7 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert len(client.requests) == 7

    client.emit(25, type("Deals", (), {
        "ctidTraderAccountId": 123, "deal": [], "hasMore": False,
    })())
    deadline = time.monotonic() + 2
    while len(client.requests) < 8 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert len(client.requests) == 8
    client.emit(26, type("Cashflows", (), {
        "ctidTraderAccountId": 123, "depositWithdraw": [],
    })())

    worker.join(timeout=2)
    assert not worker.is_alive()
    assert errors == []
    assert results[0]["mode"] == "DEMO"
    assert results[0]["source"] == "persistent_demo_session"
    assert results[0]["deals"].ctidTraderAccountId == 123
    assert results[0]["cashflows"].ctidTraderAccountId == 123
    assert results[0]["orders_submitted"] is False
    session.stop()



def test_daily_deals_and_cashflows_are_fetched_on_persistent_demo_socket():
    import threading
    import time

    client = FakeClient()
    session = make_session(client)
    assert session.start() is True

    class Account:
        ctidTraderAccountId = 123
        isLive = False

        @staticmethod
        def HasField(name):
            return name == "isLive"

    class AccountList:
        ctidTraderAccount = [Account()]

    class AccountScoped:
        ctidTraderAccountId = 123

    class Symbol:
        def __init__(self, name, symbol_id, digits):
            self.symbolName = name
            self.symbolId = symbol_id
            self.digits = digits

    client.emit(10, object())
    client.emit(11, AccountList())
    client.emit(12, AccountScoped())
    client.emit(13, type("Symbols", (), {
        "ctidTraderAccountId": 123,
        "symbol": [Symbol("EURUSD", 1, 5), Symbol("USDJPY", 2, 3)],
    })())
    client.emit(14, type("Metadata", (), {
        "ctidTraderAccountId": 123,
        "symbol": [Symbol("", 1, 5), Symbol("", 2, 3)],
    })())
    client.emit(15, AccountScoped())
    assert session.health()["state"] == "streaming"

    results = []
    errors = []

    def fetch():
        try:
            results.append(session.daily_history(
                account_id=123, from_timestamp=1000, to_timestamp=2000
            ))
        except Exception as exc:
            errors.append(exc)

    worker = threading.Thread(target=fetch)
    worker.start()
    deadline = time.monotonic() + 2
    while len(client.requests) < 7 and not errors and time.monotonic() < deadline:
        time.sleep(0.01)
    assert errors == []
    assert len(client.requests) == 7

    class HistoryResponse:
        ctidTraderAccountId = 123

    client.emit(25, HistoryResponse())
    deadline = time.monotonic() + 2
    while len(client.requests) < 8 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert len(client.requests) == 8
    client.emit(26, HistoryResponse())

    worker.join(timeout=2)
    assert not worker.is_alive()
    assert errors == []
    assert results[0]["source"] == "persistent_demo_session"
    assert results[0]["deals"].ctidTraderAccountId == 123
    assert results[0]["cashflows"].ctidTraderAccountId == 123
    assert results[0]["trade_permission_confirmed"] is False
    session.stop()



def test_contract_snapshot_uses_validated_metadata_cached_from_session(monkeypatch):
    import ctrader_persistent_m1_session as persistent_module

    monkeypatch.setattr(
        persistent_module,
        "parse_symbol_contract",
        lambda light, full, expected_symbol_id: {
            "symbol_id": expected_symbol_id,
            "pip_position": 4,
            "quote_asset_id": 20,
        },
    )
    session = make_session(FakeClient())
    session._stage = "streaming"
    session._account_id = 123
    session._symbol_ids = {
        "EURUSD": {"symbol_id": 1, "symbol_name": "EURUSD"}
    }
    session._light_symbols = {"EURUSD": object()}
    session._full_symbols = {1: object()}

    result = session.contract_snapshot(account_id=123, symbol="EURUSD")
    assert result["source"] == "persistent_demo_session"
    assert result["contract"]["symbol_id"] == 1
    assert result["contract"]["quote_asset_id"] == 20
    assert result["read_only"] is True
    assert result["orders_submitted"] is False


def test_contract_snapshot_rejects_symbol_not_in_persistent_watchlist():
    session = make_session(FakeClient())
    session._stage = "streaming"
    session._account_id = 123
    with pytest.raises(Exception, match="outside the persistent DEMO watchlist"):
        session.contract_snapshot(account_id=123, symbol="XAUUSD")



def test_guarded_demo_market_order_uses_persistent_socket_and_requires_sent_intent(monkeypatch):
    client = FakeClient()
    session = make_session(
        client, intent_verifier=lambda _account_id, _request: True
    )
    assert session.start() is True

    class Account:
        ctidTraderAccountId = 123
        isLive = False

        @staticmethod
        def HasField(name):
            return name == "isLive"

    class AccountList:
        ctidTraderAccount = [Account()]

    class AccountScoped:
        ctidTraderAccountId = 123

    class Symbol:
        def __init__(self, name, symbol_id, digits):
            self.symbolName = name
            self.symbolId = symbol_id
            self.digits = digits

    client.emit(10, object())
    client.emit(11, AccountList())
    client.emit(12, AccountScoped())
    client.emit(13, type("Symbols", (), {
        "ctidTraderAccountId": 123,
        "symbol": [Symbol("EURUSD", 1, 5), Symbol("USDJPY", 2, 3)],
    })())
    client.emit(14, type("Metadata", (), {
        "ctidTraderAccountId": 123,
        "symbol": [Symbol("", 1, 5), Symbol("", 2, 3)],
    })())
    client.emit(15, AccountScoped())
    assert session.health()["state"] == "streaming"
    monkeypatch.setenv("MODE", "DEMO")
    monkeypatch.setenv("LIVE_TRADING_ENABLED", "false")
    monkeypatch.setenv("DEMO_AUTONOMOUS_TRADING_ENABLED", "true")

    order_type = session._request_types["new_order"]
    request = order_type()
    request.ctidTraderAccountId = 123
    request.symbolId = 1
    request.orderType = 1
    request.tradeSide = 1
    request.volume = 1000
    request.relativeStopLoss = 100
    request.relativeTakeProfit = 200
    request.label = "ForexSignalEngine-DEMO"
    request.clientOrderId = "test-order-001"

    with pytest.raises(Exception, match="durably marked SENT"):
        session.submit_demo_execution_request(
            account_id=123, request=request, intent_state="PENDING"
        )
    assert len(client.requests) == 6

    pending = session.submit_demo_execution_request(
        account_id=123, request=request, intent_state="SENT"
    )
    assert len(client.requests) == 7
    assert client.requests[-1][0] is request
    response = type("Execution", (), {
        "ctidTraderAccountId": 123,
        "position": [],
    })()
    client.emit(27, response)
    assert pending.result(timeout=1).ctidTraderAccountId == 123
    assert session.health()["execution_enabled"] is False
    session.stop()



def test_persistent_demo_execution_refuses_missing_durable_ledger_verifier(monkeypatch):
    session = make_session(FakeClient())
    session._stage = "streaming"
    session._account_id = 123
    session._symbol_ids = {"EURUSD": {"symbol_id": 1}}
    monkeypatch.setenv("MODE", "DEMO")
    monkeypatch.setenv("LIVE_TRADING_ENABLED", "false")
    monkeypatch.setenv("DEMO_AUTONOMOUS_TRADING_ENABLED", "true")
    request = session._request_types["new_order"]()
    request.ctidTraderAccountId = 123
    request.symbolId = 1
    request.orderType = 1
    request.tradeSide = 1
    request.volume = 1000
    request.relativeStopLoss = 100
    request.relativeTakeProfit = 200
    request.label = "ForexSignalEngine-DEMO"
    request.clientOrderId = "no-ledger-verifier"
    with pytest.raises(Exception, match="durable order-ledger verifier"):
        session.submit_demo_execution_request(
            account_id=123, request=request, intent_state="SENT"
        )


def test_persistent_demo_execution_rejects_unverified_ledger_callback(monkeypatch):
    session = make_session(
        FakeClient(), intent_verifier=lambda _account_id, _request: None
    )
    session._stage = "streaming"
    session._account_id = 123
    session._symbol_ids = {"EURUSD": {"symbol_id": 1}}
    monkeypatch.setenv("MODE", "DEMO")
    monkeypatch.setenv("LIVE_TRADING_ENABLED", "false")
    monkeypatch.setenv("DEMO_AUTONOMOUS_TRADING_ENABLED", "true")
    request = session._request_types["new_order"]()
    request.ctidTraderAccountId = 123
    request.symbolId = 1
    request.orderType = 1
    request.tradeSide = 1
    request.volume = 1000
    request.relativeStopLoss = 100
    request.relativeTakeProfit = 200
    request.label = "ForexSignalEngine-DEMO"
    request.clientOrderId = "unverified-ledger"
    with pytest.raises(Exception, match="verification failed"):
        session.submit_demo_execution_request(
            account_id=123, request=request, intent_state="SENT"
        )


def test_guarded_demo_market_order_rejects_unprotected_or_unlabelled_requests(monkeypatch):
    session = make_session(
        FakeClient(), intent_verifier=lambda _account_id, _request: True
    )
    session._stage = "streaming"
    session._account_id = 123
    session._symbol_ids = {"EURUSD": {"symbol_id": 1}}
    monkeypatch.setenv("MODE", "DEMO")
    monkeypatch.setenv("LIVE_TRADING_ENABLED", "false")
    monkeypatch.setenv("DEMO_AUTONOMOUS_TRADING_ENABLED", "true")
    import os
    assert os.getenv("MODE", "").upper() == "DEMO"
    assert os.getenv("LIVE_TRADING_ENABLED", "").lower() == "false"
    assert os.getenv("DEMO_AUTONOMOUS_TRADING_ENABLED", "").lower() == "true"
    request = session._request_types["new_order"]()
    request.ctidTraderAccountId = 123
    request.symbolId = 1
    request.orderType = 1
    request.tradeSide = 1
    request.volume = 1000
    request.relativeStopLoss = 0
    request.relativeTakeProfit = 200
    request.label = "unlabelled"
    request.clientOrderId = "bad-order"
    with pytest.raises(Exception, match="configured-symbol, labelled, protected"):
        session.submit_demo_execution_request(
            account_id=123, request=request, intent_state="SENT"
        )



def test_persistent_demo_execution_refuses_unrecognised_live_flag(monkeypatch):
    session = make_session(
        FakeClient(), intent_verifier=lambda _account_id, _request: True
    )
    session._stage = "streaming"
    session._account_id = 123
    session._symbol_ids = {"EURUSD": {"symbol_id": 1}}
    monkeypatch.setenv("MODE", "DEMO")
    monkeypatch.setenv("LIVE_TRADING_ENABLED", "yes")
    monkeypatch.setenv("DEMO_AUTONOMOUS_TRADING_ENABLED", "true")
    request = session._request_types["new_order"]()
    request.ctidTraderAccountId = 123
    request.symbolId = 1
    request.orderType = 1
    request.tradeSide = 1
    request.volume = 1000
    request.relativeStopLoss = 100
    request.relativeTakeProfit = 200
    request.label = "ForexSignalEngine-DEMO"
    request.clientOrderId = "live-flag-unknown"
    with pytest.raises(Exception, match="safety switches"):
        session.submit_demo_execution_request(
            account_id=123, request=request, intent_state="SENT"
        )


def test_persistent_execution_transport_refuses_when_demo_safety_switch_is_off(monkeypatch):
    session = make_session(FakeClient())
    session._stage = "streaming"
    session._account_id = 123
    session._symbol_ids = {"EURUSD": {"symbol_id": 1}}
    monkeypatch.setenv("MODE", "DEMO")
    monkeypatch.setenv("LIVE_TRADING_ENABLED", "false")
    monkeypatch.setenv("DEMO_AUTONOMOUS_TRADING_ENABLED", "false")
    request = session._request_types["new_order"]()
    request.ctidTraderAccountId = 123
    request.symbolId = 1
    request.orderType = 1
    request.tradeSide = 1
    request.volume = 1000
    request.relativeStopLoss = 100
    request.relativeTakeProfit = 200
    request.label = "ForexSignalEngine-DEMO"
    request.clientOrderId = "safe-order"
    with pytest.raises(Exception, match="safety switches"):
        session.submit_demo_execution_request(
            account_id=123, request=request, intent_state="SENT"
        )



def test_persistent_session_forwards_completed_candles_to_observation_sink():
    import threading
    import time

    client = FakeClient()
    received = []
    done = threading.Event()

    def save_candle(candle, account_id):
        received.append((candle, account_id))
        done.set()

    session = make_session(client, on_candle=save_candle)
    assert session.start() is True

    class Account:
        ctidTraderAccountId = 123
        isLive = False

        @staticmethod
        def HasField(name):
            return name == "isLive"

    class AccountList:
        ctidTraderAccount = [Account()]

    class AccountScoped:
        ctidTraderAccountId = 123

    class Symbol:
        def __init__(self, name, symbol_id, digits):
            self.symbolName = name
            self.symbolId = symbol_id
            self.digits = digits

    client.emit(10, object())
    client.emit(11, AccountList())
    client.emit(12, AccountScoped())
    client.emit(13, type("Symbols", (), {
        "ctidTraderAccountId": 123,
        "symbol": [Symbol("EURUSD", 1, 5), Symbol("USDJPY", 2, 3)],
    })())
    client.emit(14, type("Metadata", (), {
        "ctidTraderAccountId": 123,
        "symbol": [Symbol("", 1, 5), Symbol("", 2, 3)],
    })())
    client.emit(15, AccountScoped())

    start = 1797703205

    class Spot:
        ctidTraderAccountId = 123
        symbolId = 1
        timestamp = start
        bid = 110000
        ask = 110010

        @staticmethod
        def HasField(name):
            return name in {"timestamp", "bid", "ask"}

    client.emit(77, Spot())
    class AskOnly:
        ctidTraderAccountId = 123
        symbolId = 1
        timestamp = start + 60
        ask = 110020

        @staticmethod
        def HasField(name):
            return name in {"timestamp", "ask"}

    client.emit(77, AskOnly())
    assert done.wait(timeout=2)
    candle, account_id = received[0]
    assert account_id == 123
    assert candle["symbol"] == "EURUSD"
    assert candle["complete"] is True
    assert candle["open"] == 1.1
    assert candle["ask_open"] == 1.1001
    assert session.health()["completed_candle_count"] == 1
    session.stop()
