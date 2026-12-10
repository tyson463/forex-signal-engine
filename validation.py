"""Chronological walk-forward evaluation for the research strategy.

This module does not train or execute orders. It evaluates the frozen strategy
on successive unseen time windows while preserving earlier bars as indicator
warm-up/history. Results are research evidence, never live-trading approval.
"""

from math import isfinite

from backtest import run_backtest


def build_walk_forward_folds(total_bars, *, min_train_bars=200, folds=4):
    """Return contiguous (test_start, test_end) windows after a history prefix."""
    if isinstance(total_bars, bool) or not isinstance(total_bars, int):
        raise ValueError("total_bars must be an integer.")
    if isinstance(min_train_bars, bool) or not isinstance(min_train_bars, int):
        raise ValueError("min_train_bars must be an integer.")
    if isinstance(folds, bool) or not isinstance(folds, int):
        raise ValueError("folds must be an integer.")
    if min_train_bars < 51:
        raise ValueError("min_train_bars must be at least 51.")
    if folds < 2:
        raise ValueError("At least two walk-forward folds are required.")
    remaining = total_bars - min_train_bars
    if remaining < folds:
        raise ValueError("Not enough bars for the requested training prefix and folds.")

    base_size, remainder = divmod(remaining, folds)
    result = []
    start = min_train_bars
    for index in range(folds):
        size = base_size + (1 if index < remainder else 0)
        end = start + size
        result.append({"test_start": start, "test_end": end})
        start = end
    return result


def _summarise(trades):
    wins = [trade for trade in trades if trade["net_pips"] > 0]
    gross_profit = sum(trade["net_pips"] for trade in wins)
    gross_loss = -sum(
        trade["net_pips"] for trade in trades if trade["net_pips"] < 0
    )
    equity = peak = max_drawdown = 0.0
    for trade in trades:
        equity += trade["net_pips"]
        peak = max(peak, equity)
        max_drawdown = max(max_drawdown, peak - equity)
    return {
        "trade_count": len(trades),
        "win_rate": round(len(wins) / len(trades), 4) if trades else 0.0,
        "net_pips": round(sum(t["net_pips"] for t in trades), 4),
        "profit_factor": (
            round(gross_profit / gross_loss, 4)
            if gross_loss > 0 else (float("inf") if gross_profit > 0 else 0.0)
        ),
        "max_drawdown_pips": round(max_drawdown, 4),
    }


def run_walk_forward_validation(
    closes,
    *,
    min_train_bars=200,
    folds=4,
    pip_size=0.0001,
    spread_pips=1.0,
    slippage_pips=0.2,
    commission_pips=0.0,
    lookahead=5,
):
    """Evaluate only trades fully contained in each successive test window.

    Earlier bars are retained as history for each test window, but trades whose
    entry precedes the window or whose exit reaches beyond it are excluded.
    """
    if not isinstance(closes, (list, tuple)):
        raise ValueError("closes must be a list or tuple.")
    for index, value in enumerate(closes):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"Close {index} must be numeric.")
        if not isfinite(float(value)) or float(value) <= 0:
            raise ValueError(f"Close {index} must be finite and positive.")

    windows = build_walk_forward_folds(
        len(closes), min_train_bars=min_train_bars, folds=folds
    )
    fold_results = []
    all_test_trades = []

    for window in windows:
        test_start = window["test_start"]
        test_end = window["test_end"]
        historical = run_backtest(
            closes[:test_end],
            pip_size=pip_size,
            spread_pips=spread_pips,
            slippage_pips=slippage_pips,
            commission_pips=commission_pips,
            lookahead=lookahead,
        )
        test_trades = [
            trade for trade in historical["trades"]
            if trade["entry_index"] >= test_start
            and trade["exit_index"] < test_end
        ]
        all_test_trades.extend(test_trades)
        fold_results.append({
            **window,
            **_summarise(test_trades),
        })

    return {
        "folds": fold_results,
        "aggregate": _summarise(all_test_trades),
        "research_only": True,
        "live_approved": False,
        "strategy_version": "baseline-0.1",
    }
