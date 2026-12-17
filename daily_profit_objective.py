"""Daily minimum-profit objective evaluation; never controls execution."""
from math import isfinite

from config import DAILY_MINIMUM_PROFIT_TARGET, DAILY_PROFIT_TARGET_CURRENCY


def evaluate_daily_profit_objective(*, daily_net_pnl, currency, verified, currency_source="BROKER_VERIFIED"):
    """Evaluate verified net P/L against the USD objective without forcing trades.

    A target is not a loss limit or a promise. This function is informational
    only: reaching it must not close healthy positions or increase risk.
    """
    if verified is not True:
        return {
            "status": "UNVERIFIED",
            "target_amount": DAILY_MINIMUM_PROFIT_TARGET,
            "target_currency": DAILY_PROFIT_TARGET_CURRENCY,
            "currency_source": currency_source,
            "daily_net_pnl": None,
            "remaining_to_target": None,
            "target_met": False,
            "execution_policy": "NO_FORCED_TRADES",
        }
    if str(currency or "").upper() != DAILY_PROFIT_TARGET_CURRENCY:
        return {
            "status": "CURRENCY_MISMATCH",
            "target_amount": DAILY_MINIMUM_PROFIT_TARGET,
            "target_currency": DAILY_PROFIT_TARGET_CURRENCY,
            "currency_source": currency_source,
            "daily_net_pnl": None,
            "remaining_to_target": None,
            "target_met": False,
            "execution_policy": "NO_FORCED_TRADES",
        }
    try:
        pnl = float(daily_net_pnl)
    except (TypeError, ValueError, OverflowError):
        pnl = float("nan")
    if not isfinite(pnl):
        return {
            "status": "UNVERIFIED",
            "target_amount": DAILY_MINIMUM_PROFIT_TARGET,
            "target_currency": DAILY_PROFIT_TARGET_CURRENCY,
            "daily_net_pnl": None,
            "remaining_to_target": None,
            "target_met": False,
            "execution_policy": "NO_FORCED_TRADES",
        }
    remaining = max(0.0, DAILY_MINIMUM_PROFIT_TARGET - pnl)
    return {
        "status": "TARGET_MET" if pnl >= DAILY_MINIMUM_PROFIT_TARGET else "BELOW_TARGET",
        "target_amount": DAILY_MINIMUM_PROFIT_TARGET,
        "target_currency": DAILY_PROFIT_TARGET_CURRENCY,
        "currency_source": currency_source,
        "daily_net_pnl": pnl,
        "remaining_to_target": remaining,
        "target_met": pnl >= DAILY_MINIMUM_PROFIT_TARGET,
        "execution_policy": "NO_FORCED_TRADES",
    }
