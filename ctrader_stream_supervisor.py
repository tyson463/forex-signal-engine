"""Bounded lifecycle supervisor for a future persistent cTrader DEMO stream.

The supervisor is transport-agnostic. The application supplies connect and
schedule callbacks so Twisted reactor ownership stays outside this module.
It never places orders and marks the feed unhealthy when ticks go stale.
"""
from __future__ import annotations

import random
import threading
import time


class CTraderStreamSupervisor:
    def __init__(self, *, connect, schedule, on_state=None, clock=time.monotonic,
                 rng=None, base_delay=1.0, max_delay=60.0, max_tick_age=10.0):
        if not callable(connect) or not callable(schedule):
            raise ValueError("connect and schedule callbacks are required")
        if base_delay <= 0 or max_delay < base_delay or max_tick_age <= 0:
            raise ValueError("invalid reconnect or tick-age limits")
        self._connect = connect
        self._schedule = schedule
        self._on_state = on_state
        self._clock = clock
        self._rng = rng or random.Random()
        self._base = float(base_delay)
        self._max = float(max_delay)
        self._max_tick_age = float(max_tick_age)
        self._lock = threading.RLock()
        self._running = False
        self._connected = False
        self._attempt = 0
        self._last_tick = None
        self._last_error = None
        self._generation = 0

    def start(self):
        with self._lock:
            if self._running:
                return False
            self._running = True
            self._generation += 1
            generation = self._generation
        self._set_state("connecting")
        self._connect_generation(generation)
        return True

    def _connect_generation(self, generation):
        with self._lock:
            if not self._running or generation != self._generation:
                return
        try:
            self._connect(generation)
        except Exception as exc:
            self.disconnected(type(exc).__name__, generation=generation)

    def connected(self, *, generation=None):
        with self._lock:
            if not self._running or (generation is not None and generation != self._generation):
                return False
            self._connected = True
            self._attempt = 0
            self._last_error = None
        self._set_state("connected")
        return True

    def record_tick(self, *, generation=None):
        with self._lock:
            if not self._running or not self._connected:
                return False
            if generation is not None and generation != self._generation:
                return False
            self._last_tick = self._clock()
        return True

    def disconnected(self, reason="transport_disconnected", *, generation=None):
        with self._lock:
            if not self._running or (generation is not None and generation != self._generation):
                return False
            self._connected = False
            self._last_error = str(reason)[:120]
            self._attempt += 1
            attempt = self._attempt
            self._generation += 1
            current_generation = self._generation
            ceiling = min(self._max, self._base * (2 ** min(attempt - 1, 16)))
            delay = self._rng.uniform(ceiling * 0.5, ceiling)
        self._set_state("reconnecting")
        self._schedule(delay, lambda: self._connect_generation(current_generation))
        return True

    def health(self):
        with self._lock:
            age = None if self._last_tick is None else max(0.0, self._clock() - self._last_tick)
            healthy = self._running and self._connected and age is not None and age <= self._max_tick_age
            return {
                "running": self._running,
                "connected": self._connected,
                "feed_healthy": healthy,
                "last_tick_age_seconds": age,
                "reconnect_attempt": self._attempt,
                "last_error": self._last_error,
                "mode": "DEMO",
                "research_only": True,
                "orders_submitted": False,
                "live_trading_enabled": False,
            }

    def stop(self):
        with self._lock:
            if not self._running:
                return False
            self._running = False
            self._connected = False
            self._generation += 1
        self._set_state("stopped")
        return True

    def _set_state(self, state):
        if self._on_state is not None:
            self._on_state(state)
