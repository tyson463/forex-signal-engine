from candle_shadow_evaluator import CandleShadowEvaluator


def candle(timestamp, open_price=1.0, high=1.02, low=0.99, close=1.01):
    return {
        "timestamp": timestamp, "open": open_price, "high": high,
        "low": low, "close": close, "complete": True,
    }


def fake_evaluator(**kwargs):
    return {
        "signal": "BUY", "atr_seen": kwargs["atr"],
        "research_only": True, "execution_enabled": False,
        "orders_submitted": False,
    }


def test_processes_each_symbol_candle_once_and_returns_duplicate_marker():
    first = candle(60)
    current = candle(120)
    evaluator = CandleShadowEvaluator(atr_period=1, evaluator=fake_evaluator)
    history = [first, current]
    quote = {"bid": 1.01, "ask": 1.0101, "bid_timestamp": 120, "ask_timestamp": 120}

    result = evaluator.process(
        symbol="eurusd", candle=current, history=history, quote=quote,
        now_timestamp=121, pip_size=0.0001,
    )
    assert result["signal"] == "BUY"
    assert result["symbol"] == "EURUSD"
    assert result["duplicate"] is False
    assert result["execution_enabled"] is False
    assert result["orders_submitted"] is False

    duplicate = evaluator.process(
        symbol="EURUSD", candle=current, history=history, quote=quote,
        now_timestamp=121, pip_size=0.0001,
    )
    assert duplicate["signal"] == "SKIP"
    assert duplicate["duplicate"] is True


def test_deduplication_is_per_symbol_and_timestamp():
    first = candle(60)
    current = candle(120)
    evaluator = CandleShadowEvaluator(atr_period=1, evaluator=fake_evaluator)
    history = [first, current]
    quote = {"bid": 1.01, "ask": 1.0101, "bid_timestamp": 120, "ask_timestamp": 120}

    evaluator.process(symbol="EURUSD", candle=current, history=history, quote=quote,
                      now_timestamp=121, pip_size=0.0001)
    other_pair = evaluator.process(
        symbol="GBPUSD", candle=current, history=history, quote=quote,
        now_timestamp=121, pip_size=0.0001,
    )
    assert other_pair["duplicate"] is False


def test_insufficient_atr_history_is_wait_not_execution():
    current = candle(120)
    evaluator = CandleShadowEvaluator(atr_period=14, evaluator=fake_evaluator)
    result = evaluator.process(
        symbol="USDJPY", candle=current, history=[current],
        quote={"bid": 150.0, "ask": 150.001, "bid_timestamp": 120, "ask_timestamp": 120},
        now_timestamp=121, pip_size=0.01,
    )
    assert result["signal"] == "WAIT"
    assert result["execution_enabled"] is False
    assert result["orders_submitted"] is False


def test_deduplication_cache_is_bounded():
    evaluator = CandleShadowEvaluator(max_seen=2, atr_period=1, evaluator=fake_evaluator)
    quote = {"bid": 1.01, "ask": 1.0101, "bid_timestamp": 300, "ask_timestamp": 300}
    rows = [candle(60), candle(120), candle(180), candle(240)]
    for index in range(1, 4):
        evaluator.process(
            symbol="EURUSD", candle=rows[index], history=rows[:index + 1],
            quote=quote, now_timestamp=300, pip_size=0.0001,
        )
    # Oldest key was evicted from the bounded in-memory cache.
    again = evaluator.process(
        symbol="EURUSD", candle=rows[1], history=rows[:2],
        quote=quote, now_timestamp=300, pip_size=0.0001,
    )
    assert again["duplicate"] is False
