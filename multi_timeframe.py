"""Transparent H4/H1/M15 confluence score for the first research strategy.

This produces a research candidate only. The independent risk engine must still
approve a setup, and this module never submits or executes an order.
"""

from math import isfinite


TIMEFRAMES = ("H4", "H1", "M15")
SCORE_WEIGHTS = {
    "h4_trend": 25,
    "h1_trend": 25,
    "m15_trend": 15,
    "m15_momentum": 15,
    "m15_structure": 20,
}


def _valid_number(value, label):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
        raise ValueError(f"{label} must be a finite number.")
    return float(value)


def _direction(features):
    fast = _valid_number(features.get("ema50"), "ema50")
    slow = _valid_number(features.get("ema200"), "ema200")
    if fast > slow:
        return "BUY"
    if fast < slow:
        return "SELL"
    return "FLAT"


def score_multi_timeframe_setup(features_by_timeframe):
    """Score H4/H1 trend agreement with M15 trend, momentum and structure."""
    if not isinstance(features_by_timeframe, dict):
        raise ValueError("features_by_timeframe must be a mapping.")
    missing = [frame for frame in TIMEFRAMES if frame not in features_by_timeframe]
    if missing:
        raise ValueError("Missing required timeframes: " + ", ".join(missing))

    h4 = features_by_timeframe["H4"]
    h1 = features_by_timeframe["H1"]
    m15 = features_by_timeframe["M15"]
    if not all(isinstance(row, dict) for row in (h4, h1, m15)):
        raise ValueError("Each timeframe feature set must be a mapping.")

    h4_direction = _direction(h4)
    h1_direction = _direction(h1)
    m15_direction = _direction(m15)
    if h4_direction != h1_direction or h4_direction == "FLAT":
        return {
            "direction": "WAIT",
            "score": 0,
            "classification": "REJECT",
            "ready_for_risk_review": False,
            "reasons": ["H4 and H1 trend are not aligned."],
            "timeframes": {"H4": h4_direction, "H1": h1_direction, "M15": m15_direction},
            "strategy_version": "mtf-confluence-0.2",
        }

    direction = h4_direction
    # M15 EMA disagreement is a scored pullback warning, not an automatic
    # zero-score veto. A conflicting M15 trend can reach risk review only when
    # BOTH directional momentum and market structure independently confirm
    # the aligned H4/H1 direction. The risk engine still performs final checks.
    score = SCORE_WEIGHTS["h4_trend"] + SCORE_WEIGHTS["h1_trend"]
    reasons = ["H4 and H1 trends agree on " + direction + "."]

    if m15_direction == direction:
        score += SCORE_WEIGHTS["m15_trend"]
        reasons.append("M15 EMA50/EMA200 agrees with the higher-timeframe trend.")
    else:
        reasons.append("M15 EMA trend conflicts; momentum and structure must both confirm before risk review.")

    rsi = _valid_number(m15.get("rsi14"), "M15 rsi14")
    momentum_ok = (50.0 < rsi < 70.0) if direction == "BUY" else (30.0 < rsi < 50.0)
    if momentum_ok:
        score += SCORE_WEIGHTS["m15_momentum"]
        reasons.append("M15 RSI is inside the directional momentum band.")
    else:
        reasons.append("M15 RSI is outside the directional momentum band.")

    structure = (m15.get("market_structure") or {}).get("direction")
    wanted_structure = "BULLISH" if direction == "BUY" else "BEARISH"
    if structure == wanted_structure:
        score += SCORE_WEIGHTS["m15_structure"]
        reasons.append("M15 market structure confirms the direction.")
    else:
        reasons.append("M15 market structure does not confirm the direction.")

    if score < 60:
        classification = "REJECT"
    elif score < 70:
        classification = "WATCH"
    elif score < 80:
        classification = "CANDIDATE"
    else:
        classification = "STRONG"

    conflict_confirmed = m15_direction == direction or (
        momentum_ok and structure == wanted_structure
    )
    risk_review_threshold = 70 if m15_direction == direction else 75

    return {
        "direction": direction,
        "score": score,
        "classification": classification,
        "ready_for_risk_review": conflict_confirmed and score >= risk_review_threshold,
        "reasons": reasons,
        "timeframes": {"H4": h4_direction, "H1": h1_direction, "M15": m15_direction},
        "strategy_version": "mtf-confluence-0.2",
    }
