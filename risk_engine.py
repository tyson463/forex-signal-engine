"""Deterministic pre-trade risk checks. This module never executes orders."""

from dataclasses import dataclass
from math import isfinite
from typing import List

from config import DEFAULT_RISK_LIMITS, LIVE_TRADING_ENABLED, MODE, RiskLimits


@dataclass(frozen=True)
class AccountSnapshot:
    equity: float
    daily_loss_pct: float
    open_positions: int
    connected: bool = True


@dataclass(frozen=True)
class QuoteSnapshot:
    bid: float
    ask: float
    age_seconds: float
    spread_pips: float
    spread_to_atr: float | None = None


@dataclass(frozen=True)
class TradeIntent:
    symbol: str
    side: str
    entry: float
    stop_loss: float
    take_profit: float
    risk_pct: float


@dataclass(frozen=True)
class RiskDecision:
    approved: bool
    reasons: tuple
    risk_amount: float = 0.0
    reward_risk_ratio: float = 0.0


def _finite_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(value)


def _finite_positive(value):
    return _finite_number(value) and value > 0


def _finite_nonnegative(value):
    return _finite_number(value) and value >= 0


def validate_trade(
    intent: TradeIntent,
    account: AccountSnapshot,
    quote: QuoteSnapshot,
    *,
    mode: str = MODE,
    limits: RiskLimits = DEFAULT_RISK_LIMITS,
) -> RiskDecision:
    """Validate a proposed demo trade; return a decision without side effects."""
    reasons: List[str] = []

    if mode != "DEMO":
        reasons.append("Only DEMO mode is permitted by this build.")
    if LIVE_TRADING_ENABLED:
        reasons.append("Live trading must remain disabled in the foundation build.")

    if not intent.symbol or not isinstance(intent.symbol, str):
        reasons.append("A valid symbol is required.")
    side = intent.side.upper() if isinstance(intent.side, str) else ""
    if side not in {"BUY", "SELL"}:
        reasons.append("Side must be BUY or SELL.")

    for name, value in (
        ("account equity", account.equity),
        ("entry", intent.entry),
        ("stop loss", intent.stop_loss),
        ("take profit", intent.take_profit),
        ("bid", quote.bid),
        ("ask", quote.ask),
    ):
        if not _finite_positive(value):
            reasons.append(f"{name} must be a finite positive number.")

    if not _finite_positive(intent.risk_pct) or intent.risk_pct > limits.max_risk_per_trade_pct:
        reasons.append("Risk per trade is invalid or exceeds the configured limit.")
    if not _finite_number(account.daily_loss_pct):
        reasons.append("Daily loss percentage is invalid.")
    elif account.daily_loss_pct >= limits.max_daily_loss_pct:
        reasons.append("Daily loss limit reached; trading is blocked.")
    if not isinstance(account.open_positions, int) or account.open_positions < 0:
        reasons.append("Open-position count is invalid.")
    elif account.open_positions >= limits.max_open_positions:
        reasons.append("Maximum open positions reached.")
    if not account.connected:
        reasons.append("Account connection is unavailable.")

    if not _finite_nonnegative(quote.age_seconds) or quote.age_seconds > limits.max_quote_age_seconds:
        reasons.append("Market quote is stale or has an invalid timestamp.")
    is_gold = isinstance(intent.symbol, str) and intent.symbol.upper().replace("/", "") == "XAUUSD"
    if is_gold:
        if (not _finite_nonnegative(quote.spread_to_atr)
                or quote.spread_to_atr > limits.max_spread_to_atr):
            reasons.append("Spread is invalid or exceeds the configured gold spread-to-ATR limit.")
    elif (not _finite_nonnegative(quote.spread_pips)
          or quote.spread_pips > limits.max_spread_pips):
        reasons.append("Spread is invalid or exceeds the configured FX-pip limit.")
    if _finite_positive(quote.bid) and _finite_positive(quote.ask) and quote.ask < quote.bid:
        reasons.append("Quote is crossed: ask is below bid.")

    rr = 0.0
    risk_amount = 0.0
    prices_valid = all(_finite_positive(v) for v in (
        intent.entry, intent.stop_loss, intent.take_profit
    ))
    if prices_valid and side in {"BUY", "SELL"}:
        if side == "BUY":
            geometry_ok = intent.stop_loss < intent.entry < intent.take_profit
        else:
            geometry_ok = intent.take_profit < intent.entry < intent.stop_loss
        if not geometry_ok:
            reasons.append("Stop-loss and take-profit are on the wrong side of entry.")
        else:
            risk_distance = abs(intent.entry - intent.stop_loss)
            reward_distance = abs(intent.take_profit - intent.entry)
            rr = reward_distance / risk_distance
            if rr + 1e-9 < limits.min_reward_risk_ratio:
                reasons.append("Reward-to-risk ratio is below the configured minimum.")

    if _finite_positive(account.equity) and _finite_positive(intent.risk_pct):
        risk_amount = account.equity * intent.risk_pct / 100.0

    return RiskDecision(
        approved=not reasons,
        reasons=tuple(reasons),
        risk_amount=round(risk_amount, 2) if not reasons else 0.0,
        reward_risk_ratio=round(rr, 4),
    )
