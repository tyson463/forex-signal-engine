"""Build a protected, broker-sized M1 intrabar DEMO candidate without sending it."""
from __future__ import annotations

from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
from math import isfinite
import time

from config import EXECUTION_SYMBOLS
from demo_risk import DemoRiskError, size_verified_demo_trade
from m1_intrabar_engine import STRATEGY_VERSION, evaluate_intrabar_opportunity
from order_ledger import make_client_order_id, make_signal_key


class M1CandidateBuildError(ValueError):
    """Raised when an intrabar signal cannot be safely sized."""


def calculate_completed_m1_atr(candles, *, period=14):
    """Calculate simple ATR from consecutive, completed M1 OHLC bars."""
    if isinstance(period, bool) or not isinstance(period, int) or not 2 <= period <= 100:
        raise M1CandidateBuildError("ATR period must be between 2 and 100.")
    if not isinstance(candles, (list, tuple)) or len(candles) < period + 1:
        raise M1CandidateBuildError("Not enough completed M1 candles for ATR.")
    if any(not isinstance(row, dict) for row in candles):
        raise M1CandidateBuildError("Completed M1 candle rows must be objects.")
    ordered = sorted(candles, key=lambda row: row.get("timestamp", 0))
    selected = ordered[-(period + 1):]
    previous_timestamp = None
    previous_close = None
    true_ranges = []
    for candle in selected:
        if not isinstance(candle, dict) or candle.get("complete") is not True:
            raise M1CandidateBuildError("ATR requires completed M1 candles only.")
        timestamp = candle.get("timestamp")
        if (
            isinstance(timestamp, bool) or not isinstance(timestamp, int)
            or timestamp <= 0 or timestamp % 60 != 0
        ):
            raise M1CandidateBuildError("Completed M1 candle timestamp is invalid.")
        if previous_timestamp is not None and timestamp != previous_timestamp + 60:
            raise M1CandidateBuildError("ATR history contains a missing M1 candle.")
        try:
            high = float(candle["high"])
            low = float(candle["low"])
            close = float(candle["close"])
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise M1CandidateBuildError("Completed M1 candle OHLC is incomplete.") from exc
        if (
            not all(isfinite(value) and value > 0 for value in (high, low, close))
            or high < low or not low <= close <= high
        ):
            raise M1CandidateBuildError("Completed M1 candle OHLC is invalid.")
        if previous_close is not None:
            true_ranges.append(max(
                high - low,
                abs(high - previous_close),
                abs(low - previous_close),
            ))
        previous_timestamp = timestamp
        previous_close = close
    atr = sum(true_ranges) / period
    if not isfinite(atr) or atr <= 0:
        raise M1CandidateBuildError("Completed M1 ATR is not positive and finite.")
    return atr


def build_m1_intrabar_demo_candidate(
    *,
    decision,
    current_candle,
    atr,
    quote_snapshot,
    contract_response,
    conversion_snapshot,
    account_state,
    now_timestamp=None,
    risk_pct=0.5,
):
    """Revalidate a live M1 signal, derive 2R protection and size a DEMO preview.

    This function never reserves an entry claim and never submits an order.
    It only returns a candidate that a separate, guarded execution workflow
    may later validate.
    """
    if not isinstance(decision, dict):
        raise M1CandidateBuildError("An M1 research decision is required.")
    if (
        decision.get("mode") != "DEMO"
        or decision.get("research_only") is not True
        or decision.get("execution_enabled") is not False
        or decision.get("orders_submitted") is not False
        or decision.get("live_trading_enabled") is not False
    ):
        raise M1CandidateBuildError("Only explicit non-live DEMO research signals can be sized.")
    side = decision.get("signal")
    if side not in {"BUY", "SELL"}:
        raise M1CandidateBuildError("Only BUY or SELL M1 signals can be sized.")
    if (
        decision.get("strategy_version") != STRATEGY_VERSION
        or decision.get("candle_complete") is not False
    ):
        raise M1CandidateBuildError("Only the current developing-candle strategy version can be sized.")
    symbol = "".join(ch for ch in str(decision.get("symbol") or "").upper() if ch.isalpha())
    if symbol not in EXECUTION_SYMBOLS:
        raise M1CandidateBuildError("Symbol is not in the configured DEMO FX execution universe.")

    if not isinstance(account_state, dict) or account_state.get("mode") != "DEMO":
        raise M1CandidateBuildError("A verified DEMO account snapshot is required.")
    account_id = account_state.get("account_id")
    if (
        isinstance(account_id, bool) or not isinstance(account_id, int) or account_id <= 0
        or account_state.get("account_classification_confirmed") is not True
        or account_state.get("trading_permission_confirmed") is not True
        or account_state.get("token_trade_permission_confirmed") is not True
        or account_state.get("live_trading_enabled") is not False
    ):
        raise M1CandidateBuildError("DEMO account identity and trade permissions must be confirmed.")

    if (
        not isinstance(contract_response, dict)
        or contract_response.get("mode") != "DEMO"
        or contract_response.get("account_id") != account_id
        or contract_response.get("account_classification_confirmed") is not True
        or contract_response.get("execution_enabled") is not False
        or contract_response.get("orders_submitted") is not False
        or contract_response.get("live_trading_enabled") is not False
    ):
        raise M1CandidateBuildError("A verified DEMO broker contract is required.")
    if (
        not isinstance(conversion_snapshot, dict)
        or conversion_snapshot.get("mode") != "DEMO"
        or conversion_snapshot.get("account_id") != account_id
        or conversion_snapshot.get("execution_enabled") is not False
        or conversion_snapshot.get("orders_submitted") is not False
        or conversion_snapshot.get("live_trading_enabled") is not False
    ):
        raise M1CandidateBuildError("A matching DEMO conversion snapshot is required.")
    contract = contract_response.get("contract")
    if not isinstance(contract, dict):
        raise M1CandidateBuildError("Broker contract metadata is unavailable.")
    contract_symbol = "".join(ch for ch in str(contract.get("symbol_name") or "").upper() if ch.isalpha())
    if contract_symbol != symbol:
        raise M1CandidateBuildError("Broker contract does not match the M1 signal symbol.")

    if (
        not isinstance(quote_snapshot, dict)
        or quote_snapshot.get("mode") != "DEMO"
        or quote_snapshot.get("account_id") != account_id
        or quote_snapshot.get("account_classification_confirmed") is not True
        or quote_snapshot.get("execution_enabled") is not False
        or quote_snapshot.get("orders_submitted") is not False
        or quote_snapshot.get("live_trading_enabled") is not False
    ):
        raise M1CandidateBuildError("A matching DEMO quote snapshot is required.")
    price_rows = quote_snapshot.get("prices")
    if not isinstance(price_rows, list):
        raise M1CandidateBuildError("DEMO quote snapshot rows are malformed.")
    prices = [
        row for row in price_rows
        if isinstance(row, dict)
        and "".join(ch for ch in str(row.get("symbol") or "").upper() if ch.isalpha()) == symbol
    ]
    if len(prices) != 1 or prices[0].get("status") != "available":
        raise M1CandidateBuildError("A fresh executable quote is unavailable.")
    row = prices[0]
    try:
        bid, ask = float(row["bid"]), float(row["ask"])
        bid_received = float(row["bid_received_at"])
        ask_received = float(row["ask_received_at"])
        event_timestamp = float(row["event_timestamp"])
        now = float(now_timestamp if now_timestamp is not None else time.time())
        raw_digits = contract["digits"]
        raw_pip_position = contract["pip_position"]
        if (
            isinstance(raw_digits, bool) or not isinstance(raw_digits, int)
            or isinstance(raw_pip_position, bool) or not isinstance(raw_pip_position, int)
        ):
            raise ValueError("invalid contract precision")
        digits = raw_digits
        pip_position = raw_pip_position
        raw_pip_size = decision["pip_size"]
        raw_candle_timestamp = decision["candle_timestamp"]
        if (
            isinstance(raw_pip_size, bool)
            or not isinstance(raw_pip_size, (int, float))
            or isinstance(raw_candle_timestamp, bool)
            or not isinstance(raw_candle_timestamp, int)
        ):
            raise ValueError("invalid M1 pip size or candle timestamp")
        pip_size = float(raw_pip_size)
        candle_timestamp = raw_candle_timestamp
        if (
            not isinstance(current_candle, dict)
            or current_candle.get("symbol") != symbol
            or isinstance(current_candle.get("timestamp"), bool)
            or not isinstance(current_candle.get("timestamp"), int)
            or current_candle.get("timestamp") != candle_timestamp
            or current_candle.get("complete") is not False
        ):
            raise ValueError("current developing candle does not match the M1 signal")
        candle = {
            "timestamp": candle_timestamp,
            "open": float(current_candle["open"]),
            "high": float(current_candle["high"]),
            "low": float(current_candle["low"]),
            "close": float(current_candle["close"]),
            "complete": False,
        }
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise M1CandidateBuildError("M1 quote, candle or contract precision is incomplete.") from exc
    candle_values = (
        candle["open"], candle["high"], candle["low"], candle["close"]
    )
    if not all(isfinite(value) for value in (
        bid, ask, bid_received, ask_received, event_timestamp, now, pip_size,
        *candle_values,
    )):
        raise M1CandidateBuildError("M1 quote or candle contains non-finite values.")
    if (
        candle["high"] < candle["low"]
        or not candle["low"] <= candle["open"] <= candle["high"]
        or not candle["low"] <= candle["close"] <= candle["high"]
    ):
        raise M1CandidateBuildError("Developing M1 candle OHLC values are inconsistent.")
    if (
        digits < 2 or digits > 10 or not 1 <= pip_position <= digits
        or pip_size != 10 ** (-pip_position)
        or bid <= 0 or ask <= 0 or ask <= bid
        or now < bid_received or now < ask_received
        or now - bid_received > 3.0 or now - ask_received > 3.0
        or int(event_timestamp // 60) * 60 != candle_timestamp
    ):
        raise M1CandidateBuildError("Quote freshness, spread, or candle alignment failed.")

    current_decision = evaluate_intrabar_opportunity(
        symbol=symbol,
        candle=candle,
        bid=bid,
        ask=ask,
        bid_received_at=bid_received,
        ask_received_at=ask_received,
        now_timestamp=now,
        candle_now_timestamp=event_timestamp,
        pip_size=pip_size,
        max_quote_age_seconds=3.0,
        max_spread_pips=1.8,
        min_move_pips=0.8,
        min_move_to_spread=2.0,
    )
    if current_decision.get("signal") != side:
        raise M1CandidateBuildError("M1 signal no longer passes the live quote revalidation.")

    try:
        if isinstance(atr, bool):
            raise ValueError("boolean ATR is invalid")
        atr_value = float(atr)
    except (TypeError, ValueError):
        raise M1CandidateBuildError("A completed-bar ATR value is required.")
    if not isfinite(atr_value) or atr_value <= 0:
        raise M1CandidateBuildError("ATR must be finite and positive.")

    entry = ask if side == "BUY" else bid
    if side == "BUY":
        stop = min(candle["low"] - 0.10 * atr_value, entry - 0.50 * atr_value)
        take = entry + 2.0 * (entry - stop)
    else:
        stop = max(candle["high"] + 0.10 * atr_value, entry + 0.50 * atr_value)
        take = entry - 2.0 * (stop - entry)

    step = Decimal(1).scaleb(-digits)
    stop_d, take_d = Decimal(str(stop)), Decimal(str(take))
    if side == "BUY":
        stop = float((stop_d / step).to_integral_value(rounding=ROUND_FLOOR) * step)
        take = float((take_d / step).to_integral_value(rounding=ROUND_CEILING) * step)
    else:
        stop = float((stop_d / step).to_integral_value(rounding=ROUND_CEILING) * step)
        take = float((take_d / step).to_integral_value(rounding=ROUND_FLOOR) * step)

    if not all(isfinite(value) and value > 0 for value in (entry, stop, take)):
        raise M1CandidateBuildError("Derived entry, stop or target price is invalid.")
    if (side == "BUY" and not stop < entry < take) or (side == "SELL" and not take < entry < stop):
        raise M1CandidateBuildError("Derived stop and target are not on the correct side of entry.")
    spread_pips = (ask - bid) / pip_size
    try:
        sizing = size_verified_demo_trade(
            contract=contract,
            conversion_snapshot=conversion_snapshot,
            account_state=account_state,
            side=side,
            entry=entry,
            stop_loss=stop,
            take_profit=take,
            bid=bid,
            ask=ask,
            quote_age_seconds=max(now - bid_received, now - ask_received),
            spread_pips=spread_pips,
            spread_to_atr=(ask - bid) / atr_value,
            risk_pct=risk_pct,
        )
    except DemoRiskError as exc:
        raise M1CandidateBuildError(str(exc)) from exc

    signal_key = make_signal_key(
        account_id=account_id,
        symbol=symbol,
        side=side,
        strategy_version=STRATEGY_VERSION,
        h4_timestamp=candle_timestamp,
        h1_timestamp=candle_timestamp,
        m15_timestamp=candle_timestamp,
    )
    return {
        **sizing,
        "mode": "DEMO",
        "account_id": account_id,
        "candidate": True,
        "signal": side,
        "side": side,
        "symbol": symbol,
        "entry_price": entry,
        "stop_loss": stop,
        "take_profit": take,
        "signal_key": signal_key,
        "client_order_id": make_client_order_id(
            account_id=account_id, signal_key=signal_key
        ),
        "strategy_version": STRATEGY_VERSION,
        "candle_timestamp": candle_timestamp,
        "observed_at_timestamp": decision.get("observed_at_timestamp"),
        "quote_age_seconds": max(now - bid_received, now - ask_received),
        "spread_pips": spread_pips,
        "displacement_pips": current_decision.get("displacement_pips"),
        "orders_submitted": False,
        "execution_enabled": False,
        "research_only": True,
        "live_trading_enabled": False,
        "decision": current_decision,
    }



def build_m1_intrabar_order_request(candidate):
    """Build (but never send) a protected cTrader MARKET request from a sized preview."""
    if not isinstance(candidate, dict):
        raise M1CandidateBuildError("A sized M1 DEMO candidate is required.")
    if (
        candidate.get("mode") != "DEMO"
        or candidate.get("approved_for_sizing") is not True
        or candidate.get("research_only") is not True
        or candidate.get("execution_enabled") is not False
        or candidate.get("orders_submitted") is not False
        or candidate.get("live_trading_enabled") is not False
        or candidate.get("strategy_execution_enabled") is not False
    ):
        raise M1CandidateBuildError("Only an approved non-live DEMO sizing preview can build an order request.")
    account_id = candidate.get("account_id")
    symbol_id = candidate.get("symbol_id")
    volume = candidate.get("volume_protocol_units")
    candle_timestamp = candidate.get("candle_timestamp")
    symbol = "".join(ch for ch in str(candidate.get("symbol") or "").upper() if ch.isalpha())
    if (
        candidate.get("candidate") is not True
        or candidate.get("strategy_version") != STRATEGY_VERSION
        or isinstance(candle_timestamp, bool)
        or not isinstance(candle_timestamp, int)
        or candle_timestamp <= 0
        or symbol not in EXECUTION_SYMBOLS
        or candidate.get("signal") != candidate.get("side")
        or candidate.get("side") not in {"BUY", "SELL"}
    ):
        raise M1CandidateBuildError("M1 candidate identity or strategy version is invalid.")
    if (
        isinstance(account_id, bool) or not isinstance(account_id, int) or account_id <= 0
        or isinstance(symbol_id, bool) or not isinstance(symbol_id, int) or symbol_id <= 0
        or isinstance(volume, bool) or not isinstance(volume, int) or volume <= 0
    ):
        raise M1CandidateBuildError("DEMO account, symbol and protocol volume must be positive integers.")
    expected_signal_key = make_signal_key(
        account_id=account_id,
        symbol=symbol,
        side=candidate["side"],
        strategy_version=STRATEGY_VERSION,
        h4_timestamp=candle_timestamp,
        h1_timestamp=candle_timestamp,
        m15_timestamp=candle_timestamp,
    )
    expected_client_order_id = make_client_order_id(
        account_id=account_id, signal_key=expected_signal_key
    )
    if (
        candidate.get("signal_key") != expected_signal_key
        or candidate.get("client_order_id") != expected_client_order_id
    ):
        raise M1CandidateBuildError("M1 signal key or client order ID does not match the candle identity.")
    try:
        from ctrader_session import build_demo_market_order_request
        return build_demo_market_order_request(
            account_id=account_id,
            symbol_id=symbol_id,
            side=candidate["side"],
            volume=volume,
            entry_price=candidate["entry_price"],
            stop_loss=candidate["stop_loss"],
            take_profit=candidate["take_profit"],
            client_order_id=candidate["client_order_id"],
        )
    except Exception as exc:
        raise M1CandidateBuildError(
            "Protected M1 DEMO order request could not be built."
        ) from exc



def build_m1_intrabar_demo_candidate_from_session(
    *, session, decision, account_state, now_timestamp=None, risk_pct=0.5,
):
    """Gather read-only context on the persistent socket and build a sizing preview."""
    if session is None or not hasattr(session, "account_id"):
        raise M1CandidateBuildError("An authenticated persistent DEMO session is required.")
    account_id = account_state.get("account_id") if isinstance(account_state, dict) else None
    if (
        isinstance(account_id, bool) or not isinstance(account_id, int)
        or account_id <= 0 or session.account_id != account_id
    ):
        raise M1CandidateBuildError("Persistent session and verified account IDs do not match.")
    if not isinstance(decision, dict):
        raise M1CandidateBuildError("An M1 research decision is required.")
    symbol = "".join(ch for ch in str(decision.get("symbol") or "").upper() if ch.isalpha())
    try:
        current_candle = session.intrabar_candle_snapshot(symbol=symbol)
        quote_snapshot = session.spot_snapshot(
            account_id=account_id,
            symbols=(symbol,),
            max_quote_age_seconds=3.0,
        )
        contract_response = session.contract_snapshot(
            account_id=account_id, symbol=symbol
        )
        contract = contract_response["contract"]
        conversion_snapshot = session.conversion_quotes(
            account_id=account_id,
            source_asset_id=int(contract["quote_asset_id"]),
            deposit_asset_id=int(account_state["deposit_asset_id"]),
        )
        history = session.historical_candles(
            account_id=account_id, symbol=symbol, period="M1", count=200
        )
        atr = calculate_completed_m1_atr(history["candles"], period=14)
    except M1CandidateBuildError:
        raise
    except Exception as exc:
        raise M1CandidateBuildError(
            "Persistent DEMO market, contract, conversion or ATR context is unavailable."
        ) from exc
    return build_m1_intrabar_demo_candidate(
        decision=decision,
        current_candle=current_candle,
        atr=atr,
        quote_snapshot=quote_snapshot,
        contract_response=contract_response,
        conversion_snapshot=conversion_snapshot,
        account_state=account_state,
        now_timestamp=now_timestamp,
        risk_pct=risk_pct,
    )
