from dataclasses import replace

from risk_engine import AccountSnapshot, QuoteSnapshot, TradeIntent, validate_trade


def valid_inputs():
    return (
        TradeIntent("EURUSD", "BUY", 1.1000, 1.0950, 1.1100, 0.5),
        AccountSnapshot(10_000, 0.0, 0),
        QuoteSnapshot(1.0999, 1.1000, 1.0, 1.0),
    )


def test_valid_demo_trade_is_approved_without_execution():
    intent, account, quote = valid_inputs()
    decision = validate_trade(intent, account, quote)
    assert decision.approved
    assert decision.risk_amount == 50.0
    assert decision.reward_risk_ratio == 2.0


def test_live_mode_is_rejected():
    intent, account, quote = valid_inputs()
    decision = validate_trade(intent, account, quote, mode="LIVE")
    assert not decision.approved
    assert any("DEMO" in reason for reason in decision.reasons)


def test_daily_loss_limit_blocks_trade():
    intent, account, quote = valid_inputs()
    decision = validate_trade(intent, replace(account, daily_loss_pct=1.5), quote)
    assert not decision.approved
    assert any("Daily loss limit" in reason for reason in decision.reasons)


def test_missing_or_wrong_stop_loss_blocks_trade():
    intent, account, quote = valid_inputs()
    decision = validate_trade(replace(intent, stop_loss=1.1050), account, quote)
    assert not decision.approved
    assert any("wrong side" in reason for reason in decision.reasons)


def test_stale_quote_and_excessive_risk_block_trade():
    intent, account, quote = valid_inputs()
    decision = validate_trade(
        replace(intent, risk_pct=1.0),
        account,
        replace(quote, age_seconds=60),
    )
    assert not decision.approved
    assert any("risk" in reason.lower() for reason in decision.reasons)
    assert any("stale" in reason.lower() for reason in decision.reasons)


def test_max_open_positions_blocks_trade():
    intent, account, quote = valid_inputs()
    decision = validate_trade(intent, replace(account, open_positions=2), quote)
    assert not decision.approved
    assert any("Maximum open positions" in reason for reason in decision.reasons)


def test_sell_trade_geometry_is_checked():
    intent, account, quote = valid_inputs()
    sell = replace(intent, side="SELL", stop_loss=1.1050, take_profit=1.0900)
    assert validate_trade(sell, account, quote).approved
    invalid = replace(sell, stop_loss=1.0900, take_profit=1.1050)
    assert not validate_trade(invalid, account, quote).approved


def test_reward_to_risk_below_two_is_rejected():
    intent, account, quote = valid_inputs()
    near_miss = replace(intent, take_profit=1.1099)
    decision = validate_trade(near_miss, account, quote)
    assert not decision.approved
    assert decision.reward_risk_ratio < 2.0
    assert any("Reward-to-risk" in reason for reason in decision.reasons)


def test_fx_spread_uses_absolute_pips_even_when_atr_ratio_is_high():
    intent, account, quote = valid_inputs()
    decision = validate_trade(
        intent, account, replace(quote, spread_pips=1.8, spread_to_atr=0.75)
    )
    assert decision.approved


def test_fx_absolute_spread_cap_still_blocks_excessive_cost():
    intent, account, quote = valid_inputs()
    decision = validate_trade(intent, account, replace(quote, spread_pips=3.1, spread_to_atr=0.05))
    assert not decision.approved
    assert any("FX-pip limit" in reason for reason in decision.reasons)


def test_gold_spread_is_checked_against_atr():
    intent, account, quote = valid_inputs()
    acceptable = validate_trade(
        replace(intent, symbol="XAUUSD"), account,
        replace(quote, spread_pips=20.0, spread_to_atr=0.05),
    )
    assert acceptable.approved
    excessive = validate_trade(
        replace(intent, symbol="XAUUSD"), account,
        replace(quote, spread_pips=20.0, spread_to_atr=0.11),
    )
    assert not excessive.approved
    assert any("gold spread-to-ATR" in reason for reason in excessive.reasons)
