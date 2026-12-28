"""Generate auditable, next-bar research candidates from completed OHLC candles.

Signals use data through a completed bar and enter at the following bar open.
This module is research-only and never connects to a broker.
"""
from __future__ import annotations

from math import isfinite


VERSION = "candidate-generator-0.5-opportunity-attribution"
MIN_HISTORY = 60
MAX_SPREAD_TO_ATR = 0.20
STOP_ATR = 1.5
TARGET_R = 1.5
MAX_ENTRY_GAP_ATR = 0.25


def _finite(value, label):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
        raise ValueError(f"{label} must be a finite number")
    return float(value)


def _ema(values, period):
    alpha = 2.0 / (period + 1.0)
    result = sum(values[:period]) / period
    for value in values[period:]:
        result = alpha * value + (1.0 - alpha) * result
    return result


def _atr(rows, period):
    ranges = []
    previous = None
    for row in rows[-(period + 1):]:
        tr = row["high"] - row["low"]
        if previous is not None:
            tr = max(tr, abs(row["high"] - previous), abs(row["low"] - previous))
        ranges.append(tr)
        previous = row["close"]
    return sum(ranges[-period:]) / period


def _rsi(closes, period=14):
    changes = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    recent = changes[-period:]
    gains = [max(change, 0.0) for change in recent]
    losses = [max(-change, 0.0) for change in recent]
    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period
    if avg_loss == 0:
        return 100.0 if avg_gain else 50.0
    return 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)


def _validate(candles, timeframe_seconds):
    if not isinstance(candles, (list, tuple)) or len(candles) < MIN_HISTORY + 1:
        raise ValueError(f"At least {MIN_HISTORY + 1} candles are required")
    if (isinstance(timeframe_seconds, bool) or not isinstance(timeframe_seconds, int)
            or timeframe_seconds <= 0):
        raise ValueError("timeframe_seconds must be a positive integer")
    rows = []
    previous = None
    for index, candle in enumerate(candles):
        if not isinstance(candle, dict) or candle.get("complete") is not True:
            raise ValueError(f"candle {index} must be completed")
        row = {"timestamp": _finite(candle.get("timestamp"), f"candle {index} timestamp")}
        for key in ("open", "high", "low", "close"):
            row[key] = _finite(candle.get(key), f"candle {index} {key}")
        if row["timestamp"] <= 0 or min(row[k] for k in ("open", "high", "low", "close")) <= 0:
            raise ValueError(f"candle {index} has non-positive values")
        if row["high"] < max(row["open"], row["close"], row["low"]):
            raise ValueError(f"candle {index} has inconsistent high")
        if row["low"] > min(row["open"], row["close"], row["high"]):
            raise ValueError(f"candle {index} has inconsistent low")
        if previous is not None and row["timestamp"] - previous != timeframe_seconds:
            raise ValueError("candles must be contiguous at the requested timeframe")
        previous = row["timestamp"]
        rows.append(row)
    return rows


def _context_features(history, *, atr, atr_slow, ema20, ema50, rsi):
    """Build causal, normalized context features from completed bars only."""
    from datetime import datetime, timezone

    closes = [row["close"] for row in history]
    previous_ema20 = (
        _ema(closes[:-5][-80:], 20) if len(closes) >= 25 else ema20
    )
    path = sum(
        abs(closes[index] - closes[index - 1])
        for index in range(max(1, len(closes) - 10), len(closes))
    )
    net_move = abs(closes[-1] - closes[max(0, len(closes) - 10)])
    efficiency = net_move / path if path > 0 else 0.0

    latest = history[-1]
    span = max(latest["high"] - latest["low"], 1e-12)
    body = latest["close"] - latest["open"]
    upper_wick = latest["high"] - max(latest["open"], latest["close"])
    lower_wick = min(latest["open"], latest["close"]) - latest["low"]
    range_high = max(row["high"] for row in history[-20:])
    range_low = min(row["low"] for row in history[-20:])
    range_width = max(range_high - range_low, 1e-12)
    timestamp = int(latest["timestamp"])
    dt = datetime.fromtimestamp(timestamp, tz=timezone.utc)

    return {
        "atr_price": atr,
        "atr_fast_to_slow_ratio": atr / atr_slow if atr_slow > 0 else 0.0,
        "ema_separation_atr": (ema20 - ema50) / atr if atr > 0 else 0.0,
        "ema20_slope_5bar_atr": (ema20 - previous_ema20) / atr if atr > 0 else 0.0,
        "directional_efficiency_10bar": min(1.0, max(0.0, efficiency)),
        "rsi14": rsi,
        "close_position_20bar_range": min(
            1.0, max(0.0, (closes[-1] - range_low) / range_width)
        ),
        "body_to_range": abs(body) / span,
        "upper_wick_to_range": upper_wick / span,
        "lower_wick_to_range": lower_wick / span,
        "candle_direction": "UP" if body > 0 else "DOWN" if body < 0 else "FLAT",
        "utc_hour": dt.hour,
        "utc_weekday": dt.weekday(),
    }


def _session_opening_ranges(rows, timeframe_seconds):
    """Pre-index completed UTC session ranges once; lookup is constant-time."""
    ranges = {}
    for row in rows:
        timestamp = int(row["timestamp"])
        day_start = timestamp - timestamp % 86400
        seconds_of_day = timestamp - day_start
        for session_name, start_hour, end_hour in (("LONDON", 7, 10), ("NEW_YORK", 13, 16)):
            start = start_hour * 3600
            end = end_hour * 3600
            if start <= seconds_of_day < end:
                key = (day_start, session_name)
                current = ranges.get(key)
                if current is None:
                    ranges[key] = [1, row["high"], row["low"], timestamp]
                else:
                    current[0] += 1
                    current[1] = max(current[1], row["high"])
                    current[2] = min(current[2], row["low"])
                    current[3] = timestamp
    return ranges


def generate_research_candidates(candles, *, symbol, timeframe_seconds,
                                 pip_size, spread_pips, max_holding_bars=16,
                                 spread_pips_by_utc_hour=None):
    """Generate trend pullback, range reversal and breakout hypotheses.

    entry_index is the actual next-bar entry index; signal_index is the bar
    whose completed data generated the signal. The simulator evaluates the
    entry bar's post-open high/low, avoiding a one-bar execution delay.
    """
    if not isinstance(symbol, str) or not symbol.strip():
        raise ValueError("symbol is required")
    pip = _finite(pip_size, "pip_size")
    spread = _finite(spread_pips, "spread_pips")
    if pip <= 0 or spread < 0:
        raise ValueError("pip_size must be positive and spread_pips non-negative")
    hourly_spreads = {}
    if spread_pips_by_utc_hour is not None:
        if not isinstance(spread_pips_by_utc_hour, dict):
            raise ValueError("spread_pips_by_utc_hour must be a mapping")
        for raw_hour, raw_spread in spread_pips_by_utc_hour.items():
            if isinstance(raw_hour, bool):
                raise ValueError("UTC spread hour must be an integer from 0 to 23")
            try:
                hour = int(raw_hour)
            except (TypeError, ValueError) as exc:
                raise ValueError("UTC spread hour must be an integer from 0 to 23") from exc
            if str(hour) != str(raw_hour) and not isinstance(raw_hour, int):
                raise ValueError("UTC spread hour must be an integer from 0 to 23")
            value = _finite(raw_spread, "hourly spread_pips")
            if not 0 <= hour <= 23 or value < 0:
                raise ValueError("UTC spread hour must be 0..23 and hourly spread must be non-negative")
            hourly_spreads[hour] = value
    if (isinstance(max_holding_bars, bool) or not isinstance(max_holding_bars, int)
            or max_holding_bars < 1):
        raise ValueError("max_holding_bars must be a positive integer")

    rows = _validate(candles, timeframe_seconds)
    session_ranges = _session_opening_ranges(rows, timeframe_seconds)
    candidates = []
    rejections = []
    for signal_index in range(MIN_HISTORY, len(rows) - 1):
        # Every indicator and hypothesis below needs at most the latest 100 bars.
        # Keeping a rolling causal window avoids copying the entire prefix per bar.
        history = rows[max(0, signal_index - 99):signal_index + 1]
        signal_bar = history[-1]
        entry_bar = rows[signal_index + 1]
        from datetime import datetime, timezone
        utc_hour = datetime.fromtimestamp(entry_bar["timestamp"], tz=timezone.utc).hour
        spread = hourly_spreads.get(utc_hour, float(spread_pips))
        closes = [row["close"] for row in history]
        atr = _atr(history, 14)
        atr_slow = _atr(history, 40)
        if atr <= 0 or atr_slow <= 0:
            continue
        ema20 = _ema(closes[-80:], 20)
        ema50 = _ema(closes[-100:], 50)
        rsi = _rsi(closes)
        context = _context_features(
            history, atr=atr, atr_slow=atr_slow,
            ema20=ema20, ema50=ema50, rsi=rsi,
        )
        prior = history[-21:-1]
        prior_high = max(row["high"] for row in prior)
        prior_low = min(row["low"] for row in prior)
        close = signal_bar["close"]

        hypotheses = []
        if (ema20 > ema50 and close > ema50
                and signal_bar["low"] <= ema20 + 0.15 * atr and close > ema20):
            hypotheses.append(("trend_pullback", "BUY"))
        if (ema20 < ema50 and close < ema50
                and signal_bar["high"] >= ema20 - 0.15 * atr and close < ema20):
            hypotheses.append(("trend_pullback", "SELL"))

        if close > prior_high and (close - prior_high) / atr <= 0.50:
            hypotheses.append(("range_breakout", "BUY"))
        if close < prior_low and (prior_low - close) / atr <= 0.50:
            hypotheses.append(("range_breakout", "SELL"))

        compression = atr / atr_slow <= 0.80
        if compression and close > prior_high and (close - prior_high) / atr <= 0.50:
            hypotheses.append(("volatility_expansion_breakout", "BUY"))
        if compression and close < prior_low and (prior_low - close) / atr <= 0.50:
            hypotheses.append(("volatility_expansion_breakout", "SELL"))

        # Failed-auction reversal: sweep a recent extreme, then close back inside.
        candle_span = max(signal_bar["high"] - signal_bar["low"], 1e-12)
        upper_wick = signal_bar["high"] - max(signal_bar["open"], close)
        lower_wick = min(signal_bar["open"], close) - signal_bar["low"]
        close_location = (close - signal_bar["low"]) / candle_span
        if (signal_bar["high"] > prior_high + 0.05 * atr
                and close < prior_high and upper_wick / candle_span >= 0.30
                and close_location <= 0.55):
            hypotheses.append(("liquidity_sweep_reversal", "SELL"))
        if (signal_bar["low"] < prior_low - 0.05 * atr
                and close > prior_low and lower_wick / candle_span >= 0.30
                and close_location >= 0.45):
            hypotheses.append(("liquidity_sweep_reversal", "BUY"))

        # Impulse continuation: large body closes near its extreme with trend alignment.
        body = close - signal_bar["open"]
        body_strength = abs(body) / atr
        if (body > 0 and body_strength >= 1.0
                and body / candle_span >= 0.65 and close_location >= 0.80
                and ema20 > ema50 and close > ema20):
            hypotheses.append(("impulse_continuation", "BUY"))
        if (body < 0 and body_strength >= 1.0
                and -body / candle_span >= 0.65 and close_location <= 0.20
                and ema20 < ema50 and close < ema20):
            hypotheses.append(("impulse_continuation", "SELL"))

        # Confirmed inside-bar break: mother and inside bars precede the breakout close.
        if len(history) >= 3:
            mother, inside = history[-3], history[-2]
            inside_bar = inside["high"] <= mother["high"] and inside["low"] >= mother["low"]
            if inside_bar and close > mother["high"] and close_location >= 0.65:
                hypotheses.append(("inside_bar_breakout", "BUY"))
            if inside_bar and close < mother["low"] and close_location <= 0.35:
                hypotheses.append(("inside_bar_breakout", "SELL"))

        # Three-bar directional drive: ordered closes plus a meaningful move.
        if len(history) >= 4:
            drive = history[-3:]
            up_drive = all(drive[j]["close"] > drive[j - 1]["close"] for j in (1, 2))
            down_drive = all(drive[j]["close"] < drive[j - 1]["close"] for j in (1, 2))
            drive_move = drive[-1]["close"] - drive[0]["open"]
            if up_drive and drive_move >= 1.2 * atr and ema20 > ema50 and close > ema20:
                hypotheses.append(("three_bar_momentum", "BUY"))
            if down_drive and -drive_move >= 1.2 * atr and ema20 < ema50 and close < ema20:
                hypotheses.append(("three_bar_momentum", "SELL"))

        # EMA reclaim: cross the dynamic mean with trend support and moderate RSI.
        if len(history) >= 22:
            prior_ema20 = _ema(closes[:-1][-80:], 20)
            if (history[-2]["close"] <= prior_ema20 and close > ema20
                    and signal_bar["close"] > signal_bar["open"]
                    and close > ema50 and 45 <= rsi <= 68):
                hypotheses.append(("ema_reclaim", "BUY"))
            if (history[-2]["close"] >= prior_ema20 and close < ema20
                    and signal_bar["close"] < signal_bar["open"]
                    and close < ema50 and 32 <= rsi <= 55):
                hypotheses.append(("ema_reclaim", "SELL"))

        # RSI divergence: confirmed local pivots, followed by a price-action trigger.
        if len(history) >= 25:
            window = history[-25:]
            lows = [i for i in range(1, len(window) - 1)
                    if window[i]["low"] <= window[i - 1]["low"]
                    and window[i]["low"] < window[i + 1]["low"]]
            highs = [i for i in range(1, len(window) - 1)
                     if window[i]["high"] >= window[i - 1]["high"]
                     and window[i]["high"] > window[i + 1]["high"]]
            if len(lows) >= 2:
                first, second = lows[-2], lows[-1]
                if second - first >= 3:
                    window_offset = len(history) - len(window)
                    # RSI at each pivot must use the full causal history up to
                    # that pivot, not a truncated 25-bar window. Truncation can
                    # leave fewer than 14 changes and distort RSI divergence.
                    first_rsi = _rsi(closes[:window_offset + first + 1])
                    second_rsi = _rsi(closes[:window_offset + second + 1])
                    if (window[second]["low"] < window[first]["low"]
                            and second_rsi >= first_rsi + 3
                            and close > history[-2]["high"]):
                        hypotheses.append(("rsi_divergence_reversal", "BUY"))
            if len(highs) >= 2:
                first, second = highs[-2], highs[-1]
                if second - first >= 3:
                    window_offset = len(history) - len(window)
                    # RSI at each pivot must use the full causal history up to
                    # that pivot, not a truncated 25-bar window. Truncation can
                    # leave fewer than 14 changes and distort RSI divergence.
                    first_rsi = _rsi(closes[:window_offset + first + 1])
                    second_rsi = _rsi(closes[:window_offset + second + 1])
                    if (window[second]["high"] > window[first]["high"]
                            and second_rsi <= first_rsi - 3
                            and close < history[-2]["low"]):
                        hypotheses.append(("rsi_divergence_reversal", "SELL"))

        range_high = max(row["high"] for row in history[-30:])
        range_low = min(row["low"] for row in history[-30:])
        range_width_atr = (range_high - range_low) / atr
        if range_width_atr <= 8.0 and rsi <= 30 and close <= range_low + 0.20 * atr:
            hypotheses.append(("range_reversion", "BUY"))
        if range_width_atr <= 8.0 and rsi >= 70 and close >= range_high - 0.20 * atr:
            hypotheses.append(("range_reversion", "SELL"))

        # ATR-extension snapback: large displacement from causal EMA20 followed by
        # a close back toward the mean. A separate lab family from RSI/range-edge reversion.
        ema_extension_atr = (close - ema20) / atr
        previous_close = history[-2]["close"]
        if (ema_extension_atr <= -1.8 and close > signal_bar["open"]
                and close > previous_close and close_location >= 0.55):
            hypotheses.append(("atr_extension_snapback", "BUY"))
        if (ema_extension_atr >= 1.8 and close < signal_bar["open"]
                and close < previous_close and close_location <= 0.45):
            hypotheses.append(("atr_extension_snapback", "SELL"))

        # Session opening-range breakout: full completed London/NY range required;
        # only the first close through a boundary in the next four hours qualifies.
        signal_timestamp = int(signal_bar["timestamp"])
        day_start = signal_timestamp - signal_timestamp % 86400
        previous_close = history[-2]["close"]
        for session_name, start_hour, end_hour in (("LONDON", 7, 10), ("NEW_YORK", 13, 16)):
            range_end = day_start + end_hour * 3600
            expected_bars = (end_hour - start_hour) * 3600 // timeframe_seconds
            session_range = session_ranges.get((day_start, session_name))
            if (session_range is None or session_range[0] != expected_bars
                    or session_range[3] + timeframe_seconds != range_end
                    or not (range_end <= signal_timestamp < range_end + 4 * 3600)):
                continue
            opening_high = session_range[1]
            opening_low = session_range[2]
            if (close > opening_high + 0.05 * atr and previous_close <= opening_high
                    and close > signal_bar["open"] and close_location >= 0.70):
                hypotheses.append((f"session_opening_range_breakout_{session_name.lower()}", "BUY"))
            if (close < opening_low - 0.05 * atr and previous_close >= opening_low
                    and close < signal_bar["open"] and close_location <= 0.30):
                hypotheses.append((f"session_opening_range_breakout_{session_name.lower()}", "SELL"))

        # "Satan" lab: deliberately demanding experimental setups, not production signals.
        # Displacement -> controlled retracement -> continuation confirmation.
        if len(history) >= 3:
            impulse, retrace = history[-3], history[-2]
            impulse_body = impulse["close"] - impulse["open"]
            impulse_size = abs(impulse_body) / atr
            impulse_span = max(impulse["high"] - impulse["low"], 1e-12)
            retrace_depth = (
                (impulse["close"] - retrace["low"]) / max(abs(impulse_body), 1e-12)
                if impulse_body > 0 else
                (retrace["high"] - impulse["close"]) / max(abs(impulse_body), 1e-12)
            )
            if (impulse_body > 0 and impulse_size >= 1.35
                    and impulse_body / impulse_span >= 0.65
                    and 0.20 <= retrace_depth <= 0.65
                    and close > retrace["high"] and close > signal_bar["open"]
                    and ema20 > ema50 and context["directional_efficiency_10bar"] >= 0.45):
                hypotheses.append(("satan_displacement_retest", "BUY"))
            if (impulse_body < 0 and impulse_size >= 1.35
                    and -impulse_body / impulse_span >= 0.65
                    and 0.20 <= retrace_depth <= 0.65
                    and close < retrace["low"] and close < signal_bar["open"]
                    and ema20 < ema50 and context["directional_efficiency_10bar"] >= 0.45):
                hypotheses.append(("satan_displacement_retest", "SELL"))

        # Strong directional acceleration: aligned EMA slope, efficient path,
        # expanding ATR and a close at the outer 15% of the signal candle.
        if (context["atr_fast_to_slow_ratio"] >= 1.10
                and context["directional_efficiency_10bar"] >= 0.72
                and context["ema20_slope_5bar_atr"] >= 0.20
                and ema20 > ema50 and close > ema20
                and close_location >= 0.85 and 52 <= rsi <= 78):
            hypotheses.append(("satan_trend_acceleration", "BUY"))
        if (context["atr_fast_to_slow_ratio"] >= 1.10
                and context["directional_efficiency_10bar"] >= 0.72
                and context["ema20_slope_5bar_atr"] <= -0.20
                and ema20 < ema50 and close < ema20
                and close_location <= 0.15 and 22 <= rsi <= 48):
            hypotheses.append(("satan_trend_acceleration", "SELL"))

        # Two-stage failed-break reclaim: previous bar closes beyond the prior
        # range, current bar rejects it and closes decisively back inside.
        if len(history) >= 22:
            trap_range = history[-22:-2]
            trap_high = max(row["high"] for row in trap_range)
            trap_low = min(row["low"] for row in trap_range)
            failed_up = (history[-2]["close"] > trap_high
                         and close < trap_high and close < signal_bar["open"]
                         and close_location <= 0.35)
            failed_down = (history[-2]["close"] < trap_low
                           and close > trap_low and close > signal_bar["open"]
                           and close_location >= 0.65)
            if failed_up:
                hypotheses.append(("satan_failed_break_reclaim", "SELL"))
            if failed_down:
                hypotheses.append(("satan_failed_break_reclaim", "BUY"))

        entry = entry_bar["open"]
        candidate_regime = (
            "VOLATILITY_COMPRESSION" if compression else
            "TREND" if abs(ema20 - ema50) / atr >= 0.5 else "RANGE_OR_MIXED"
        )
        utc_session = (
            "ASIA" if utc_hour < 7 else
            "LONDON" if utc_hour < 13 else
            "NEW_YORK" if utc_hour < 21 else "ROLLOVER"
        )
        spread_to_atr = spread * pip / atr
        for strategy, direction in hypotheses:
            # Evaluate the suppressor against each already-identified desired
            # strategy opportunity. This preserves the same cost threshold while
            # making rejected opportunities attributable to strategy/direction.
            if spread_to_atr > MAX_SPREAD_TO_ATR:
                rejections.append({
                    "reason": "spread_to_atr_exceeded", "symbol": symbol.upper(),
                    "strategy": strategy, "direction": direction,
                    "regime": candidate_regime, "utc_session": utc_session,
                    "utc_hour": utc_hour, "entry_timestamp": int(entry_bar["timestamp"]),
                    "spread_pips": spread, "atr_price": atr,
                    "spread_to_atr": round(spread_to_atr, 8),
                    "threshold": MAX_SPREAD_TO_ATR,
                })
                continue
            adverse_gap = entry - close if direction == "BUY" else close - entry
            if adverse_gap > MAX_ENTRY_GAP_ATR * atr:
                rejections.append({"reason": "adverse_entry_gap_exceeded", "symbol": symbol.upper(),
                                   "strategy": strategy, "direction": direction,
                                   "regime": candidate_regime, "utc_session": utc_session,
                                   "utc_hour": utc_hour,
                                   "entry_timestamp": int(entry_bar["timestamp"]),
                                   "adverse_gap_atr": adverse_gap / atr})
                continue
            risk = STOP_ATR * atr
            stop = entry - risk if direction == "BUY" else entry + risk
            target_distance = risk * TARGET_R
            target = entry + target_distance if direction == "BUY" else entry - target_distance
            candidates.append({
                "strategy": strategy,
                "strategy_version": (f"{VERSION}:{strategy}:0.1" if strategy.startswith("satan_") else VERSION),
                "symbol": symbol.upper(),
                "regime": candidate_regime,
                "utc_session": utc_session,
                "direction": direction,
                "signal_index": signal_index,
                "signal_timestamp": int(signal_bar["timestamp"]),
                "entry_index": signal_index + 1,
                "entry_bar_index": signal_index + 1,
                "entry_timestamp": int(entry_bar["timestamp"]),
                "entry_price": entry,
                "stop_price": stop,
                "target_price": target,
                "atr_at_signal": atr,
                "rsi_at_signal": rsi,
                "market_context": context,
                "ema20_at_signal": ema20,
                "ema50_at_signal": ema50,
                "spread_pips": spread,
                "costs_pips": spread,
                "max_holding_bars": max_holding_bars,
                "independence_group": f"{symbol.upper()}|{timeframe_seconds}|{int(entry_bar['timestamp'])}",
                "research_only": True,
                "execution_enabled": False,
                "orders_submitted": False,
            })

    return {
        "generator_version": VERSION,
        "candidate_count": len(candidates),
        "candidates": candidates,
        "rejected_candidate_count": len(rejections),
        "rejections": rejections,
        "research_only": True,
        "execution_enabled": False,
        "orders_submitted": False,
    }
