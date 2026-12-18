"""Fail-closed lifecycle supervisor for a persistent cTrader DEMO spot feed.

This is transport-agnostic orchestration: the socket adapter supplies callbacks.
It never owns credentials or sends orders. A disconnect invalidates the current
connection generation and resets partial market data before reconnecting.
"""
from __future__ import annotations


class CTraderStreamSupervisor:
    STATES = {"STOPPED", "DISCONNECTED", "CONNECTING", "AUTHENTICATING",
              "SUBSCRIBING", "STREAMING", "BACKOFF"}

    def __init__(self, pipeline, *, base_retry_seconds=1.0,
                 max_retry_seconds=30.0, max_attempts=0):
        if base_retry_seconds <= 0 or max_retry_seconds < base_retry_seconds:
            raise ValueError("retry bounds must be positive and max >= base")
        if isinstance(max_attempts, bool) or not isinstance(max_attempts, int) or max_attempts < 0:
            raise ValueError("max_attempts must be a non-negative integer")
        self.pipeline = pipeline
        self.base_retry_seconds = float(base_retry_seconds)
        self.max_retry_seconds = float(max_retry_seconds)
        self.max_attempts = max_attempts  # zero means retry indefinitely
        self.state = "STOPPED"
        self.generation = 0
        self.attempt = 0
        self.last_error = None

    def start(self):
        if self.state != "STOPPED":
            return None
        self.generation += 1
        self.attempt = 1
        self.last_error = None
        self.state = "CONNECTING"
        return self.generation

    def connected(self, generation):
        if not self._current(generation, "CONNECTING"):
            return False
        self.state = "AUTHENTICATING"
        return True

    def authenticated(self, generation):
        if not self._current(generation, "AUTHENTICATING"):
            return False
        self.state = "SUBSCRIBING"
        return True

    def subscribed(self, generation):
        if not self._current(generation, "SUBSCRIBING"):
            return False
        self.state = "STREAMING"
        self.attempt = 0
        self.last_error = None
        return True

    def disconnected(self, generation, reason="transport disconnected"):
        if generation != self.generation or self.state in {"STOPPED", "BACKOFF"}:
            return None
        # Keep completed bars for ATR warm-up; discard only partial candles and quotes.
        self.pipeline.reset_feed(preserve_history=True)
        self.last_error = str(reason)[:240]
        self.state = "BACKOFF"
        if self.max_attempts and self.attempt >= self.max_attempts:
            self.state = "DISCONNECTED"
            return None
        delay = min(
            self.base_retry_seconds * (2 ** max(self.attempt - 1, 0)),
            self.max_retry_seconds,
        )
        return delay

    def retry(self):
        if self.state != "BACKOFF":
            return None
        self.generation += 1
        self.attempt += 1
        self.state = "CONNECTING"
        return self.generation

    def stop(self):
        self.generation += 1  # invalidate callbacks already queued by the socket
        self.pipeline.reset_feed()
        self.state = "STOPPED"
        self.attempt = 0
        self.last_error = None

    def snapshot(self):
        return {
            "state": self.state,
            "generation": self.generation,
            "attempt": self.attempt,
            "last_error": self.last_error,
            "market_data_usable": self.state == "STREAMING",
            "execution_enabled": False,
            "orders_submitted": False,
        }

    def _current(self, generation, expected_state):
        if generation != self.generation or self.state != expected_state:
            return False
        return True
