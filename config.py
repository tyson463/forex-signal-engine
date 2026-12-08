"""Fail-closed configuration for Forex Signal Engine."""

from dataclasses import dataclass

MODE = "DEMO"
LIVE_TRADING_ENABLED = False


@dataclass(frozen=True)
class RiskLimits:
    max_risk_per_trade_pct: float = 0.50
    max_daily_loss_pct: float = 2.00
    max_open_positions: int = 2
    min_reward_risk_ratio: float = 1.00
    max_quote_age_seconds: int = 30
    max_spread_pips: float = 3.0


DEFAULT_RISK_LIMITS = RiskLimits()
