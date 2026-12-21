"""Symbol-scoped MTF fallback eligibility.

An ambiguous or filled M1 order blocks only another automatic entry on the
same instrument. It must not freeze unrelated execution symbols.
"""
from config import EXECUTION_SYMBOLS, execution_symbol_for_tick


def select_mtf_fallback_symbol(m1_result, tick_number):
    blocked = set()
    decisions = m1_result.get("decisions", []) if isinstance(m1_result, dict) else []
    for decision in decisions:
        if not isinstance(decision, dict) or decision.get("signal") not in {"BUY", "SELL"}:
            continue
        if decision.get("duplicate"):
            continue
        symbol = str(decision.get("symbol") or "").upper()
        execution = decision.get("execution")
        if not symbol or not isinstance(execution, dict):
            continue
        submitted = execution.get("orders_submitted")
        status = str(execution.get("status") or "").upper()
        if submitted is None or (submitted is True and status != "REJECTED"):
            blocked.add(symbol)

    # Rotate through the configured execution universe. Never retry a symbol
    # with a filled/ambiguous M1 outcome in this cycle.
    for offset in range(len(EXECUTION_SYMBOLS)):
        symbol = execution_symbol_for_tick(tick_number + offset)
        if symbol not in blocked:
            return symbol
    return None


def should_run_mtf_fallback(m1_result, gate, *, enabled, fallback_symbol):
    if not enabled or gate != "ALLOW_DEMO" or not fallback_symbol:
        return False
    if not isinstance(m1_result, dict):
        return False
    try:
        signal_count = int(m1_result.get("signals", -1))
    except (TypeError, ValueError):
        return False
    return signal_count >= 0
