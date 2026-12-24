from types import SimpleNamespace

from m1_intrabar_stream import M1IntrabarStream
from ctrader_intrabar_adapter import CTraderIntrabarAdapter


class SpotEvent:
    def __init__(self, account, symbol, timestamp, bid=None, ask=None):
        self.ctidTraderAccountId = account
        self.symbolId = symbol
        self.timestamp = timestamp
        self.bid = bid
        self.ask = ask

    def HasField(self, name):
        return getattr(self, name) is not None


def adapter(candidates=None):
    feed = M1IntrabarStream({"EURUSD": 0.0001})
    return CTraderIntrabarAdapter(
        account_id=77,
        symbols={"EURUSD": {"symbol_id": 10, "digits": 5}},
        stream=feed,
        on_candidate=(candidates.append if candidates is not None else None),
    )


def test_adapter_converts_c_trader_relative_prices_and_emits_buy():
    seen = []
    bridge = adapter(seen)
    # cTrader relative prices are price * 100000.
    assert bridge.handle_event(
        SpotEvent(77, 10, 1202, 110000, 110010), received_at=1202
    ) is None
    result = bridge.handle_event(
        SpotEvent(77, 10, 1205, 110025, 110035), received_at=1205
    )
    assert result["signal"] == "BUY"
    assert seen == [result]


def test_adapter_ignores_other_accounts_and_unknown_symbols():
    bridge = adapter()
    assert bridge.handle_event(
        SpotEvent(88, 10, 1205, 110025, 110035), received_at=1205
    ) is None
    assert bridge.handle_event(
        SpotEvent(77, 999, 1205, 110025, 110035), received_at=1205
    ) is None


def test_adapter_handles_partial_quote_updates():
    bridge = adapter()
    assert bridge.handle_event(
        SpotEvent(77, 10, 1201, 110000, 110010), received_at=1201
    ) is None
    # Bid-only event retains the last ask while refreshing only the bid side.
    # Bid moves through the cached ask first: wait until ask refreshes.
    assert bridge.handle_event(
        SpotEvent(77, 10, 1205, 110025, None), received_at=1205
    ) is None
    result = bridge.handle_event(
        SpotEvent(77, 10, 1205, None, 110035), received_at=1205
    )
    assert result["signal"] == "BUY"


def test_adapter_rejects_invalid_symbol_metadata():
    feed = M1IntrabarStream({"EURUSD": 0.0001})
    try:
        CTraderIntrabarAdapter(
            account_id=77,
            symbols={"EURUSD": {"symbol_id": 10, "digits": 99}},
            stream=feed,
        )
    except ValueError as exc:
        assert "precision" in str(exc)
    else:
        raise AssertionError("invalid broker precision must fail closed")
