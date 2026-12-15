"""Fail-closed configuration for Forex Signal Engine."""

from dataclasses import dataclass

MODE = "DEMO"
LIVE_TRADING_ENABLED = False

# Locked V1 universe and analysis timeframes.
MAJOR_PAIRS = (
    "EURUSD", "GBPUSD", "USDJPY", "USDCHF",
    "AUDUSD", "USDCAD", "NZDUSD",
)

# Read-only market watchlist; gold is excluded from the FX execution/risk allowlist.
WATCH_SYMBOLS = MAJOR_PAIRS + ("XAUUSD",)
ANALYSIS_TIMEFRAMES = ("H4", "H1", "M15")


@dataclass(frozen=True)
class RiskLimits:
    max_risk_per_trade_pct: float = 0.50
    max_daily_loss_pct: float = 1.50
    max_open_positions: int = 2
    min_reward_risk_ratio: float = 2.00
    max_quote_age_seconds: int = 30
    max_spread_pips: float = 3.0


DEFAULT_RISK_LIMITS = RiskLimits()
