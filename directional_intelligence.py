"""Explainable BUY-vs-SELL intelligence for MTF DEMO research.

This layer compares both directions but never filters, sizes, reverses, or submits
an order. Its output is diagnostic until forward outcomes prove an edge.
"""
from math import isfinite

VERSION = "directional-intelligence-0.1"
WEIGHTS = {"H4": 25, "H1": 25, "M15": 15, "structure": 15, "rsi": 10, "location": 10}


def _number(value, label):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
        raise ValueError(f"{label} must be a finite number.")
    return float(value)


def evaluate_directional_intelligence(features_by_timeframe, *, current_signal):
    """Score BUY and SELL evidence independently; never veto the input signal."""
    if current_signal not in {"BUY", "SELL"}:
        raise ValueError("current_signal must be BUY or SELL.")
    if not isinstance(features_by_timeframe, dict):
        raise ValueError("features_by_timeframe must be a mapping.")
    missing = [frame for frame in ("H4", "H1", "M15") if frame not in features_by_timeframe]
    if missing:
        raise ValueError("Missing required timeframes: " + ", ".join(missing))

    scores = {"BUY": 0.0, "SELL": 0.0}
    evidence = {"BUY": [], "SELL": []}

    def award(side, points, reason):
        scores[side] += points
        evidence[side].append(reason)

    for frame in ("H4", "H1", "M15"):
        row = features_by_timeframe[frame]
        if not isinstance(row, dict):
            raise ValueError(f"{frame} features must be a mapping.")
        fast = _number(row.get("ema50"), f"{frame} ema50")
        slow = _number(row.get("ema200"), f"{frame} ema200")
        side = "BUY" if fast > slow else "SELL" if fast < slow else None
        if side:
            award(side, WEIGHTS[frame], f"{frame} EMA50/EMA200 supports {side}.")
        else:
            evidence["BUY"].append(f"{frame} EMA trend is neutral.")
            evidence["SELL"].append(f"{frame} EMA trend is neutral.")

    m15 = features_by_timeframe["M15"]
    rsi = _number(m15.get("rsi14"), "M15 rsi14")
    if not 0 <= rsi <= 100:
        raise ValueError("M15 RSI must be between 0 and 100.")
    if 50 < rsi < 70:
        award("BUY", WEIGHTS["rsi"], "M15 RSI supports bullish momentum.")
    elif 30 < rsi < 50:
        award("SELL", WEIGHTS["rsi"], "M15 RSI supports bearish momentum.")
    elif rsi >= 70:
        award("BUY", 3, "M15 RSI is overbought; bullish continuation is less attractive.")
        award("SELL", 5, "M15 overbought condition adds a cautious reversal warning.")
    elif rsi <= 30:
        award("SELL", 3, "M15 RSI is oversold; bearish continuation is less attractive.")
        award("BUY", 5, "M15 oversold condition adds a cautious reversal warning.")
    else:
        evidence["BUY"].append("M15 RSI is neutral.")
        evidence["SELL"].append("M15 RSI is neutral.")

    structure = (m15.get("market_structure") or {}).get("direction")
    if structure == "BULLISH":
        award("BUY", WEIGHTS["structure"], "M15 swing structure is bullish.")
    elif structure == "BEARISH":
        award("SELL", WEIGHTS["structure"], "M15 swing structure is bearish.")
    elif structure == "RANGE":
        evidence["BUY"].append("M15 swing structure is ranging.")
        evidence["SELL"].append("M15 swing structure is ranging.")
    else:
        raise ValueError("M15 market structure direction is invalid.")

    close = _number(m15.get("last_close"), "M15 last_close")
    ema50 = _number(m15.get("ema50"), "M15 ema50")
    atr = _number(m15.get("atr14"), "M15 atr14")
    if close <= 0 or ema50 <= 0 or atr <= 0:
        raise ValueError("M15 close, EMA50 and ATR must be positive.")
    extension = abs(close - ema50) / atr
    location_side = "BUY" if close > ema50 else "SELL" if close < ema50 else None
    if location_side is None:
        evidence["BUY"].append("Price is exactly at M15 EMA50; location is neutral.")
        evidence["SELL"].append("Price is exactly at M15 EMA50; location is neutral.")
    elif extension <= 1.5:
        award(location_side, WEIGHTS["location"], f"Price location relative to M15 EMA50 supports {location_side}.")
    else:
        award(location_side, 3, f"Price is extended {extension:.2f} ATR from M15 EMA50; continuation is discounted.")
        award("SELL" if location_side == "BUY" else "BUY", 2, "Opposing direction receives a small mean-reversion watch score.")

    scores = {side: round(min(100.0, points), 2) for side, points in scores.items()}
    difference = scores["BUY"] - scores["SELL"]
    margin = abs(difference)
    preferred = "BUY" if difference > 0 else "SELL" if difference < 0 else current_signal
    # A 10-point lead is a research preference, not an execution instruction.
    research_preference = preferred if margin >= 10 else current_signal
    return {
        "version": VERSION,
        "scores": scores,
        "score_difference_buy_minus_sell": round(difference, 2),
        "preferred_direction": research_preference,
        "input_signal": current_signal,
        "input_signal_agrees": research_preference == current_signal,
        "directional_edge": "CLEAR" if margin >= 10 else "CLOSE",
        "evidence": evidence,
        "signal_count_impact": 0,
        "execution_authorized": False,
        "research_only": True,
    }
