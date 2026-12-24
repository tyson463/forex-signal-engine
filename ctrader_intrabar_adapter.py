"""Read-only adapter from cTrader ProtoOASpotEvent messages to the M1 stream.

This adapter is intentionally transport-agnostic: a persistent cTrader client
can call handle_event from its message callback. It never submits orders.
"""
from __future__ import annotations

import time

from ctrader_spot_prices import _price_from_relative, _timestamp_seconds
from m1_intrabar_stream import M1IntrabarStream


class CTraderIntrabarAdapter:
    def __init__(self, *, account_id, symbols, stream, on_candidate=None):
        if isinstance(account_id, bool) or not isinstance(account_id, int) or account_id <= 0:
            raise ValueError("a verified DEMO account ID is required")
        if not isinstance(stream, M1IntrabarStream):
            raise ValueError("an M1IntrabarStream instance is required")
        if not isinstance(symbols, dict) or not symbols:
            raise ValueError("a broker symbol map is required")
        self.account_id = account_id
        self.stream = stream
        self.on_candidate = on_candidate
        self.symbols_by_id = {}
        for symbol, metadata in symbols.items():
            key = str(symbol).strip().upper()
            if key not in stream.symbols:
                raise ValueError(f"{key} is not configured in the M1 stream")
            if not isinstance(metadata, dict):
                raise ValueError("symbol metadata must be a mapping")
            symbol_id = metadata.get("symbol_id")
            digits = metadata.get("digits")
            if isinstance(symbol_id, bool) or not isinstance(symbol_id, int) or symbol_id <= 0:
                raise ValueError(f"invalid broker symbol ID for {key}")
            if isinstance(digits, bool) or not isinstance(digits, int) or not 0 <= digits <= 10:
                raise ValueError(f"invalid broker price precision for {key}")
            if symbol_id in self.symbols_by_id:
                raise ValueError("broker symbol IDs must be unique")
            self.symbols_by_id[symbol_id] = {"symbol": key, "digits": digits}

    @staticmethod
    def _has_field(event, field):
        try:
            return bool(event.HasField(field))
        except (AttributeError, ValueError, TypeError):
            value = getattr(event, field, None)
            return value not in (None, 0, "")

    def handle_event(self, event, *, received_at=None):
        """Consume one cTrader spot event; return candidate or None."""
        account = getattr(event, "ctidTraderAccountId", None)
        if account != self.account_id:
            return None
        symbol_id = getattr(event, "symbolId", None)
        metadata = self.symbols_by_id.get(symbol_id)
        if metadata is None:
            return None
        timestamp = _timestamp_seconds(getattr(event, "timestamp", None))
        if timestamp is None or timestamp <= 0:
            return None
        digits = metadata["digits"]
        bid = _price_from_relative(event.bid, digits) if self._has_field(event, "bid") else None
        ask = _price_from_relative(event.ask, digits) if self._has_field(event, "ask") else None
        if bid is None and ask is None:
            return None
        received = time.time() if received_at is None else float(received_at)
        candidate = self.stream.on_spot_event(
            symbol=metadata["symbol"],
            received_at=received,
            event_timestamp=timestamp,
            bid=bid,
            ask=ask,
        )
        if candidate is not None and self.on_candidate is not None:
            self.on_candidate(dict(candidate))
        return candidate
