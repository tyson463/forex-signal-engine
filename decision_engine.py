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


def evaluate_multi_timeframe_trade_setup(features_by_timeframe, intent, account, quote):
    """Require H4/H1/M15 confluence and independent risk approval."""
    from multi_timeframe import score_multi_timeframe_setup

    analysis = score_multi_timeframe_setup(features_by_timeframe)
    signal = analysis["direction"]
    reasons = list(analysis["reasons"])

    if signal == "WAIT" or not analysis["ready_for_risk_review"]:
        reasons.append("Multi-timeframe score is below the risk-review threshold.")
        return SetupDecision(
            signal=signal,
            approved=False,
            reasons=tuple(reasons),
            strategy_version=analysis["strategy_version"],
        )
    if not isinstance(intent.side, str) or signal != intent.side.upper():
        reasons.append("Multi-timeframe direction does not match the proposed trade side.")
        return SetupDecision(
            signal=signal,
            approved=False,
            reasons=tuple(reasons),
            strategy_version=analysis["strategy_version"],
        )

    risk = validate_trade(intent, account, quote)
    if not risk.approved:
        reasons.extend(risk.reasons)
    return SetupDecision(
        signal=signal,
        approved=risk.approved,
        reasons=tuple(reasons),
        risk_decision=risk,
        strategy_version=analysis["strategy_version"],
    )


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
