"""Research-only FX session and scheduled-event context annotator.

Session windows are supplied by the caller in UTC and must be refreshed for
DST changes. Event timestamps must come from a trusted calendar provider.
This module annotates risk context only; it never blocks or submits trades.
"""
from __future__ import annotations

from math import isfinite


def assess_session_event_context(
    *,
    timestamp_utc,
    symbol,
    session_windows,
    events,
    before_event_minutes=30,
    after_event_minutes=20,
):
    if isinstance(timestamp_utc, bool) or not isinstance(timestamp_utc, (int, float)) or not isfinite(float(timestamp_utc)):
        raise ValueError("timestamp_utc must be a finite Unix timestamp.")
    if not isinstance(symbol, str) or len(symbol) != 6 or not symbol.isalpha():
        raise ValueError("symbol must be a six-letter FX pair.")
    for name, value in (
        ("before_event_minutes", before_event_minutes),
        ("after_event_minutes", after_event_minutes),
    ):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"{name} must be a non-negative integer.")
    if not isinstance(session_windows, (list, tuple)) or not isinstance(events, (list, tuple)):
        raise ValueError("session_windows and events must be lists or tuples.")

    utc = float(timestamp_utc)
    minute_of_day = int((utc % 86400) // 60)
    active_sessions = []
    for window in session_windows:
        if not isinstance(window, dict):
            raise ValueError("Each session window must be a dictionary.")
        name = window.get("name")
        start = window.get("start_minute_utc")
        end = window.get("end_minute_utc")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Session window name is required.")
        if any(isinstance(v, bool) or not isinstance(v, int) or not 0 <= v < 1440 for v in (start, end)):
            raise ValueError("Session boundaries must be UTC minutes in [0, 1439].")
        active = (start <= minute_of_day < end) if start < end else (
            minute_of_day >= start or minute_of_day < end
        )
        if active:
            active_sessions.append(name)

    pair_currencies = {symbol[:3].upper(), symbol[3:].upper()}
    relevant_events = []
    for event in events:
        if not isinstance(event, dict):
            raise ValueError("Each event must be a dictionary.")
        stamp = event.get("timestamp_utc")
        currency = event.get("currency")
        impact = str(event.get("impact", "")).upper()
        if isinstance(stamp, bool) or not isinstance(stamp, (int, float)) or not isfinite(float(stamp)):
            raise ValueError("Event timestamp must be finite and numeric.")
        if not isinstance(currency, str) or len(currency) != 3 or not currency.isalpha():
            raise ValueError("Event currency must be a three-letter code.")
        if impact not in {"LOW", "MEDIUM", "HIGH"}:
            raise ValueError("Event impact must be LOW, MEDIUM or HIGH.")
        if currency.upper() not in pair_currencies:
            continue
        delta_minutes = (float(stamp) - utc) / 60.0
        if -after_event_minutes <= delta_minutes <= before_event_minutes and impact == "HIGH":
            relevant_events.append({
                "currency": currency.upper(),
                "impact": impact,
                "minutes_until": round(delta_minutes, 2),
                "event_id": str(event.get("event_id", ""))[:80],
            })

    relevant_events.sort(key=lambda item: abs(item["minutes_until"]))
    if relevant_events:
        event_state = "HIGH_IMPACT_EVENT_WINDOW"
    else:
        event_state = "NO_RELEVANT_HIGH_IMPACT_EVENT_IN_WINDOW"

    return {
        "status": "ASSESSED",
        "research_only": True,
        "execution_enabled": False,
        "orders_submitted": False,
        "timestamp_utc": utc,
        "symbol": symbol.upper(),
        "active_sessions": active_sessions,
        "session_overlap": len(active_sessions) > 1,
        "session_schedule_source": "CALLER_SUPPLIED_DST_AWARE_UTC_WINDOWS",
        "event_state": event_state,
        "relevant_high_impact_events": relevant_events,
        "event_window": {
            "before_minutes": before_event_minutes,
            "after_minutes": after_event_minutes,
        },
        "warning": (
            "Calendar completeness and session-window DST correctness are caller responsibilities; "
            "missing calendar data must not be interpreted as no event risk."
        ),
    }
