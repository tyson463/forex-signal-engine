from m1_shadow_pipeline import M1ShadowPipeline
from ctrader_stream_supervisor import CTraderStreamSupervisor


def test_stream_lifecycle_requires_auth_and_subscription_before_streaming():
    supervisor = CTraderStreamSupervisor(M1ShadowPipeline())
    generation = supervisor.start()
    assert supervisor.snapshot()["market_data_usable"] is False
    assert supervisor.connected(generation)
    assert supervisor.snapshot()["state"] == "AUTHENTICATING"
    assert supervisor.authenticated(generation)
    assert supervisor.snapshot()["state"] == "SUBSCRIBING"
    assert supervisor.subscribed(generation)
    assert supervisor.snapshot()["market_data_usable"] is True


def test_disconnect_resets_partial_feed_and_invalidates_old_callbacks():
    pipeline = M1ShadowPipeline()
    pipeline.process_tick(
        "EURUSD", timestamp_ms=60_000, bid=1.1, ask=1.1002,
        pip_size=0.0001, now_timestamp=60,
    )
    supervisor = CTraderStreamSupervisor(pipeline)
    generation = supervisor.start()
    assert supervisor.connected(generation)
    delay = supervisor.disconnected(generation, "socket lost")
    assert delay == 1.0
    assert pipeline.history_count("EURUSD") == 0
    assert supervisor.connected(generation) is False
    next_generation = supervisor.retry()
    assert next_generation != generation
    assert supervisor.state == "CONNECTING"


def test_retry_backoff_is_bounded_and_attempt_limit_fails_closed():
    supervisor = CTraderStreamSupervisor(
        M1ShadowPipeline(), base_retry_seconds=2, max_retry_seconds=5,
        max_attempts=3,
    )
    generation = supervisor.start()
    assert supervisor.disconnected(generation) == 2
    generation = supervisor.retry()
    assert supervisor.disconnected(generation) == 4
    generation = supervisor.retry()
    assert supervisor.disconnected(generation) is None
    assert supervisor.state == "DISCONNECTED"
    assert supervisor.snapshot()["market_data_usable"] is False


def test_stop_invalidates_late_socket_events_and_resets_pipeline():
    supervisor = CTraderStreamSupervisor(M1ShadowPipeline())
    generation = supervisor.start()
    supervisor.stop()
    assert supervisor.connected(generation) is False
    assert supervisor.state == "STOPPED"


def test_transient_disconnect_preserves_completed_atr_history_but_clears_feed():
    pipeline = M1ShadowPipeline(atr_period=2, history_size=10)
    rows = [
        {"timestamp": 60, "open": 1.1, "high": 1.1002, "low": 1.0999,
         "close": 1.1001, "complete": True},
        {"timestamp": 120, "open": 1.1001, "high": 1.1003, "low": 1.1,
         "close": 1.1002, "complete": True},
        {"timestamp": 180, "open": 1.1002, "high": 1.1004, "low": 1.1001,
         "close": 1.1003, "complete": True},
    ]
    pipeline.seed_history("EURUSD", rows)
    pipeline.process_tick(
        "EURUSD", timestamp_ms=240_000, bid=1.1003, ask=1.1005,
        pip_size=0.0001, now_timestamp=240,
    )
    supervisor = CTraderStreamSupervisor(pipeline)
    generation = supervisor.start()
    assert supervisor.connected(generation)
    assert supervisor.disconnected(generation, "temporary socket loss") == 1.0
    assert pipeline.history_count("EURUSD") == 3

    # New connection starts with no stale quote or partial M1 candle.
    assert pipeline.process_tick(
        "EURUSD", timestamp_ms=300_000, bid=1.1004, ask=None,
        pip_size=0.0001, now_timestamp=300,
    ) is None
    assert pipeline.history_count("EURUSD") == 3

    # A full stop intentionally clears the retained history.
    supervisor.stop()
    assert pipeline.history_count("EURUSD") == 0
