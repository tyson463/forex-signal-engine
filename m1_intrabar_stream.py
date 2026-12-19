"""Transport-agnostic M1 tick aggregation and one-candidate-per-candle shadowing.

The cTrader transport can feed this class from ProtoOASpotEvent callbacks.
This module never opens a connection or submits broker orders.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from math import isfinite
from typing import Callable

from m1_intrabar_engine import evaluate_intrabar_opportunity


def _seconds(value, name):
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a finite timestamp")
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{name} must be a finite timestamp") from exc
    if not isfinite(result) or result <= 0:
        raise ValueError(f"{name} must be a finite positive timestamp")
    return result / 1000.0 if result > 10_000_000_000 else result


@dataclass
class _SymbolState:
    bid: float | None = None
    ask: float | None = None
    bid_received_at: float | None = None
    ask_received_at: float | None = None
    bid_event_timestamp: float | None = None
    ask_event_timestamp: float | None = None
    candle: dict | None = None
    emitted_candle: int | None = None
    last_event_timestamp: float | None = None


@dataclass
class M1IntrabarStream:
    """Build UTC M1 candles from spot events and emit at most one candidate.

    Timestamps supplied by the broker determine the candle minute; local
    receive timestamps determine quote freshness. Out-of-order events from an
    older minute cannot roll the active candle backwards.
    """
    pip_sizes: dict[str, float]
    evaluator_options: dict = field(default_factory=dict)
    on_candle_close: Callable[[dict], None] | None = None
    _states: dict[str, _SymbolState] = field(default_factory=dict, init=False)

    def __post_init__(self):
        if not self.pip_sizes:
            raise ValueError("at least one configured symbol and pip size is required")
        for symbol, pip in self.pip_sizes.items():
            if not isinstance(symbol, str) or not symbol.strip():
                raise ValueError("symbol names must be non-empty strings")
            if isinstance(pip, bool) or not isinstance(pip, (int, float)) or not isfinite(float(pip)) or pip <= 0:
                raise ValueError(f"invalid pip size for {symbol}")
            self._states[symbol.strip().upper()] = _SymbolState()

    @property
    def symbols(self):
        return tuple(self._states)

    def on_spot_event(
        self, *, symbol, received_at, event_timestamp=None, bid=None, ask=None
    ):
        """Consume one partial or complete quote update; return a new candidate or None."""
        key = str(symbol or "").strip().upper()
        if key not in self._states:
            raise ValueError("symbol is outside the configured stream universe")
        received = _seconds(received_at, "receive timestamp")
        event_time = _seconds(event_timestamp, "broker event timestamp") if event_timestamp is not None else received
        minute = int(event_time // 60) * 60
        state = self._states[key]

        if state.last_event_timestamp is not None and event_time < state.last_event_timestamp:
            # Do not let late packets overwrite newer quotes or candle state.
            return None

        if bid is not None:
            value = float(bid)
            if not isfinite(value) or value <= 0:
                raise ValueError("bid must be finite and positive")
            state.bid = value
            state.bid_received_at = received
            state.bid_event_timestamp = event_time
        if ask is not None:
            value = float(ask)
            if not isfinite(value) or value <= 0:
                raise ValueError("ask must be finite and positive")
            state.ask = value
            state.ask_received_at = received
            state.ask_event_timestamp = event_time
        if bid is None and ask is None:
            return None
        state.last_event_timestamp = event_time

        # Finalise the previous minute on the first event from a newer minute.
        # This includes ask-only events; the next bid opens the new candle.
        if state.candle is not None and minute > state.candle["timestamp"]:
            # Only adjacent-minute rollover proves a completed bar. After a
            # feed gap (weekend, disconnect, or missing minute), discard the
            # stale partial candle rather than recording it as complete.
            if minute == state.candle["timestamp"] + 60:
                completed = dict(state.candle)
                completed["complete"] = True
                if self.on_candle_close is not None:
                    self.on_candle_close({"symbol": key, **completed})
            state.candle = None
            state.emitted_candle = None

        # A candle starts only once a new bid is observed in its minute.
        if state.candle is None:
            if bid is None:
                return None
            state.candle = {
                "timestamp": minute,
                "open": state.bid,
                "high": state.bid,
                "low": state.bid,
                "close": state.bid,
                "ask_open": None,
                "ask_high": None,
                "ask_low": None,
                "ask_close": None,
                "complete": False,
            }
            if (
                state.ask is not None
                and state.ask_event_timestamp is not None
                and int(state.ask_event_timestamp // 60) * 60 == minute
            ):
                state.candle.update({
                    "ask_open": state.ask,
                    "ask_high": state.ask,
                    "ask_low": state.ask,
                    "ask_close": state.ask,
                })
        elif minute < state.candle["timestamp"]:
            return None

        candle = state.candle
        if bid is not None:
            candle["high"] = max(candle["high"], state.bid)
            candle["low"] = min(candle["low"], state.bid)
            candle["close"] = state.bid
        if ask is not None:
            if candle["ask_open"] is None:
                candle["ask_open"] = state.ask
                candle["ask_high"] = state.ask
                candle["ask_low"] = state.ask
                candle["ask_close"] = state.ask
            else:
                candle["ask_high"] = max(candle["ask_high"], state.ask)
                candle["ask_low"] = min(candle["ask_low"], state.ask)
                candle["ask_close"] = state.ask

        if state.emitted_candle == minute:
            return None
        if state.bid is None or state.ask is None:
            return None
        # Partial bid/ask updates can briefly produce a crossed cached quote.
        # Wait for the opposite side to refresh instead of killing the stream.
        if state.bid > state.ask:
            return None
        if state.bid_received_at is None or state.ask_received_at is None:
            return None

        decision = evaluate_intrabar_opportunity(
            symbol=key,
            candle=dict(state.candle),
            bid=state.bid,
            ask=state.ask,
            bid_received_at=state.bid_received_at,
            ask_received_at=state.ask_received_at,
            now_timestamp=received,
            candle_now_timestamp=event_time,
            pip_size=self.pip_sizes[key],
            **self.evaluator_options,
        )
        if decision.get("signal") in {"BUY", "SELL"}:
            state.emitted_candle = minute
            return decision
        return None

    def snapshot(self):
        """Return a safe, serialisable view of current in-memory candle state."""
        result = {}
        for symbol, state in self._states.items():
            result[symbol] = {
                "bid": state.bid,
                "ask": state.ask,
                "bid_received_at": state.bid_received_at,
                "ask_received_at": state.ask_received_at,
                "bid_timestamp": state.bid_event_timestamp,
                "ask_timestamp": state.ask_event_timestamp,
                "candle": dict(state.candle) if state.candle else None,
                "event_timestamp": state.last_event_timestamp,
                "candidate_emitted": state.emitted_candle is not None,
            }
        return result
