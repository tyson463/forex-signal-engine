from m1_shadow_pipeline import M1ShadowPipeline


def test_pipeline_emits_no_decision_until_next_minute_and_keeps_demo_boundary():
    pipeline = M1ShadowPipeline(atr_period=1)
    assert pipeline.process_tick(
        "EURUSD", timestamp_ms=60_000, bid=1.1000, ask=1.1002,
        pip_size=0.0001, now_timestamp=60,
    ) is None
    result = pipeline.process_tick(
        "EURUSD", timestamp_ms=120_000, bid=1.1010, ask=1.1012,
        pip_size=0.0001, now_timestamp=120,
    )
    # One completed candle is not enough for ATR(1), which needs two bars.
    assert result is None or result["signal"] == "WAIT"
    assert pipeline.history_count("EURUSD") == 1


def test_pipeline_tracks_partial_bid_and_ask_timestamps_independently():
    pipeline = M1ShadowPipeline(atr_period=1)
    pipeline.process_tick(
        "GBPUSD", timestamp_ms=60_000, bid=1.2500,
        pip_size=0.0001, now_timestamp=60,
    )
    pipeline.process_tick(
        "GBPUSD", timestamp_ms=70_000, ask=1.2502,
        pip_size=0.0001, now_timestamp=70,
    )
    result = pipeline.process_tick(
        "GBPUSD", timestamp_ms=120_000, bid=1.2510,
        pip_size=0.0001, now_timestamp=120,
    )
    assert result is not None
    assert result["signal"] == "WAIT"
    assert result["orders_submitted"] is False


def test_pipeline_reset_discards_partial_bars_quotes_and_history():
    pipeline = M1ShadowPipeline(atr_period=1)
    pipeline.process_tick(
        "USDJPY", timestamp_ms=60_000, bid=150.0, ask=150.01,
        pip_size=0.01, now_timestamp=60,
    )
    pipeline.reset_feed("USDJPY")
    assert pipeline.history_count("USDJPY") == 0
    assert pipeline.process_tick(
        "USDJPY", timestamp_ms=120_000, bid=150.1,
        pip_size=0.01, now_timestamp=120,
    ) is None


def test_symbols_are_isolated():
    pipeline = M1ShadowPipeline(atr_period=1)
    pipeline.process_tick(
        "EURUSD", timestamp_ms=60_000, bid=1.1, ask=1.1002,
        pip_size=0.0001, now_timestamp=60,
    )
    pipeline.process_tick(
        "GBPUSD", timestamp_ms=60_000, bid=1.2, ask=1.2002,
        pip_size=0.0001, now_timestamp=60,
    )
    assert pipeline.history_count("EURUSD") == 0
    assert pipeline.history_count("GBPUSD") == 0
