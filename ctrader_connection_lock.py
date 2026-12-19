"""Coordinate one-shot cTrader sessions with an optional persistent stream.

Only one DEMO Open API connection workflow may own this process at a time.
One-shot helpers are serialized; a persistent stream can acquire an exclusive
lease after current helpers finish. This module does not create connections.
"""
from __future__ import annotations

from functools import wraps
import threading


_CONDITION = threading.Condition(threading.RLock())
_ONE_SHOT_LOCK = threading.RLock()
_ACTIVE_ONE_SHOT_WORKFLOWS = 0
_STREAM_LEASED = False
_THREAD_STATE = threading.local()


class CTraderConnectionBusy(RuntimeError):
    """A persistent cTrader session currently owns the process connection."""


def acquire_persistent_stream_lease(*, timeout: float = 0.0) -> bool:
    """Acquire exclusive ownership after in-flight one-shot workflows finish."""
    global _STREAM_LEASED
    if timeout < 0:
        raise ValueError("timeout must be non-negative")
    with _CONDITION:
        if _STREAM_LEASED:
            return False
        ready = _CONDITION.wait_for(
            lambda: _ACTIVE_ONE_SHOT_WORKFLOWS == 0,
            timeout=timeout,
        )
        if not ready:
            return False
        _STREAM_LEASED = True
        return True


def release_persistent_stream_lease() -> bool:
    """Release exclusive ownership; safe to call during idempotent shutdown."""
    global _STREAM_LEASED
    with _CONDITION:
        if not _STREAM_LEASED:
            return False
        _STREAM_LEASED = False
        _CONDITION.notify_all()
        return True


def persistent_stream_lease_active() -> bool:
    with _CONDITION:
        return _STREAM_LEASED


def serialize_ctrader_connection(function):
    """Serialize one-shot workflows and reject them while a stream owns cTrader.

    Nested decorated helpers remain supported through per-thread depth tracking.
    """
    @wraps(function)
    def wrapped(*args, **kwargs):
        global _ACTIVE_ONE_SHOT_WORKFLOWS
        depth = getattr(_THREAD_STATE, "depth", 0)
        if depth == 0:
            with _CONDITION:
                if _STREAM_LEASED:
                    raise CTraderConnectionBusy(
                        "The persistent cTrader DEMO stream currently owns the connection."
                    )
                _ACTIVE_ONE_SHOT_WORKFLOWS += 1
            _ONE_SHOT_LOCK.acquire()
        _THREAD_STATE.depth = depth + 1
        try:
            return function(*args, **kwargs)
        finally:
            _THREAD_STATE.depth -= 1
            if depth == 0:
                _ONE_SHOT_LOCK.release()
                with _CONDITION:
                    _ACTIVE_ONE_SHOT_WORKFLOWS -= 1
                    _CONDITION.notify_all()

    return wrapped
