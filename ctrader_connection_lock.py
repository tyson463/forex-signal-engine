"""Serialize one-shot cTrader Open API sessions within this process.

Spotware recommends one connection per user per environment. The engine's
read-only helpers currently open short-lived clients, so concurrent scans must
not create overlapping sessions for the same DEMO account.
"""
from __future__ import annotations

from functools import wraps
import threading

_CTRADER_CONNECTION_LOCK = threading.RLock()


def serialize_ctrader_connection(function):
    """Allow only one cTrader connection workflow at a time per process.

    RLock is intentional: higher-level helpers call account discovery while
    already holding the same lock. Twisted callbacks run on the reactor thread
    and do not acquire this lock.
    """
    @wraps(function)
    def wrapped(*args, **kwargs):
        with _CTRADER_CONNECTION_LOCK:
            return function(*args, **kwargs)

    return wrapped
