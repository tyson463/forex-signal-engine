"""Deterministic slippage measurement against the executable pre-send quote."""
from __future__ import annotations

from math import isfinite


def measure_fill_slippage(*, quote_evidence: dict, actual_fill_price: float) -> dict:
    if not isinstance(quote_evidence, dict):
        raise ValueError("quote_evidence must be a mapping")
    side = str(quote_evidence.get("side", "")).upper()
    if side not in {"BUY", "SELL"}:
        raise ValueError("quote side must be BUY or SELL")
    reference = quote_evidence.get("reference_executable_price")
    pip_size = quote_evidence.get("pip_size")
    if (isinstance(reference, bool) or not isinstance(reference, (int, float))
            or isinstance(pip_size, bool) or not isinstance(pip_size, (int, float))
            or isinstance(actual_fill_price, bool) or not isinstance(actual_fill_price, (int, float))
            or not all(isfinite(float(x)) for x in (reference, pip_size, actual_fill_price))
            or reference <= 0 or pip_size <= 0 or actual_fill_price <= 0):
        raise ValueError("finite positive reference, pip size and fill price are required")
    signed = (
        (float(actual_fill_price) - float(reference)) / float(pip_size)
        if side == "BUY"
        else (float(reference) - float(actual_fill_price)) / float(pip_size)
    )
    return {
        "status": "MEASURED",
        "reference_price": float(reference),
        "actual_fill_price": float(actual_fill_price),
        "signed_slippage_pips": signed,
        "adverse_slippage_cost_pips": max(0.0, signed),
        "price_improvement_pips": max(0.0, -signed),
        "basis": "pre_send_executable_ask_for_buy_bid_for_sell",
    }
