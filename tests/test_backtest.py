from backtest import run_backtest


def test_backtest_uses_explicit_costs_and_returns_metrics():
    # Smooth uptrend; strategy may produce signals, but costs are always charged.
    closes = [1.0 + i * 0.0002 for i in range(120)]
    result = run_backtest(
        closes,
        spread_pips=1.0,
        slippage_pips=0.2,
        commission_pips=0.5,
        lookahead=3,
    )
    assert result["research_only"] is True
    assert result["trade_count"] >= 0
    assert all(trade["costs_pips"] == 1.9 for trade in result["trades"])


def test_backtest_rejects_invalid_costs():
    import pytest

    with pytest.raises(ValueError):
        run_backtest([1.0] * 60, spread_pips=-1)


def test_backtest_returns_empty_metrics_when_no_signal():
    result = run_backtest([1.1] * 80)
    assert result["trade_count"] == 0
    assert result["win_rate"] == 0.0
    assert result["net_pips"] == 0.0
