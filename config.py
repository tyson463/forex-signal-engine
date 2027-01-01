"""Fail-closed configuration for Forex Signal Engine."""

from dataclasses import dataclass

MODE = "DEMO"
LIVE_TRADING_ENABLED = False

# Performance objective only: never changes trade frequency, size or risk.
DAILY_MINIMUM_PROFIT_TARGET = 20.00
DAILY_PROFIT_TARGET_CURRENCY = "USD"

# The owner explicitly confirmed the currently connected DEMO account is USD.
# This is a dashboard-only fallback when cTrader returns no asset catalogue;
# broker-resolved currency always takes precedence and conflicts fail closed.
USER_CONFIRMED_DEMO_DEPOSIT_CURRENCY = "USD"

# V1 execution universe. Crosses are research-only until broker contracts,
# conversion paths, trading costs and out-of-sample performance are verified.
MAJOR_PAIRS = (
    "EURUSD", "GBPUSD", "USDJPY", "USDCHF",
    "AUDUSD", "USDCAD", "NZDUSD",
)
RESEARCH_CROSS_PAIRS = ("EURJPY", "GBPJPY", "EURGBP", "AUDJPY")
# Research evaluates all eleven FX pairs; execution remains restricted to MAJOR_PAIRS.
RESEARCH_SYMBOLS = MAJOR_PAIRS + RESEARCH_CROSS_PAIRS
GOLD_SYMBOL = "XAUUSD"
EXECUTION_SYMBOLS = MAJOR_PAIRS

# Gold remains on the research watchlist but is excluded from automatic execution
# until the broker's ounces measurement-unit metadata can be verified. Research crosses remain read-only.
WATCH_SYMBOLS = MAJOR_PAIRS + RESEARCH_CROSS_PAIRS + (GOLD_SYMBOL,)
ANALYSIS_TIMEFRAMES = ("H4", "H1", "M15")


@dataclass(frozen=True)
class RiskLimits:
    max_risk_per_trade_pct: float = 0.50
    max_daily_loss_pct: float = 1.50
    max_open_positions: int = 2
    min_reward_risk_ratio: float = 2.00
    max_quote_age_seconds: int = 30
    max_spread_pips: float = 3.0
    max_spread_to_atr: float = 0.10


DEFAULT_RISK_LIMITS = RiskLimits()


def execution_symbol_for_tick(tick_number: int) -> str:
    """Return the deterministic rotating DEMO execution symbol for a 5-minute tick."""
    if isinstance(tick_number, bool) or not isinstance(tick_number, int) or tick_number < 0:
        raise ValueError("tick_number must be a non-negative integer")
    return EXECUTION_SYMBOLS[tick_number % len(EXECUTION_SYMBOLS)]
