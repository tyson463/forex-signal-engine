"""Read-only cTrader historical trendbar request and decoding helpers.

All timestamps returned by cTrader are nominal bar-start times in UTC minutes.
Only fully closed bars are exposed to strategy code.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

from ctrader_auth import CTraderAuthError


PERIOD_SECONDS = {"M1": 60, "M5": 300, "M15": 900, "H1": 3600, "H4": 14400}
MAX_BARS = 500


def build_trendbars_request(account_id: int, symbol_id: int, period: str,
                            *, count: int = 250, to_timestamp_ms: int | None = None,
                            from_timestamp_ms: int | None = None):
    """Build a bounded historical request for an already verified DEMO account."""
    if isinstance(account_id, bool) or not isinstance(account_id, int) or account_id <= 0:
        raise CTraderAuthError("A positive demo account ID is required.")
    if isinstance(symbol_id, bool) or not isinstance(symbol_id, int) or symbol_id <= 0:
        raise CTraderAuthError("A positive broker symbol ID is required.")
    if period not in PERIOD_SECONDS:
        raise CTraderAuthError("Only M1, M5, M15, H1 and H4 trendbars are supported.")
    if isinstance(count, bool) or not isinstance(count, int) or not 200 <= count <= MAX_BARS:
        raise CTraderAuthError("Historical candle count must be between 200 and 500.")
    if to_timestamp_ms is None:
        to_timestamp_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    if isinstance(to_timestamp_ms, bool) or not isinstance(to_timestamp_ms, int) or to_timestamp_ms <= 0:
        raise CTraderAuthError("A valid UTC millisecond timestamp is required.")

    if from_timestamp_ms is None:
        from_timestamp_ms = to_timestamp_ms - (count * PERIOD_SECONDS[period] * 1000)
    if (isinstance(from_timestamp_ms, bool) or not isinstance(from_timestamp_ms, int)
            or from_timestamp_ms <= 0 or from_timestamp_ms >= to_timestamp_ms):
        raise CTraderAuthError("Historical candle fromTimestamp must be positive and earlier than toTimestamp.")

    try:
        from ctrader_open_api.messages.OpenApiMessages_pb2 import ProtoOAGetTrendbarsReq
        from ctrader_open_api.messages.OpenApiModelMessages_pb2 import ProtoOATrendbarPeriod
        request = ProtoOAGetTrendbarsReq()
        request.ctidTraderAccountId = account_id
        request.symbolId = symbol_id
        request.period = ProtoOATrendbarPeriod.Value(period)
        request.toTimestamp = to_timestamp_ms
        request.fromTimestamp = from_timestamp_ms
        request.count = count
        return request
    except ImportError as exc:
        raise CTraderAuthError("Install the official cTrader Open API SDK.") from exc
    except (ValueError, TypeError, AttributeError) as exc:
        raise CTraderAuthError("The cTrader SDK does not support the requested trendbar period.") from exc


def decode_trendbars(response, *, digits: int, period: str,
                      now_timestamp_ms: int | None = None):
    """Decode cTrader relative prices and return chronologically ordered closed OHLC bars."""
    if period not in PERIOD_SECONDS:
        raise CTraderAuthError("Unsupported trendbar period.")
    if isinstance(digits, bool) or not isinstance(digits, int) or not 0 <= digits <= 10:
        raise CTraderAuthError("Broker returned invalid symbol price precision.")
    if now_timestamp_ms is None:
        now_timestamp_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    if isinstance(now_timestamp_ms, bool) or not isinstance(now_timestamp_ms, int) or now_timestamp_ms <= 0:
        raise CTraderAuthError("A valid UTC millisecond timestamp is required.")

    quantum = Decimal(1).scaleb(-digits)
    seconds = PERIOD_SECONDS[period]
    bars_by_timestamp = {}
    try:
        for item in response.trendbar:
            timestamp = int(item.utcTimestampInMinutes) * 60
            # cTrader reports the nominal start of each bar. Exclude the still-forming bar.
            if timestamp <= 0 or (timestamp + seconds) * 1000 > now_timestamp_ms:
                continue
            low_raw = int(item.low)
            values = {
                "low": low_raw,
                "open": low_raw + int(item.deltaOpen),
                "close": low_raw + int(item.deltaClose),
                "high": low_raw + int(item.deltaHigh),
            }
            prices = {key: float((Decimal(value) / Decimal(100000)).quantize(quantum))
                      for key, value in values.items()}
            if any(value <= 0 for value in prices.values()):
                continue
            if prices["low"] > min(prices["open"], prices["close"]) or prices["high"] < max(prices["open"], prices["close"]):
                continue
            if prices["high"] < prices["low"]:
                continue
            bars_by_timestamp[timestamp] = {
                "timestamp": timestamp, **prices,
                "volume": int(getattr(item, "volume", 0) or 0),
                "complete": True,
            }
    except (AttributeError, TypeError, ValueError, OverflowError, InvalidOperation) as exc:
        raise CTraderAuthError("cTrader returned malformed historical trendbar data.") from exc

    return [bars_by_timestamp[key] for key in sorted(bars_by_timestamp)]
