import pytest

from m1_intrabar_engine import (
    STRATEGY_VERSION,
    evaluate_intrabar_opportunity,
    reserve_one_entry_for_candle,
)


def snapshot(*, bid=1.10010, ask=1.10020, now=1205.0, open_price=1.10000,
             bid_at=None, ask_at=None, complete=False):
    return {
        "symbol": "EURUSD",
        "candle": {"timestamp": 1200, "open": open_price, "high": max(open_price, bid),
                   "low": min(open_price, bid), "close": bid, "complete": complete},
        "bid": bid, "ask": ask,
        "bid_received_at": now if bid_at is None else bid_at,
        "ask_received_at": now if ask_at is None else ask_at,
        "now_timestamp": now, "pip_size": 0.0001,
    }


def test_rising_developing_candle_selects_buy():
    result = evaluate_intrabar_opportunity(**snapshot(bid=1.10025, ask=1.10035))
    assert result["signal"] == "BUY"
    assert result["execution_enabled"] is False
    assert result["orders_submitted"] is False
    assert result["live_trading_enabled"] is False


def test_falling_developing_candle_selects_sell():
    result = evaluate_intrabar_opportunity(**snapshot(bid=1.09975, ask=1.09985))
    assert result["signal"] == "SELL"


def test_small_move_waits_instead_of_forcing_trade():
    result = evaluate_intrabar_opportunity(**snapshot(bid=1.10004, ask=1.10014))
    assert result["signal"] == "WAIT"


def test_wide_spread_waits():
    result = evaluate_intrabar_opportunity(**snapshot(bid=1.10012, ask=1.10050))
    assert result["signal"] == "WAIT"
    assert result["live_trading_enabled"] is False
    assert "Spread" in result["reason"]


def test_stale_quote_waits():
    result = evaluate_intrabar_opportunity(**snapshot(bid_at=1200, ask_at=1200))
    assert result["signal"] == "WAIT"


def test_future_quote_waits():
    result = evaluate_intrabar_opportunity(**snapshot(bid_at=1206, ask_at=1206))
    assert result["signal"] == "WAIT"


def test_completed_candle_is_rejected():
    with pytest.raises(ValueError, match="developing"):
        evaluate_intrabar_opportunity(**snapshot(complete=True))


def test_candle_outside_entry_window_waits():
    result = evaluate_intrabar_opportunity(**snapshot(now=1260))
    assert result["signal"] == "WAIT"


def test_one_entry_claim_is_unique_per_account_symbol_and_candle():
    class FakeResult:
        def __init__(self, row):
            self.row = row
        def fetchone(self):
            return self.row

    class FakeConnection:
        def __init__(self):
            self.claims = set()
        def execute(self, _sql, params):
            if params in self.claims:
                return FakeResult(None)
            self.claims.add(params)
            return FakeResult((params[0],))

    conn = FakeConnection()
    decision = {
        "signal": "BUY", "symbol": "EURUSD", "candle_timestamp": 1200,
        "strategy_version": STRATEGY_VERSION,
    }
    assert reserve_one_entry_for_candle(conn, account_id=123, decision=decision) is True
    assert reserve_one_entry_for_candle(conn, account_id=123, decision=decision) is False
    assert reserve_one_entry_for_candle(conn, account_id=123, decision={**decision, "symbol": "GBPUSD"}) is True
    assert reserve_one_entry_for_candle(conn, account_id=456, decision=decision) is True


def test_wait_signal_cannot_claim_a_candle():
    class FakeConnection:
        def execute(self, *_args):
            raise AssertionError("WAIT must not reserve an entry")
    assert reserve_one_entry_for_candle(
        FakeConnection(), account_id=123,
        decision={"signal": "WAIT", "symbol": "EURUSD", "candle_timestamp": 1200},
    ) is False
