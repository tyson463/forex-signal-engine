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
