import threading
import time

from ctrader_connection_lock import serialize_ctrader_connection


def test_cTrader_connection_workflows_are_serialized():
    active = 0
    maximum_active = 0
    guard = threading.Lock()
    barrier = threading.Barrier(3)

    @serialize_ctrader_connection
    def operation():
        nonlocal active, maximum_active
        with guard:
            active += 1
            maximum_active = max(maximum_active, active)
        time.sleep(0.04)
        with guard:
            active -= 1

    def worker():
        barrier.wait()
        operation()

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    barrier.wait()
    for thread in threads:
        thread.join(timeout=2)

    assert all(not thread.is_alive() for thread in threads)
    assert maximum_active == 1


def test_cTrader_connection_lock_allows_nested_helpers():
    calls = []

    @serialize_ctrader_connection
    def inner():
        calls.append("inner")

    @serialize_ctrader_connection
    def outer():
        calls.append("outer-start")
        inner()
        calls.append("outer-end")

    outer()

    assert calls == ["outer-start", "inner", "outer-end"]


def test_persistent_stream_lease_blocks_one_shot_workflows_and_releases_cleanly():
    import pytest
    from ctrader_connection_lock import (
        CTraderConnectionBusy,
        acquire_persistent_stream_lease,
        persistent_stream_lease_active,
        release_persistent_stream_lease,
    )

    calls = []

    @serialize_ctrader_connection
    def operation():
        calls.append("called")

    assert acquire_persistent_stream_lease()
    assert persistent_stream_lease_active()
    with pytest.raises(CTraderConnectionBusy, match="persistent"):
        operation()
    assert calls == []
    assert release_persistent_stream_lease()
    assert not persistent_stream_lease_active()
    operation()
    assert calls == ["called"]


def test_persistent_stream_lease_waits_for_active_one_shot_workflow():
    from ctrader_connection_lock import (
        acquire_persistent_stream_lease,
        release_persistent_stream_lease,
    )

    entered = threading.Event()
    finish = threading.Event()
    lease_result = []

    @serialize_ctrader_connection
    def operation():
        entered.set()
        assert finish.wait(timeout=2)

    worker = threading.Thread(target=operation)
    worker.start()
    assert entered.wait(timeout=1)

    lease_worker = threading.Thread(
        target=lambda: lease_result.append(
            acquire_persistent_stream_lease(timeout=2)
        )
    )
    lease_worker.start()
    time.sleep(0.05)
    assert lease_result == []
    finish.set()
    worker.join(timeout=2)
    lease_worker.join(timeout=2)

    assert not worker.is_alive()
    assert not lease_worker.is_alive()
    assert lease_result == [True]
    assert release_persistent_stream_lease()
