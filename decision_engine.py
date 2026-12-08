"""Combine strategy output and pre-trade controls without executing orders."""

from dataclasses import dataclass

from risk_engine import AccountSnapshot, QuoteSnapshot, TradeIntent, validate_trade
from strategy import analyse_closes


@dataclass(frozen=True)
class SetupDecision:
    signal: str
    approved: bool
    reasons: tuple
    risk_decision: object = None
    strategy_version: str = ""


def evaluate_trade_setup(closes, intent, account, quote):
    analysis = analyse_closes(closes)
    signal = analysis["signal"]
    reasons = []

    if signal == "WAIT":
        reasons.append("Strategy produced WAIT; no trade setup is approved.")
    elif signal != intent.side.upper():
        reasons.append(
            f"Strategy signal {signal} does not match proposed side {intent.side.upper()}."
        )

    risk = None
    if not reasons:
        risk = validate_trade(intent, account, quote)

    if risk is not None and not risk.approved:
        reasons.extend(risk.reasons)

    return SetupDecision(
        signal=signal,
        approved=not reasons and risk is not None and risk.approved,
        reasons=tuple(reasons),
        risk_decision=risk,
        strategy_version=analysis["strategy_version"],
    )
