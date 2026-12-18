from ctrader_demo_spot_stream import CTraderDemoSpotStream
from m1_shadow_pipeline import M1ShadowPipeline


class FakeReactor:
    def __init__(self):
        self.calls = []

    def callFromThread(self, callback, *args):
        self.calls.append((callback, args))


def demo_accounts():
    return [{"ctidTraderAccountId": 12345, "isLive": False}]


def test_stream_start_is_demo_only_and_schedules_connection():
    reactor = FakeReactor()
    stream = CTraderDemoSpotStream(
        client_id="client", client_secret="secret", account_id=12345,
        accounts=demo_accounts(), token_provider=lambda: "opaque-token",
        pipeline=M1ShadowPipeline(), reactor=reactor,
        symbols=("EURUSD",),
    )
    generation = stream.start()
    assert generation == 1
    assert stream.status()["mode"] == "DEMO"
    assert stream.status()["market_data_usable"] is False
    assert stream.status()["execution_enabled"] is False
    assert len(reactor.calls) == 1


def test_stream_refuses_unconfirmed_or_live_account():
    reactor = FakeReactor()
    kwargs = dict(
        client_id="client", client_secret="secret", account_id=12345,
        token_provider=lambda: "opaque-token", pipeline=M1ShadowPipeline(),
        reactor=reactor, symbols=("EURUSD",),
    )
    try:
        CTraderDemoSpotStream(accounts=[{"ctidTraderAccountId": 12345, "isLive": True}], **kwargs)
    except Exception as exc:
        assert "DEMO" in str(exc)
    else:
        raise AssertionError("live account must be rejected")


def test_stop_invalidates_stream_and_schedules_socket_cleanup():
    reactor = FakeReactor()
    stream = CTraderDemoSpotStream(
        client_id="client", client_secret="secret", account_id=12345,
        accounts=demo_accounts(), token_provider=lambda: "opaque-token",
        pipeline=M1ShadowPipeline(), reactor=reactor,
        symbols=("EURUSD",),
    )
    generation = stream.start()
    stream.stop()
    assert stream.status()["state"] == "STOPPED"
    assert stream.status()["market_data_usable"] is False
    assert len(reactor.calls) == 2
    assert generation < stream.status()["generation"]
