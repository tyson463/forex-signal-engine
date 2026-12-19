from ctrader_stream_supervisor import CTraderStreamSupervisor


class Clock:
    value = 100.0

    def __call__(self):
        return self.value


class RNG:
    def uniform(self, low, high):
        return high


def test_supervisor_connects_and_requires_fresh_tick_for_healthy_feed():
    clock = Clock()
    attempts, states = [], []
    scheduled = []
    supervisor = CTraderStreamSupervisor(
        connect=lambda generation: attempts.append(generation),
        schedule=lambda delay, callback: scheduled.append((delay, callback)),
        on_state=states.append,
        clock=clock,
        rng=RNG(),
        base_delay=2,
        max_delay=8,
        max_tick_age=5,
    )
    assert supervisor.start()
    generation = attempts[-1]
    assert generation == 1
    assert supervisor.connected(generation=generation)
    assert supervisor.health()["feed_healthy"] is False
    assert supervisor.record_tick(generation=generation)
    assert supervisor.health()["feed_healthy"] is True
    clock.value += 6
    assert supervisor.health()["feed_healthy"] is False
    assert states[:2] == ["connecting", "connected"]


def test_supervisor_uses_bounded_exponential_backoff_and_recovers():
    attempts, scheduled = [], []
    supervisor = CTraderStreamSupervisor(
        connect=lambda generation: attempts.append(generation),
        schedule=lambda delay, callback: scheduled.append((delay, callback)),
        clock=Clock(),
        rng=RNG(),
        base_delay=2,
        max_delay=8,
    )
    supervisor.start()
    assert attempts == [1]
    supervisor.disconnected("socket_lost", generation=attempts[-1])
    assert scheduled[-1][0] == 2
    scheduled[-1][1]()
    assert attempts == [1, 2]
    supervisor.disconnected("socket_lost", generation=attempts[-1])
    assert scheduled[-1][0] == 4
    scheduled[-1][1]()
    supervisor.disconnected("socket_lost", generation=attempts[-1])
    assert scheduled[-1][0] == 8
    scheduled[-1][1]()
    supervisor.disconnected("socket_lost", generation=attempts[-1])
    assert scheduled[-1][0] == 8


def test_supervisor_stop_invalidates_scheduled_reconnect():
    attempts, scheduled = [], []
    supervisor = CTraderStreamSupervisor(
        connect=lambda generation: attempts.append(generation),
        schedule=lambda delay, callback: scheduled.append(callback),
        clock=Clock(),
        rng=RNG(),
    )
    supervisor.start()
    supervisor.disconnected(generation=attempts[-1])
    assert supervisor.stop()
    scheduled[0]()
    assert attempts == [1]
    assert supervisor.health()["running"] is False
    # A stopped supervisor may be deliberately restarted; the new generation
    # must invalidate every callback from the previous run.
    assert supervisor.start() is True
    assert attempts[-1] > 1
    assert supervisor.stop() is True


def test_supervisor_health_is_explicitly_demo_and_research_only():
    supervisor = CTraderStreamSupervisor(
        connect=lambda generation: None,
        schedule=lambda *_: None,
        clock=Clock(),
    )
    supervisor.start()
    generation = 1
    supervisor.connected(generation=generation)
    supervisor.record_tick(generation=generation)
    health = supervisor.health()
    assert health["mode"] == "DEMO"
    assert health["research_only"] is True
    assert health["orders_submitted"] is False
    assert health["live_trading_enabled"] is False


def test_supervisor_ignores_callbacks_from_old_connection_generation():
    generations, scheduled = [], []
    supervisor = CTraderStreamSupervisor(
        connect=lambda generation: generations.append(generation),
        schedule=lambda delay, callback: scheduled.append(callback),
        clock=Clock(),
        rng=RNG(),
    )
    supervisor.start()
    old_generation = generations[-1]
    supervisor.disconnected("lost", generation=old_generation)
    scheduled[-1]()
    new_generation = generations[-1]
    assert new_generation != old_generation
    assert supervisor.connected(generation=old_generation) is False
    assert supervisor.connected(generation=new_generation) is True
    assert supervisor.stop() is True
