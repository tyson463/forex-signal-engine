"""Build a broker-sized DEMO order candidate from one completed M1 impulse candle.

This module only prepares candidates. The existing order ledger and DEMO
execution pipeline remain responsible for idempotency, preflight and submission.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, ROUND_FLOOR, ROUND_CEILING
from math import isfinite

from candle_opportunity import STRATEGY_VERSION, evaluate_candle_opportunity
from config import DEFAULT_RISK_LIMITS, EXECUTION_SYMBOLS
from demo_risk import DemoRiskError, size_verified_demo_trade
from order_ledger import make_client_order_id, make_signal_key


class CandleCandidateError(ValueError):
    """Raised when a single-candle signal cannot be safely sized."""


def build_demo_candle_candidate(
    *, symbol, candle, atr, quote_snapshot, contract_response,
    conversion_snapshot, account_state, now_timestamp=None, risk_pct=0.5,
    direction_assessment=None, assessment_candle_timestamp=None,
):
    """Return a fully sized, not-submitted DEMO candidate from one M1 candle."""
    wanted = "".join(ch for ch in str(symbol).upper() if ch.isalpha())
    if wanted not in EXECUTION_SYMBOLS:
        raise CandleCandidateError("Only configured DEMO FX majors are eligible.")
    if not isinstance(contract_response, dict) or contract_response.get("mode") != "DEMO":
        raise CandleCandidateError("Verified DEMO broker contract is required.")
    contract = contract_response.get("contract")
    if not isinstance(contract, dict) or "".join(
        ch for ch in str(contract.get("symbol_name", "")).upper() if ch.isalpha()
    ) != wanted:
        raise CandleCandidateError("Broker contract does not match the requested symbol.")
    if not isinstance(quote_snapshot, dict) or quote_snapshot.get("mode") != "DEMO":
        raise CandleCandidateError("A verified DEMO quote snapshot is required.")
    if quote_snapshot.get("account_id") != account_state.get("account_id"):
        raise CandleCandidateError("Quote and account snapshots must belong to the same DEMO account.")

    rows = [
        row for row in quote_snapshot.get("prices", [])
        if "".join(ch for ch in str(row.get("symbol", "")).upper() if ch.isalpha()) == wanted
    ]
    if len(rows) != 1 or rows[0].get("status") != "available":
        raise CandleCandidateError("A unique executable broker quote is unavailable.")
    row = rows[0]
    try:
        bid, ask = float(row["bid"]), float(row["ask"])
        # cTrader event timestamps describe the last market-price update, not
        # when this client received the subscribed snapshot. Prefer the local
        # receive timestamps for freshness; retain broker timestamps as the
        # fallback for older quote providers and deterministic fixtures.
        bid_stamp = float(row.get("bid_received_at", row["bid_timestamp"]))
        ask_stamp = float(row.get("ask_received_at", row["ask_timestamp"]))
        if bid_stamp > 10_000_000_000:
            bid_stamp /= 1000.0
        if ask_stamp > 10_000_000_000:
            ask_stamp /= 1000.0
        now = float(now_timestamp if now_timestamp is not None else datetime.now(timezone.utc).timestamp())
        digits, pip_position = int(contract["digits"]), int(contract["pip_position"])
    except (KeyError, TypeError, ValueError) as exc:
        raise CandleCandidateError("Broker quote or contract precision is incomplete.") from exc
    if not all(isfinite(v) for v in (bid, ask, bid_stamp, ask_stamp, now)):
        raise CandleCandidateError("Broker quote contains non-finite values.")
    bid_age, ask_age = now - bid_stamp, now - ask_stamp
    if any(age < 0 or age > DEFAULT_RISK_LIMITS.max_quote_age_seconds for age in (bid_age, ask_age)):
        raise CandleCandidateError("Broker bid or ask quote is stale.")
    if ask < bid or digits < 2 or not 1 <= pip_position <= digits:
        raise CandleCandidateError("Broker quote or price precision is invalid.")

    pip_size = 10 ** (-pip_position)
    signal = evaluate_candle_opportunity(
        candle=candle, atr=atr, bid=bid, ask=ask,
        bid_timestamp=bid_stamp, ask_timestamp=ask_stamp,
        now_timestamp=now, pip_size=pip_size,
        max_spread_to_atr=DEFAULT_RISK_LIMITS.max_spread_to_atr,
    )
    if signal.get("signal") not in {"BUY", "SELL"}:
        return {
            "mode": "DEMO", "candidate": False, "signal": "WAIT",
            "orders_submitted": False, "execution_enabled": False,
            "research_only": False, "decision": signal,
        }

    side = signal["signal"]
    direction_selection = {
        "impulse_side": side, "selected_side": side,
        "override_applied": False, "reason": "impulse_only_no_fresh_consensus",
    }
    # A same-candle, high-conviction consensus may correct the impulse direction.
    # This changes side, not candidate eligibility, so it does not suppress trade count.
    assessment_matches_candle = False
    try:
        assessment_matches_candle = (
            isinstance(direction_assessment, dict)
            and assessment_candle_timestamp is not None
            and float(assessment_candle_timestamp) == float(candle["timestamp"])
        )
    except (TypeError, ValueError, OverflowError):
        assessment_matches_candle = False
    if assessment_matches_candle:
        try:
            preferred = str(direction_assessment.get("preferred_side", "")).upper()
            score = float(direction_assessment.get("score"))
            components = direction_assessment.get("components") or {}
            structure = str(direction_assessment.get("structure", "")).upper()
            regime = str(direction_assessment.get("market_regime", "")).upper()
            ema = float(components.get("ema_trend"))
            momentum = float(components.get("short_momentum"))
            market_structure = float(components.get("market_structure"))
            structure_side = {"BULLISH": "BUY", "BEARISH": "SELL"}.get(structure)
            structure_conflict = structure_side in {"BUY", "SELL"} and structure_side != side
            preferred_conflict = preferred in {"BUY", "SELL"} and preferred != side
            direction_selection.update({
                "assessment_preferred_side": preferred,
                "assessment_score": score,
                "assessment_structure": structure,
                "assessment_regime": regime,
                "structure_conflict": structure_conflict,
                "preferred_side_conflict": preferred_conflict,
                "conflict_detected": structure_conflict or preferred_conflict,
            })
            aligned = (
                preferred == "BUY" and structure == "BULLISH"
                and regime == "TRENDING_UP"
                and ema > 0 and momentum > 0 and market_structure > 0
            ) or (
                preferred == "SELL" and structure == "BEARISH"
                and regime == "TRENDING_DOWN"
                and ema < 0 and momentum < 0 and market_structure < 0
            )
            # The assessment score is signed: BUY scores are positive and SELL
            # scores are negative. Use absolute strength symmetrically; comparing
            # SELL scores to +65 silently made strong SELL consensus impossible.
            direction_strength = abs(score)
            assessment_is_valid = (
                direction_assessment.get("status") == "ASSESSED"
                and preferred in {"BUY", "SELL"}
                and ((preferred == "BUY" and score > 0)
                     or (preferred == "SELL" and score < 0))
            )
            if (assessment_is_valid and preferred != side
                    and direction_strength >= 65 and aligned):
                side = preferred
                direction_selection = {
                    "impulse_side": signal["signal"], "selected_side": side,
                    "override_applied": True,
                    "reason": "same_candle_high_conviction_trend_momentum_structure_consensus",
                    "assessment_score": score, "assessment_strength": direction_strength,
                    "structure": structure, "market_regime": regime,
                    "ema_trend": ema, "short_momentum": momentum,
                    "market_structure": market_structure,
                    "structure_conflict": structure_conflict,
                    "preferred_side_conflict": preferred_conflict,
                    "conflict_detected": True,
                }
            elif (assessment_is_valid and preferred != side
                  and direction_strength >= 40):
                # A materially opposing completed-candle assessment is not a
                # reason to flip blindly. It is evidence the impulse entry is
                # conflicted; stand aside unless the full high-conviction
                # alignment above justifies a directional correction.
                return {
                    "mode": "DEMO", "candidate": False, "signal": "WAIT",
                    "orders_submitted": False, "execution_enabled": False,
                    "research_only": False,
                    "decision": {
                        **signal,
                        "signal": "WAIT",
                        "reason": "M1 impulse conflicts with material trend, momentum and structure evidence.",
                        "direction_assessment": direction_assessment,
                        "direction_selection": {
                            "impulse_side": signal["signal"],
                            "selected_side": "WAIT",
                            "override_applied": False,
                            "reason": "material_opposing_directional_evidence",
                            "assessment_score": score,
                            "assessment_strength": direction_strength,
                            "market_regime": regime,
                            "structure": structure,
                            "structure_conflict": structure_conflict,
                            "preferred_side_conflict": preferred_conflict,
                            "conflict_detected": True,
                        },
                    },
                }
            else:
                direction_selection = {
                    "impulse_side": signal["signal"], "selected_side": side,
                    "override_applied": False,
                    "reason": "consensus_not_strong_or_not_aligned",
                    "assessment_score": score, "assessment_strength": direction_strength,
                    "market_regime": regime,
                    "assessment_preferred_side": preferred,
                    "assessment_structure": structure,
                    "assessment_regime": regime,
                    "structure_conflict": structure_conflict,
                    "preferred_side_conflict": preferred_conflict,
                    "conflict_detected": structure_conflict or preferred_conflict,
                }
        except (TypeError, ValueError, OverflowError):
            direction_selection["reason"] = "invalid_direction_assessment"
    entry = ask if side == "BUY" else bid
    atr_value = float(atr)
    if not isfinite(atr_value) or atr_value <= 0:
        raise CandleCandidateError("ATR must be finite and positive.")
    # Do not chase a completed M1 impulse after price has already travelled
    # materially away from its close. Also reject a failed impulse that has
    # moved too far back through its close before the broker entry snapshot.
    entry_distance_atr = abs(entry - float(candle["close"])) / atr_value
    max_entry_distance_atr = 0.35
    if entry_distance_atr > max_entry_distance_atr:
        return {
            "mode": "DEMO", "candidate": False, "signal": "WAIT",
            "orders_submitted": False, "execution_enabled": False,
            "research_only": False,
            "decision": {
                **signal,
                "signal": "WAIT",
                "reason": "Entry quote moved too far from the completed signal candle close; avoid chasing or entering a failed impulse.",
                "entry_distance_atr": round(entry_distance_atr, 4),
                "max_entry_distance_atr": max_entry_distance_atr,
                "direction_selection": direction_selection,
            },
        }
    direction_selection["entry_distance_atr"] = round(entry_distance_atr, 4)
    direction_selection["max_entry_distance_atr"] = max_entry_distance_atr
    # Put protection beyond the signal candle extreme with a small ATR buffer.
    # A 2R target is derived from the actual rounded stop distance.
    if side == "BUY":
        stop = min(float(candle["low"]) - 0.10 * atr_value, entry - 0.50 * atr_value)
    else:
        stop = max(float(candle["high"]) + 0.10 * atr_value, entry + 0.50 * atr_value)
    step = Decimal(1).scaleb(-digits)
    entry_d, stop_d = Decimal(str(entry)), Decimal(str(stop))
    if side == "BUY":
        stop_d = (stop_d / step).to_integral_value(rounding=ROUND_FLOOR) * step
        rounded_risk = entry_d - stop_d
        take_d = entry_d + Decimal("2") * rounded_risk
        take_d = (take_d / step).to_integral_value(rounding=ROUND_CEILING) * step
    else:
        stop_d = (stop_d / step).to_integral_value(rounding=ROUND_CEILING) * step
        rounded_risk = stop_d - entry_d
        take_d = entry_d - Decimal("2") * rounded_risk
        take_d = (take_d / step).to_integral_value(rounding=ROUND_FLOOR) * step
    stop, take = float(stop_d), float(take_d)
    spread_pips = (ask - bid) / pip_size
    try:
        sizing = size_verified_demo_trade(
            contract=contract, conversion_snapshot=conversion_snapshot,
            account_state=account_state, side=side, entry=entry,
            stop_loss=stop, take_profit=take, bid=bid, ask=ask,
            quote_age_seconds=max(bid_age, ask_age),
            spread_pips=spread_pips,
            spread_to_atr=(ask - bid) / atr_value,
            risk_pct=risk_pct,
        )
    except DemoRiskError as exc:
        detail = str(exc)
        if "Reward-to-risk ratio is below the configured minimum." in detail:
            risk_distance = abs(entry - stop)
            reward_distance = abs(take - entry)
            observed_rr = reward_distance / risk_distance if risk_distance > 0 else 0.0
            detail += (
                f" [candidate_geometry side={side} entry={entry:.10f} "
                f"stop={stop:.10f} target={take:.10f} "
                f"observed_rr={observed_rr:.8f} "
                f"required_rr={DEFAULT_RISK_LIMITS.min_reward_risk_ratio:.4f}]"
            )
        raise CandleCandidateError(detail) from exc

    stamp = candle["timestamp"]
    signal_key = make_signal_key(
        account_id=int(account_state["account_id"]), symbol=wanted, side=side,
        strategy_version=STRATEGY_VERSION,
        h4_timestamp=stamp, h1_timestamp=stamp, m15_timestamp=stamp,
    )
    return {
        **sizing,
        "mode": "DEMO", "candidate": True, "signal": side, "side": side,
        "symbol": wanted, "entry_price": entry, "stop_loss": stop,
        "take_profit": take, "signal_key": signal_key,
        "client_order_id": make_client_order_id(
            account_id=int(account_state["account_id"]), signal_key=signal_key,
        ),
        "strategy_version": STRATEGY_VERSION,
        "direction_selection": direction_selection,
        "candle_timestamp": int(stamp),
        "quote_age_seconds": max(bid_age, ask_age),
        "orders_submitted": False, "execution_enabled": False,
        "research_only": False, "decision": signal,
    }
