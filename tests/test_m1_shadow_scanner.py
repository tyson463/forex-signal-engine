from contextlib import contextmanager

from m1_shadow_scanner import run_m1_shadow_scan


class Cursor:
    def __init__(self, row=None):
        self.row = row
    def fetchone(self):
        return self.row


class FakeConnection:
    def __init__(self, store):
        self.store = store
    def __enter__(self):
        return self
    def __exit__(self, *args):
        return False
    def execute(self, sql, params=None):
        if "INSERT INTO candle_shadow_decisions" in sql:
            key = (params[0], params[1], params[3])
            if key in self.store:
                return Cursor(None)
            self.store.add(key)
            return Cursor((1,))
        return Cursor(None)


def _fixture():
    now = 1_800_000_060.0
    candles = []
    price = 1.1000
    for index in range(20):
        stamp = int(now) - (19 - index) * 60
        candles.append({
            "timestamp": stamp, "open": price, "high": price + 0.0003,
            "low": price - 0.0003, "close": price + 0.00002,
            "complete": True,
        })
        price += 0.00001
    return now, candles


def test_m1_scan_persists_each_symbol_candle_only_once():
    now, candles = _fixture()
    store = set()

    def connect():
        return FakeConnection(store)

    def fetch_history(**kwargs):
        return {"candles": candles}

    def fetch_quotes(**kwargs):
        return {"prices": [{
            "symbol": "EURUSD", "status": "available", "bid": 1.1001,
            "ask": 1.1002, "bid_timestamp": now, "ask_timestamp": now,
        }]}

    args = dict(
        account_id=12345, fetch_history=fetch_history,
        fetch_quotes=fetch_quotes, connect=connect, now_timestamp=now,
        symbols=("EURUSD",),
    )
    first = run_m1_shadow_scan(**args)
    second = run_m1_shadow_scan(**args)

    assert first["evaluated_symbols"] == 1
    assert first["new_decisions_saved"] == 1
    assert second["evaluated_symbols"] == 1
    assert second["new_decisions_saved"] == 0
    assert len(store) == 1
    assert first["orders_submitted"] is False
    assert first["live_trading_enabled"] is False
    assert first["research_only"] is True


def test_m1_scan_fails_closed_for_invalid_account():
    try:
        run_m1_shadow_scan(
            account_id=0, fetch_history=lambda **kwargs: {},
            fetch_quotes=lambda **kwargs: {}, connect=lambda: None,
            symbols=("EURUSD",),
        )
    except ValueError as exc:
        assert "DEMO account" in str(exc)
    else:
        raise AssertionError("invalid account must fail closed")
