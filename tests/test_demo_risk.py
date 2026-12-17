import pytest

from demo_risk import DemoRiskError, size_verified_demo_trade

size_verified_demo_fx_trade = size_verified_demo_trade


def inputs():
    contract = {
        "symbol_id": 1, "symbol_name": "EURUSD", "digits": 5, "pip_position": 4,
        "base_asset_id": 1, "quote_asset_id": 2,
        "min_volume": 1000, "max_volume": 10_000_000,
        "step_volume": 1000, "short_selling_enabled": True,
        "trading_mode": 0, "volume_unit": "ctrader_protocol_cents", "commission": 0, "precise_trading_commission_rate": 0, "min_commission": 0, "precise_min_commission": 0, "pnl_conversion_fee_rate": 0,
    }
    conversion = {
        "mode": "DEMO", "source_asset_id": 2, "deposit_asset_id": 2,
        "conversion_rate": 1.0, "quotes": [], "same_currency": True,
    }
    account = {
        "mode": "DEMO", "account_classification_confirmed": True,
        "trading_permission_confirmed": True, "token_trade_permission_confirmed": True, "daily_loss_status": "VERIFIED",
        "risk_ready": True, "daily_loss_pct": 0.1,
        "balance": 10_000, "equity": 10_000,
        "open_positions_count": 0, "deposit_asset_id": 2,
    }
    kwargs = dict(
        contract=contract, conversion_snapshot=conversion,
        account_state=account, side="BUY",
        entry=1.1001, stop_loss=1.0951, take_profit=1.1101,
        bid=1.1000, ask=1.1001, quote_age_seconds=1,
        spread_pips=1.0, risk_pct=0.5,
    )
    return kwargs


def test_verified_demo_fx_setup_sizes_without_submitting_order():
    result = size_verified_demo_fx_trade(**inputs())
    assert result["mode"] == "DEMO"
    assert result["orders_submitted"] is False
    assert result["approved_for_sizing"] is True
    assert result["volume_protocol_units"] > 0
    assert result["estimated_stop_loss"] <= result["risk_budget"]
    assert result["strategy_execution_enabled"] is False


def test_demo_sizing_requires_verified_daily_loss_and_account_permissions():
    kwargs = inputs()
    kwargs["account_state"] = {**kwargs["account_state"], "daily_loss_status": "NOT_ESTABLISHED"}
    with pytest.raises(DemoRiskError, match="daily-loss"):
        size_verified_demo_fx_trade(**kwargs)
    kwargs = inputs()
    kwargs["account_state"] = {**kwargs["account_state"], "trading_permission_confirmed": False}
    with pytest.raises(DemoRiskError, match="permission"):
        size_verified_demo_fx_trade(**kwargs)


def test_demo_sizing_rejects_wrong_conversion_asset_and_stale_chain():
    kwargs = inputs()
    kwargs["conversion_snapshot"] = {**kwargs["conversion_snapshot"], "source_asset_id": 99}
    with pytest.raises(DemoRiskError, match="source asset"):
        size_verified_demo_fx_trade(**kwargs)
    kwargs = inputs()
    kwargs["conversion_snapshot"] = {
        **kwargs["conversion_snapshot"], "quotes": [{"age_seconds": 31}],
    }
    with pytest.raises(DemoRiskError, match="stale"):
        size_verified_demo_fx_trade(**kwargs)


def test_demo_sizing_requires_broker_contract_units_for_gold():
    kwargs = inputs()
    kwargs["contract"] = {**kwargs["contract"], "symbol_name": "XAUUSD"}
    with pytest.raises(DemoRiskError, match="lotSize and ounce-based measurementUnits"):
        size_verified_demo_trade(**kwargs)


def test_verified_gold_contract_can_be_sized_with_atr_normalised_spread():
    kwargs = inputs()
    kwargs["contract"] = {
        **kwargs["contract"], "symbol_name": "XAUUSD", "digits": 2,
        "pip_position": 2, "lot_size": 10000, "measurement_units": "OZ",
        "min_volume": 100, "max_volume": 10_000_000, "step_volume": 100,
    }
    kwargs.update({
        "entry": 2000.0, "stop_loss": 1990.0, "take_profit": 2020.0,
        "bid": 2000.0, "ask": 2000.2, "spread_pips": 20.0,
        "spread_to_atr": 0.05,
    })
    result = size_verified_demo_trade(**kwargs)
    assert result["instrument_type"] == "METAL_CFD"
    assert result["symbol"] == "XAUUSD"
    assert result["orders_submitted"] is False
    assert result["volume_protocol_units"] > 0
    assert result["estimated_stop_loss"] <= result["risk_budget"]
    assert result["broker_lots"] == result["volume_protocol_units"] / kwargs["contract"]["lot_size"]


def test_gold_sizing_rejects_excessive_spread_to_atr():
    kwargs = inputs()
    kwargs["contract"] = {
        **kwargs["contract"], "symbol_name": "XAUUSD", "lot_size": 10000,
        "measurement_units": "OZ",
    }
    kwargs["spread_to_atr"] = 0.11
    with pytest.raises(DemoRiskError, match="spread-to-ATR"):
        size_verified_demo_trade(**kwargs)


def test_demo_sizing_rejects_disabled_and_unpermitted_short():
    kwargs = inputs()
    kwargs["contract"] = {**kwargs["contract"], "trading_mode": 3}
    with pytest.raises(DemoRiskError, match="ENABLED"):
        size_verified_demo_fx_trade(**kwargs)
    kwargs = inputs()
    kwargs["side"] = "SELL"
    kwargs["contract"] = {**kwargs["contract"], "short_selling_enabled": False}
    with pytest.raises(DemoRiskError, match="short selling"):
        size_verified_demo_fx_trade(**kwargs)


def test_sizing_rejects_unknown_or_nonzero_broker_commission():
    kwargs = inputs()
    for field in ("commission", "precise_trading_commission_rate", "min_commission", "precise_min_commission", "pnl_conversion_fee_rate"):
        kwargs["contract"][field] = None
    with pytest.raises(DemoRiskError, match="commission metadata is unavailable"):
        size_verified_demo_fx_trade(**kwargs)
    kwargs = inputs()
    kwargs["contract"]["commission"] = 25
    with pytest.raises(DemoRiskError, match="not modeled in stop-loss sizing"):
        size_verified_demo_fx_trade(**kwargs)


def test_sizing_rejects_unmodeled_precise_commission_and_conversion_fees():
    kwargs = inputs()
    kwargs["contract"]["precise_trading_commission_rate"] = 1
    with pytest.raises(DemoRiskError, match="commission or PnL conversion fee"):
        size_verified_demo_fx_trade(**kwargs)
    kwargs = inputs()
    kwargs["contract"]["pnl_conversion_fee_rate"] = 1
    with pytest.raises(DemoRiskError, match="commission or PnL conversion fee"):
        size_verified_demo_fx_trade(**kwargs)


def test_gold_sizing_rejects_non_ounce_contract_units():
    kwargs = inputs()
    kwargs["contract"] = {
        **kwargs["contract"], "symbol_name": "XAUUSD",
        "lot_size": 10000, "measurement_units": "GRAMS",
    }
    with pytest.raises(DemoRiskError, match="ounce-based"):
        size_verified_demo_trade(**kwargs)
