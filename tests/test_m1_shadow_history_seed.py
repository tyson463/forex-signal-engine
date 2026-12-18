from m1_shadow_pipeline import M1ShadowPipeline


def bar(timestamp, close):
    return {
        "timestamp": timestamp, "open": close - 0.0002,
        "high": close + 0.0001, "low": close - 0.0003,
        "close": close, "complete": True,
    }


def test_seed_history_loads_only_chronological_completed_bars():
    pipeline = M1ShadowPipeline(atr_period=2, history_size=10)
    rows = [bar(60, 1.1), bar(120, 1.1002), bar(180, 1.1001)]
    assert pipeline.seed_history("EURUSD", rows) == 3
    assert pipeline.history_count("EURUSD") == 3


def test_seed_history_rejects_unfinished_and_out_of_order_bars():
    pipeline = M1ShadowPipeline(atr_period=2, history_size=10)
    unfinished = bar(60, 1.1)
    unfinished["complete"] = False
    try:
        pipeline.seed_history("EURUSD", [unfinished])
    except ValueError as exc:
        assert "unfinished" in str(exc)
    else:
        raise AssertionError("unfinished history bar must be rejected")
    try:
        pipeline.seed_history("EURUSD", [bar(120, 1.1), bar(60, 1.1001)])
    except ValueError as exc:
        assert "chronological" in str(exc)
    else:
        raise AssertionError("out-of-order history must be rejected")
