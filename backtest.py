"""Conservative close-to-close research backtest with explicit trading costs.

Signals use data through bar t. Entry is the following bar close and exit is
lookahead bars later. This is a research approximation, not broker execution.
"""

from strategy import analyse_closes


def run_backtest(
    closes,
    *,
    pip_size=0.0001,
    spread_pips=1.0,
    slippage_pips=0.2,
    commission_pips=0.0,
    lookahead=5,
):
    if not isinstance(closes, (list, tuple)):
        raise ValueError("closes must be a list or tuple")
    if pip_size <= 0 or lookahead < 1:
        raise ValueError("pip_size and lookahead must be positive")
    if min(spread_pips, slippage_pips, commission_pips) < 0:
        raise ValueError("Trading costs cannot be negative")

    trades = []
    # t+1 is entry; t+lookahead+1 is exit. No future close enters the signal.
    t = 50
    while t + lookahead + 1 < len(closes):
        signal = analyse_closes(closes[: t + 1])["signal"]
        if signal in {"BUY", "SELL"}:
            entry = float(closes[t + 1])
            exit_price = float(closes[t + lookahead + 1])
            direction = 1.0 if signal == "BUY" else -1.0
            gross_pips = direction * (exit_price - entry) / pip_size
            costs = spread_pips + 2 * slippage_pips + commission_pips
            net_pips = gross_pips - costs
            trades.append({
                "signal": signal,
                "entry_index": t + 1,
                "exit_index": t + lookahead + 1,
                "gross_pips": round(gross_pips, 4),
                "costs_pips": round(costs, 4),
                "net_pips": round(net_pips, 4),
            })
        t += lookahead + 1

    wins = sum(1 for trade in trades if trade["net_pips"] > 0)
    gross_profit = sum(t["net_pips"] for t in trades if t["net_pips"] > 0)
    gross_loss = -sum(t["net_pips"] for t in trades if t["net_pips"] < 0)
    equity = peak = max_drawdown = 0.0
    for trade in trades:
        equity += trade["net_pips"]
        peak = max(peak, equity)
        max_drawdown = max(max_drawdown, peak - equity)

    return {
        "trade_count": len(trades),
        "win_rate": round(wins / len(trades), 4) if trades else 0.0,
        "net_pips": round(sum(t["net_pips"] for t in trades), 4),
        "profit_factor": (
            round(gross_profit / gross_loss, 4)
            if gross_loss > 0 else (float("inf") if gross_profit > 0 else 0.0)
        ),
        "max_drawdown_pips": round(max_drawdown, 4),
        "trades": trades,
        "research_only": True,
    }
