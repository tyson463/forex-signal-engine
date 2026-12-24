"""Build a DEMO-only research candidate from completed MTF features and fresh prices."""
from __future__ import annotations

from datetime import datetime, timezone
from math import isfinite
from decimal import Decimal, ROUND_FLOOR, ROUND_CEILING

from config import DEFAULT_RISK_LIMITS, EXECUTION_SYMBOLS, GOLD_SYMBOL
from demo_risk import DemoRiskError, size_verified_demo_trade
from multi_timeframe import score_multi_timeframe_setup
from strategy_lab import evaluate_strategy_set
from directional_intelligence import evaluate_directional_intelligence
from order_ledger import make_signal_key, make_client_order_id


class CandidateError(ValueError):
    """Raised when a trade candidate cannot be verified."""


TIMEFRAME_SECONDS = {"H4": 4 * 3600, "H1": 3600, "M15": 15 * 60}
TIMEFRAME_FRESHNESS_LIMITS = {"H4": 8 * 3600, "H1": 2 * 3600, "M15": 30 * 60}


def completed_candle_age_seconds(features, timeframe, now_timestamp):
    """Measure completed-bar age from close time, not the broker's bar-open timestamp."""
    if timeframe not in TIMEFRAME_SECONDS or not isinstance(features, dict):
        raise CandidateError(f"{timeframe} candle timestamp is missing or invalid.")
    try:
        bar_open_timestamp = float(features.get("last_timestamp"))
        now = float(now_timestamp)
        bar_close_timestamp = bar_open_timestamp + TIMEFRAME_SECONDS[timeframe]
        bar_age = now - bar_close_timestamp
    except (TypeError, ValueError):
        raise CandidateError(f"{timeframe} candle timestamp is missing or invalid.")
    if not isfinite(bar_open_timestamp) or not isfinite(now) or not isfinite(bar_age):
        raise CandidateError(f"{timeframe} candle timestamp is missing or invalid.")
    return bar_age


def build_demo_candidate(*, symbol, features_by_timeframe, quote_snapshot,
                          contract_response, conversion_snapshot, account_state,
                          now_timestamp=None, risk_pct=0.5, research_only=False):
    """Create a fully sized but NOT submitted DEMO candidate."""
    wanted = "".join(ch for ch in str(symbol).upper() if ch.isalpha())
    if wanted not in EXECUTION_SYMBOLS:
        raise CandidateError("Only configured DEMO execution symbols are supported.")
    if not isinstance(contract_response, dict) or contract_response.get("mode") != "DEMO":
        raise CandidateError("Verified DEMO broker contract is required.")
    contract = contract_response.get("contract")
    if not isinstance(contract, dict):
        raise CandidateError("Broker contract metadata is missing.")
    if "".join(ch for ch in str(contract.get("symbol_name", "")).upper() if ch.isalpha()) != wanted:
        raise CandidateError("Broker contract symbol does not match the requested pair.")
    if not isinstance(quote_snapshot, dict) or quote_snapshot.get("mode") != "DEMO":
        raise CandidateError("A live DEMO quote snapshot is required.")
    if quote_snapshot.get("account_id") != account_state.get("account_id"):
        raise CandidateError("Quote and account snapshots do not belong to the same account.")
    prices = quote_snapshot.get("prices")
    rows = [row for row in prices or [] if "".join(ch for ch in str(row.get("symbol", "")).upper() if ch.isalpha()) == wanted]
    if len(rows) != 1 or rows[0].get("status") != "available":
        raise CandidateError("A complete broker bid/ask quote is unavailable.")
    row = rows[0]
    bid, ask = float(row["bid"]), float(row["ask"])
    bid_stamp = row.get("bid_timestamp")
    ask_stamp = row.get("ask_timestamp")
    bid_received = row.get("bid_received_at")
    ask_received = row.get("ask_received_at")
    if any(value is None for value in (bid_stamp, ask_stamp, bid_received, ask_received)):
        raise CandidateError("Broker bid/ask timestamps or local receive timestamps are incomplete.")
    now = float(now_timestamp if now_timestamp is not None else datetime.now(timezone.utc).timestamp())
    # cTrader spot timestamps describe the last market update, not when this
    # process received the current subscribed snapshot. During quiet/closed
    # markets those broker timestamps can be old while the just-received
    # bid/ask remains the latest broker quote. Freshness therefore uses the
    # local per-side receive times; broker timestamps remain audit metadata.
    bid_age = now - float(bid_received)
    ask_age = now - float(ask_received)
    age = max(bid_age, ask_age)
    if any(
        not isfinite(value) or value < 0 or value > DEFAULT_RISK_LIMITS.max_quote_age_seconds
        for value in (bid_age, ask_age)
    ):
        raise CandidateError("Broker bid or ask quote is stale or timestamp is invalid.")

    # Feature timestamps are cTrader nominal bar-OPEN times. Freshness must
    # be measured from the bar CLOSE, otherwise every timeframe is treated as
    # older by one full candle duration (e.g. H1 is penalized by 60 minutes).
    for frame, maximum_age in TIMEFRAME_FRESHNESS_LIMITS.items():
        stamp = features_by_timeframe.get(frame, {}).get("last_timestamp")
        bar_age = completed_candle_age_seconds(
            features_by_timeframe.get(frame, {}), frame, now,
        )
        bar_close_timestamp = float(stamp) + TIMEFRAME_SECONDS[frame]
        if bar_age < -5 or bar_age > maximum_age:
            raise CandidateError(
                f"{frame} completed candle data is stale "
                f"(age_seconds={bar_age:.1f}, max_age_seconds={maximum_age:.1f}, "
                f"last_timestamp={stamp}, close_timestamp={bar_close_timestamp:.1f})."
            )
    if not research_only and conversion_snapshot.get("account_id") != account_state.get("account_id"):
        raise CandidateError("Conversion and account snapshots do not belong to the same DEMO account.")
    if not research_only and not conversion_snapshot.get("same_currency"):
        retrieved_at = conversion_snapshot.get("retrieved_at")
        try:
            conversion_time = datetime.fromisoformat(str(retrieved_at).replace("Z", "+00:00"))
            if conversion_time.tzinfo is None:
                raise ValueError
            elapsed = now - conversion_time.astimezone(timezone.utc).timestamp()
            max_side_age = max(
                float(item["age_seconds"])
                for item in conversion_snapshot.get("quotes", [])
            )
        except (TypeError, ValueError, KeyError):
            raise CandidateError("Conversion quote timestamp or chain is incomplete.")
        if elapsed < 0 or max_side_age + elapsed > DEFAULT_RISK_LIMITS.max_quote_age_seconds:
            raise CandidateError("Account-currency conversion quotes became stale before evaluation.")
    analysis = score_multi_timeframe_setup(features_by_timeframe)
    bid_ask_spread = ask - bid
    strategy_research = evaluate_strategy_set(
        features_by_timeframe, spread_price=bid_ask_spread,
    )
    strategy_signal = strategy_research.get("selected_signal")
    # Compare BUY and SELL evidence independently for every MTF candidate.
    # This is diagnostics only: it never filters or reverses the live candidate.
    h4_reference_direction = "BUY" if features_by_timeframe["H4"]["ema50"] > features_by_timeframe["H4"]["ema200"] else "SELL" if features_by_timeframe["H4"]["ema50"] < features_by_timeframe["H4"]["ema200"] else "BUY"
    direction_reference = analysis["direction"] if analysis["direction"] in {"BUY", "SELL"} else strategy_signal if strategy_signal in {"BUY", "SELL"} else h4_reference_direction
    directional_intelligence = evaluate_directional_intelligence(
        features_by_timeframe, current_signal=direction_reference,
    )

    # A confirmed breakout is an independent setup, not a trend-continuation
    # setup. Previously it was evaluated here, then silently discarded whenever
    # the generic MTF score missed its RSI/structure points. Permit only a
    # completed-close breakout in the already aligned H4/H1 direction, with the
    # strategy lab's own extension and spread/cost checks passed.
    h4_direction = "BUY" if features_by_timeframe["H4"]["ema50"] > features_by_timeframe["H4"]["ema200"] else "SELL" if features_by_timeframe["H4"]["ema50"] < features_by_timeframe["H4"]["ema200"] else "WAIT"
    h1_direction = "BUY" if features_by_timeframe["H1"]["ema50"] > features_by_timeframe["H1"]["ema200"] else "SELL" if features_by_timeframe["H1"]["ema50"] < features_by_timeframe["H1"]["ema200"] else "WAIT"
    breakout_confirmed = (
        strategy_research.get("signals", {}).get("breakout", {}).get("signal")
        in {"BUY", "SELL"}
        and strategy_research["signals"]["breakout"]["signal"] == h4_direction == h1_direction
        and strategy_research.get("cost_filter_passed") is True
    )
    execution_strategy_signal = strategy_signal
    if breakout_confirmed and not analysis["ready_for_risk_review"]:
        # The strategy lab's aggregate selector can be WAIT when a valid
        # breakout conflicts with a separate range hypothesis. For this
        # explicitly qualified breakout route, use the breakout's own signal;
        # never let an unrelated hypothesis veto it or silently reverse it.
        execution_strategy_signal = strategy_research["signals"]["breakout"]["signal"]
        analysis = {
            **analysis,
            "direction": execution_strategy_signal,
            "score": max(70, analysis["score"]),
            "classification": "CANDIDATE",
            "ready_for_risk_review": True,
            "reasons": analysis["reasons"] + [
                "Independent completed-bar breakout confirmed in aligned H4/H1 direction; breakout extension and spread filters passed."
            ],
        }

    # The MTF engine is the execution candidate gate. strategy_lab is explicitly
    # research-only: its momentum/extension hypotheses are recorded for forward
    # evaluation and must not veto an otherwise qualified MTF setup. A separately
    # qualified breakout can still promote a WATCH MTF setup above.
    if (not analysis["ready_for_risk_review"]
            or analysis["direction"] not in {"BUY", "SELL"}):
        return {
            "mode": "DEMO", "orders_submitted": False,
            "candidate": False, "signal": "WAIT",
            "score": analysis["score"], "classification": analysis["classification"],
            "reasons": analysis["reasons"],
            "strategy_research": strategy_research,
            "directional_intelligence": directional_intelligence,
            "strategy_gate": {
                "required_direction": analysis["direction"],
                "selected_direction": execution_strategy_signal,
                "passed": execution_strategy_signal == analysis["direction"],
                "research_only": True,
                "vetoes_execution": False,
            },
        }
    if research_only:
        return {
            "mode": "DEMO",
            "candidate": analysis["direction"] in {"BUY", "SELL"},
            "signal": analysis["direction"],
            "score": analysis["score"],
            "classification": analysis["classification"],
            "strategy_version": analysis.get("strategy_version"),
            "feature_versions": {
                frame: features_by_timeframe[frame].get("feature_version")
                for frame in ("H4", "H1", "M15")
            },
            "reasons": analysis["reasons"],
            "strategy_research": strategy_research,
            "directional_intelligence": directional_intelligence,
            "research_only": True,
            "execution_enabled": False,
            "orders_submitted": False,
        }
    if any(position.get("symbol_id") == contract.get("symbol_id")
           for position in account_state.get("open_positions", [])):
        raise CandidateError("An open position already exists for this symbol.")

    pip_position = int(contract["pip_position"])
    digits = int(contract["digits"])
    if not 2 <= digits <= 10 or not 1 <= pip_position <= digits:
        raise CandidateError("Broker pip precision is invalid.")
    pip_size = 10 ** (-pip_position)
    spread_pips = (ask - bid) / pip_size
    entry = ask if analysis["direction"] == "BUY" else bid
    m15 = features_by_timeframe["M15"]
    atr = float(m15["atr14"])
    recent_high = float(m15["market_structure"]["recent_high"])
    recent_low = float(m15["market_structure"]["recent_low"])
    if not all(isfinite(v) and v > 0 for v in (atr, recent_high, recent_low)):
        raise CandidateError("M15 ATR or market structure is invalid.")

    price_step = max(Decimal("0.00001"), Decimal(1).scaleb(-digits))
    entry_d = Decimal(str(entry))
    if analysis["direction"] == "BUY":
        raw_stop = Decimal(str(min(recent_low - 0.1 * atr, entry - 1.5 * atr)))
        stop = float((raw_stop / price_step).to_integral_value(rounding=ROUND_FLOOR) * price_step)
        stop_distance = entry_d - Decimal(str(stop))
        raw_take = entry_d + (stop_distance * Decimal("2"))
        take = float((raw_take / price_step).to_integral_value(rounding=ROUND_CEILING) * price_step)
    else:
        raw_stop = Decimal(str(max(recent_high + 0.1 * atr, entry + 1.5 * atr)))
        stop = float((raw_stop / price_step).to_integral_value(rounding=ROUND_CEILING) * price_step)
        stop_distance = Decimal(str(stop)) - entry_d
        raw_take = entry_d - (stop_distance * Decimal("2"))
        take = float((raw_take / price_step).to_integral_value(rounding=ROUND_FLOOR) * price_step)

    try:
        spread_to_atr = (ask - bid) / atr if wanted == GOLD_SYMBOL else None
        sizing = size_verified_demo_trade(
            contract=contract, conversion_snapshot=conversion_snapshot,
            account_state=account_state, side=analysis["direction"],
            entry=entry, stop_loss=stop, take_profit=take,
            bid=bid, ask=ask, quote_age_seconds=age,
            spread_pips=spread_pips, spread_to_atr=spread_to_atr, risk_pct=risk_pct,
        )
    except DemoRiskError as exc:
        raise CandidateError(str(exc)) from exc
    signal_key = make_signal_key(
        account_id=account_state["account_id"],
        symbol=wanted, side=analysis["direction"],
        strategy_version=analysis["strategy_version"],
        h4_timestamp=features_by_timeframe["H4"]["last_timestamp"],
        h1_timestamp=features_by_timeframe["H1"]["last_timestamp"],
        m15_timestamp=features_by_timeframe["M15"]["last_timestamp"],
    )
    client_order_id = make_client_order_id(
        account_id=account_state["account_id"], signal_key=signal_key,
    )
    return {
        **sizing,
        "signal_key": signal_key,
        "client_order_id": client_order_id,
        "candidate": True,
        "signal": analysis["direction"],
        "score": analysis["score"],
        "classification": analysis["classification"],
        "strategy_version": analysis["strategy_version"],
        "feature_versions": {
            frame: features_by_timeframe[frame].get("feature_version")
            for frame in ("H4", "H1", "M15")
        },
        "entry_price": entry,
        "stop_loss": stop,
        "take_profit": take,
        "quote_age_seconds": age,
        "bid_age_seconds": bid_age,
        "ask_age_seconds": ask_age,
        "spread_pips": spread_pips,
        "spread_to_atr": spread_to_atr,
        "reasons": analysis["reasons"],
        "strategy_research": strategy_research,
        "directional_intelligence": directional_intelligence,
        "orders_submitted": False,
    }
