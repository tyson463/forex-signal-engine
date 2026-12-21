from m1_shadow_scanner import run_m1_shadow_scan


class Cursor:
    def __init__(self, row=None):
        self.row = row
    def fetchone(self):
        return self.row


class StoreConnection:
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


def test_m1_scanner_persists_candle_only_and_hybrid_separately_without_execution():
    now = 1_800_000_060.0
    candles = []
    price = 1.1000
    # Build enough completed bars for structure confirmation. A gentle,
    # alternating sequence supplies valid OHLC without forcing a directional setup.
    for index in range(45):
        base = price + (0.00012 if index % 2 else -0.00012)
        candles.append({
            "timestamp": int(now) - (45 - index) * 60,
            "open": base,
            "high": base + 0.00025,
            "low": base - 0.00025,
            "close": base + (0.00003 if index % 2 else -0.00003),
            "complete": True,
        })
        price += 0.000002
    store = set()

    def fetch_history(**kwargs):
        return {"candles": candles}

    def fetch_quotes(**kwargs):
        return {"prices": [{
            "symbol": "EURUSD", "status": "available",
            "bid": 1.1001, "ask": 1.1002,
            "bid_timestamp": now, "ask_timestamp": now,
        }]}

    result = run_m1_shadow_scan(
        account_id=12345, fetch_history=fetch_history,
        fetch_quotes=fetch_quotes,
        connect=lambda: StoreConnection(store),
        now_timestamp=now, symbols=("EURUSD",),
    )

    versions = {key[2] for key in store}
    assert "single-candle-direction-consensus-0.2" in versions
    assert "candle-plus-structure-0.2" in versions
    assert len(result["hybrid_decisions"]) == 1
    hybrid = result["hybrid_decisions"][0]
    assert hybrid["research_only"] is True
    assert hybrid["execution_enabled"] is False
    assert hybrid["execution_path_armed"] is False
    assert hybrid["orders_submitted"] is False
    assert result["orders_submitted"] is False
    assert result["live_trading_enabled"] is False
