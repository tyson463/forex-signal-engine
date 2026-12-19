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
    }


def make_session(client):
    return CTraderPersistentM1Session(
        client_id="app-id",
        client_secret="app-secret",
        access_token="access-token",
        client_factory=lambda: client,
        protobuf=FakeProtobuf,
        request_types=fake_request_types(),
        reactor=FakeReactor(),
        symbols=("EURUSD", "USDJPY"),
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
