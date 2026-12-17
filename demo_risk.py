"""Join verified DEMO account, broker contract, conversion and risk sizing checks."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation

from config import DEFAULT_RISK_LIMITS, LIVE_TRADING_ENABLED, MAJOR_PAIRS, GOLD_SYMBOL, MODE
from position_sizing import (
    PositionSizingError, calculate_asset_loss_per_protocol_volume_unit,
    calculate_protocol_volume,
)
from risk_engine import AccountSnapshot, QuoteSnapshot, TradeIntent, validate_trade


class DemoRiskError(ValueError):
    """Raised when a DEMO trade cannot be sized with verified inputs."""


def _normalise_pair(name):
    return "".join(ch for ch in str(name).upper() if ch.isalpha())


def size_verified_demo_trade(*, contract, conversion_snapshot, account_state,
                                side, entry, stop_loss, take_profit,
                                bid, ask, quote_age_seconds, spread_pips, spread_to_atr=None,
                                risk_pct=0.5):
    """Return a broker-valid volume only when every DEMO risk input is verified.

    This function sizes but does not submit an order. FX majors use the FX-pip
    spread gate; XAUUSD requires broker lotSize/measurementUnits and an ATR-
    normalised spread gate. Other CFDs and non-FX instruments are rejected.
    """
    if MODE != "DEMO" or LIVE_TRADING_ENABLED:
        raise DemoRiskError("Only DEMO mode with live trading disabled is permitted.")
    if not isinstance(account_state, dict) or account_state.get("mode") != "DEMO":
        raise DemoRiskError("A verified DEMO account snapshot is required.")
    if not account_state.get("account_classification_confirmed"):
        raise DemoRiskError("DEMO account classification is unconfirmed.")
    if not account_state.get("trading_permission_confirmed"):
        raise DemoRiskError("Broker trade permission is not confirmed.")
    if not account_state.get("token_trade_permission_confirmed"):
        raise DemoRiskError("cTrader access token does not have confirmed trade scope.")
    if account_state.get("daily_loss_status") != "VERIFIED" or not account_state.get("risk_ready"):
        raise DemoRiskError("Verified daily-loss history is required before sizing.")
    if not isinstance(contract, dict) or contract.get("volume_unit") != "ctrader_protocol_cents":
        raise DemoRiskError("Verified cTrader protocol-volume contract metadata is required.")
    cost_fields = (
        contract.get("commission"),
        contract.get("precise_trading_commission_rate"),
        contract.get("min_commission"),
        contract.get("precise_min_commission"),
        contract.get("pnl_conversion_fee_rate"),
    )
    if all(value is None for value in cost_fields):
        raise DemoRiskError("Broker commission metadata is unavailable.")
    try:
        has_unmodeled_cost = any(
            value is not None and Decimal(str(value)) != 0
            for value in cost_fields
        )
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise DemoRiskError("Broker commission metadata is invalid.") from exc
    if has_unmodeled_cost:
        raise DemoRiskError("Broker commission or PnL conversion fee is not modeled in stop-loss sizing.")
    pair = _normalise_pair(contract.get("symbol_name", ""))
    allowed = {_normalise_pair(item) for item in MAJOR_PAIRS}
    is_gold = pair == _normalise_pair(GOLD_SYMBOL)
    if pair not in allowed and not is_gold:
        raise DemoRiskError("Only configured FX majors and the explicitly configured gold symbol can be sized.")
    if is_gold:
        try:
            lot_size = int(contract.get("lot_size", 0))
            measurement_units = str(contract.get("measurement_units") or "").strip()
        except (TypeError, ValueError):
            raise DemoRiskError("Gold broker lot size or measurement units are invalid.")
        accepted_units = {"OZ", "OUNCE", "OUNCES", "TROY OZ", "TROY OUNCE", "TROY OUNCES"}
        if lot_size <= 0 or measurement_units.upper() not in accepted_units:
            raise DemoRiskError("Gold sizing requires a positive broker lotSize and ounce-based measurementUnits.")
    if int(contract.get("trading_mode", -1)) != 0:
        raise DemoRiskError("Broker symbol is not in ENABLED trading mode.")
    side = str(side).upper()
    if side not in {"BUY", "SELL"}:
        raise DemoRiskError("Trade side must be BUY or SELL.")
    if side == "SELL" and not contract.get("short_selling_enabled"):
        raise DemoRiskError("Broker does not permit short selling for this symbol.")
    try:
        quote_asset_id = int(contract["quote_asset_id"])
        base_asset_id = int(contract["base_asset_id"])
        if quote_asset_id <= 0 or base_asset_id <= 0 or quote_asset_id == base_asset_id:
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise DemoRiskError("Broker base/quote asset IDs are invalid.")

    if not isinstance(conversion_snapshot, dict) or conversion_snapshot.get("mode") != "DEMO":
        raise DemoRiskError("A fresh DEMO account-currency conversion snapshot is required.")
    if conversion_snapshot.get("source_asset_id") != quote_asset_id:
        raise DemoRiskError("Conversion source asset does not match the symbol quote currency.")
    if conversion_snapshot.get("deposit_asset_id") != account_state.get("deposit_asset_id"):
        raise DemoRiskError("Conversion destination does not match the account deposit currency.")
    try:
        rate = Decimal(str(conversion_snapshot["conversion_rate"]))
        if not rate.is_finite() or rate <= 0:
            raise ValueError
        for quote in conversion_snapshot.get("quotes", []):
            age = float(quote["age_seconds"])
            if not 0 <= age <= DEFAULT_RISK_LIMITS.max_quote_age_seconds:
                raise ValueError
    except (KeyError, TypeError, ValueError):
        raise DemoRiskError("Conversion quote chain is incomplete or stale.")

    try:
        equity = float(account_state["equity"])
        daily_loss = float(account_state["daily_loss_pct"])
        open_positions = int(account_state["open_positions_count"])
        balance = float(account_state["balance"])
    except (KeyError, TypeError, ValueError):
        raise DemoRiskError("Account equity, balance or position state is incomplete.")
    if balance <= 0 or equity <= 0:
        raise DemoRiskError("Account balance and equity must be positive.")

    intent = TradeIntent(
        symbol=contract["symbol_name"], side=side,
        entry=float(entry), stop_loss=float(stop_loss),
        take_profit=float(take_profit), risk_pct=float(risk_pct),
    )
    account = AccountSnapshot(
        equity=equity, daily_loss_pct=daily_loss,
        open_positions=open_positions, connected=True,
    )
    quote = QuoteSnapshot(
        bid=float(bid), ask=float(ask),
        age_seconds=float(quote_age_seconds), spread_pips=float(spread_pips),
        spread_to_atr=float(spread_to_atr) if spread_to_atr is not None else None,
    )
    decision = validate_trade(intent, account, quote)
    if not decision.approved:
        raise DemoRiskError("Risk checks rejected the setup: " + "; ".join(decision.reasons))

    unit_loss = calculate_asset_loss_per_protocol_volume_unit(
        entry_price=entry, stop_price=stop_loss,
        quote_to_deposit_rate=rate,
    )
    try:
        sized = calculate_protocol_volume(
            risk_budget=decision.risk_amount,
            loss_per_volume_unit=unit_loss,
            min_volume=contract["min_volume"],
            max_volume=contract["max_volume"],
            volume_step=contract["step_volume"],
        )
    except (PositionSizingError, KeyError, TypeError, ValueError) as exc:
        raise DemoRiskError("Broker-valid position size could not be established.") from exc
    return {
        "mode": "DEMO",
        "orders_submitted": False,
        "approved_for_sizing": True,
        "symbol": contract["symbol_name"],
        "instrument_type": "METAL_CFD" if is_gold else "FX",
        "broker_lot_size_underlying_units": (int(contract["lot_size"]) / 100) if is_gold else None,
        "measurement_units": contract.get("measurement_units") if is_gold else None,
        "symbol_id": int(contract["symbol_id"]),
        "digits": int(contract["digits"]),
        "pip_position": int(contract["pip_position"]),
        "quote_asset_id": int(contract["quote_asset_id"]),
        "deposit_asset_id": int(account_state["deposit_asset_id"]),
        "conversion_rate": float(conversion_snapshot["conversion_rate"]),
        "side": side,
        "volume_protocol_units": sized.volume,
        "volume_underlying_units": sized.volume / 100,
        "broker_lots": (sized.volume / int(contract["lot_size"])) if is_gold else None,
        "account_equity": equity,
        "risk_budget": float(sized.risk_budget),
        "estimated_stop_loss": float(sized.estimated_stop_loss),
        "risk_pct": float(risk_pct),
        "reward_risk_ratio": decision.reward_risk_ratio,
        "daily_loss_pct": daily_loss,
        "strategy_execution_enabled": False,
    }


# Backwards-compatible name for existing FX-only callers and tests.
size_verified_demo_fx_trade = size_verified_demo_trade
