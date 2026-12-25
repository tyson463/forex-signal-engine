"""Single-candle DEMO execution handoff with persistent idempotency.

This module is called only by the dedicated worker. It rebuilds fresh broker
state for every completed candle and delegates final checks/submission to the
existing protected DEMO execution module.
"""
from __future__ import annotations

from datetime import datetime, timezone
import logging
import os
from math import isfinite
import time
from concurrent.futures import ThreadPoolExecutor

from config import DEFAULT_RISK_LIMITS
from candle_candidate_engine import build_demo_candle_candidate
from directional_assessment import assess_direction
from candle_shadow_evaluator import calculate_atr
from ctrader_account_state import fetch_demo_account_state
from ctrader_contract_data import fetch_demo_symbol_contract
from ctrader_conversion_quotes import fetch_demo_conversion_quotes
from ctrader_daily_loss import fetch_demo_daily_history, summarise_daily_loss, nairobi_daily_history_window
from ctrader_spot_prices import fetch_demo_spot_prices
from ctrader_expected_margin import (
    candidate_margin_volumes, select_margin_compatible_volume,
    fetch_demo_expected_margin,
)
from demo_execution import (
    execute_reserved_demo_market_order, _preflight, DemoExecutionError,
    DemoExecutionNotSentError,
)
from order_ledger import (
    order_fingerprint, reserve_order_intent, transition_order_intent,
    has_unresolved_order_intent_for_symbol,
)

logger = logging.getLogger("candle-demo-execution")


def _log_daily_risk_snapshot(symbol, daily):
    """Log the verified daily-loss components behind each execution gate."""
    logger.info(
        "CANDLE_DAILY_RISK symbol=%s status=%s daily_loss_pct=%.6f "
        "limit_pct=%.6f daily_pnl=%.2f day_start_balance=%.2f "
        "realized_pnl=%.2f unrealized_pnl=%.2f cashflow_adjustment=%.2f",
        symbol, daily["daily_loss_status"], float(daily["daily_loss_pct"]),
        DEFAULT_RISK_LIMITS.max_daily_loss_pct, float(daily["daily_pnl"]),
        float(daily["day_start_balance"]), float(daily["realized_pnl"]),
        float(daily["unrealized_pnl"]), float(daily["cashflow_adjustment"]),
    )


class CandleExecutionPipelineError(RuntimeError):
    """Raised when a single-candle DEMO execution cannot be safely prepared."""


def _common_credentials(token):
    return {
        "client_id": os.environ["CTRADER_CLIENT_ID"],
        "client_secret": os.environ["CTRADER_CLIENT_SECRET"],
        "access_token": token,
    }


def _fetch_concurrently(*calls):
    """Run independent broker reads together without changing their results."""
    if not calls:
        return ()
    with ThreadPoolExecutor(max_workers=len(calls)) as pool:
        futures = [pool.submit(call) for call in calls]
        return tuple(future.result() for future in futures)


def _fetch_pair_concurrently(first, second):
    return _fetch_concurrently(first, second)


def _no_candidate_execution_result(symbol, candidate):
    """Return a safe, retryable diagnostic when fresh data rejects a candle."""
    candidate_decision = candidate.get("decision")
    candidate_reason = (
        candidate_decision.get("reason")
        if isinstance(candidate_decision, dict) else None
    ) or candidate.get("reason") or "Fresh broker quote and candle no longer satisfy the entry conditions."
    return {
        "status": "NO_CANDIDATE", "signal": "WAIT", "symbol": symbol,
        "reason": str(candidate_reason)[:240],
        "candidate_signal": (
            candidate_decision.get("signal")
            if isinstance(candidate_decision, dict) else candidate.get("signal")
        ),
        "cost_status": (
            candidate_decision.get("cost_status")
            if isinstance(candidate_decision, dict) else None
        ),
        "spread_pips": (
            candidate_decision.get("spread_pips")
            if isinstance(candidate_decision, dict) else None
        ),
        "candle_age_seconds": (
            candidate_decision.get("candle_age_seconds")
            if isinstance(candidate_decision, dict) else None
        ),
        "orders_submitted": False, "submission_state": "NOT_SENT",
        "retry_allowed": True,
    }


def _execution_signal_audit_fields(decision, candidate):
    """Bind the persisted signal to the freshly rebuilt broker-order side."""
    signal = candidate.get("signal") if isinstance(candidate, dict) else None
    side = candidate.get("side") if isinstance(candidate, dict) else None
    if signal not in {"BUY", "SELL"} or side != signal:
        raise CandleExecutionPipelineError(
            "Fresh candidate signal and execution side disagree; no order may be sent."
        )
    return {
        "signal": signal,
        "side": side,
        "scan_signal": decision.get("signal") if isinstance(decision, dict) else None,
        "scan_candle_timestamp": (
            decision.get("candle_timestamp") if isinstance(decision, dict) else None
        ),
        "executed_candle_timestamp": candidate.get("candle_timestamp"),
        "direction_selection": candidate.get("direction_selection"),
        "planned_entry_price": candidate.get("entry_price"),
        "planned_stop_loss_price": candidate.get("stop_loss"),
        "planned_take_profit_price": candidate.get("take_profit"),
        "planned_volume_protocol_units": candidate.get("volume_protocol_units"),
    }


def _fresh_completed_m1_context(
    history_result, *, now_timestamp, max_age_seconds=90,
    preferred_candle_timestamp=None,
):
    """Keep the triggering closed candle while fresh; otherwise use the newest one."""

    rows = history_result.get("candles") if isinstance(history_result, dict) else None
    if not isinstance(rows, list):
        raise CandleExecutionPipelineError("Fresh M1 history response is incomplete.")
    normalized = []
    for row in rows:
        if not isinstance(row, dict) or row.get("complete") is not True:
            continue
        item = dict(row)
        stamp = item.get("timestamp")
        try:
            stamp = float(stamp)
        except (TypeError, ValueError):
            continue
        if not isfinite(stamp) or stamp <= 0:
            continue
        if stamp > 10_000_000_000:
            stamp /= 1000.0
        item["timestamp"] = stamp
        if stamp + 60 <= now_timestamp:
            normalized.append(item)
    normalized.sort(key=lambda item: item["timestamp"])
    if len(normalized) < 15:
        raise CandleExecutionPipelineError("Fresh M1 history has fewer than 15 completed candles.")
    candle = normalized[-1]
    if preferred_candle_timestamp is not None:
        try:
            preferred_stamp = float(preferred_candle_timestamp)
            if preferred_stamp > 10_000_000_000:
                preferred_stamp /= 1000.0
        except (TypeError, ValueError, OverflowError):
            preferred_stamp = None
        if preferred_stamp is not None:
            preferred = next(
                (row for row in normalized if row["timestamp"] == preferred_stamp),
                None,
            )
            if preferred is not None:
                preferred_age = now_timestamp - (preferred["timestamp"] + 60)
                if 0 <= preferred_age <= max_age_seconds:
                    candle = preferred
    age = now_timestamp - (candle["timestamp"] + 60)
    if age < 0 or age > max_age_seconds:
        raise CandleExecutionPipelineError(
            f"Latest usable completed M1 candle is stale ({age:.1f}s); no order was sent."
        )
    # If the original trigger candle is still fresh, later completed bars
    # must not leak into its ATR. Use only history at or before the selected
    # execution candle so the candidate geometry has no look-ahead data.
    candle_history = [
        row for row in normalized
        if row["timestamp"] <= candle["timestamp"]
    ]
    atr = calculate_atr(candle_history, period=14)
    if atr is None or not isfinite(float(atr)) or float(atr) <= 0:
        raise CandleExecutionPipelineError("Fresh M1 history could not produce a valid ATR.")
    return candle, float(atr), age


def _assess_refreshed_direction(history_result, *, candle_timestamp, now_timestamp):
    """Assess only completed M1 bars up to the exact candle selected for execution."""
    rows = history_result.get("candles") if isinstance(history_result, dict) else None
    if not isinstance(rows, list):
        raise CandleExecutionPipelineError("Fresh M1 history is unavailable for directional reassessment.")
    completed = []
    target = float(candle_timestamp)
    if target > 10_000_000_000:
        target /= 1000.0
    for row in rows:
        if not isinstance(row, dict) or row.get("complete") is not True:
            continue
        item = dict(row)
        try:
            stamp = float(item.get("timestamp"))
        except (TypeError, ValueError):
            continue
        if stamp > 10_000_000_000:
            stamp /= 1000.0
        if not isfinite(stamp) or stamp <= 0 or stamp + 60 > now_timestamp or stamp > target:
            continue
        item["timestamp"] = stamp
        completed.append(item)
    completed.sort(key=lambda item: item["timestamp"])
    if not completed or completed[-1]["timestamp"] != target:
        raise CandleExecutionPipelineError(
            "Directional reassessment does not contain the exact execution candle."
        )
    assessment = assess_direction(completed)
    return assessment


def execute_completed_candle(*, decision, account_id, token_provider, db_connect, authorized_accounts=None, refresh_history=None):
    """Serialize account-level entry checks and submit at most one protected DEMO order."""
    if not isinstance(decision, dict) or decision.get("signal") not in {"BUY", "SELL"}:
        return {"status": "SKIPPED", "reason": "not_an_entry_signal", "orders_submitted": False}
    # Session-level PostgreSQL lock serializes M1 entries across overlapping
    # minute scans and Render request threads for this one broker account.
    with db_connect() as lock_conn:
        lock_conn.execute("SELECT pg_advisory_lock(%s)", (int(account_id),))
        try:
            return _execute_locked_candle(
                decision=decision, account_id=account_id,
                token_provider=token_provider, db_connect=db_connect,
                authorized_accounts=authorized_accounts,
                refresh_history=refresh_history,
            )
        finally:
            lock_conn.execute("SELECT pg_advisory_unlock(%s)", (int(account_id),))


def _execute_locked_candle(*, decision, account_id, token_provider, db_connect, authorized_accounts=None, refresh_history=None):
    """Build fresh broker state, reserve an intent, then submit once; ambiguity is never retried."""
    pipeline_started = time.perf_counter()
    candle = decision.get("_completed_candle")
    atr = decision.get("_atr")
    symbol = str(decision.get("symbol") or "").upper()
    if not isinstance(candle, dict) or atr is None or not symbol:
        raise CandleExecutionPipelineError("Completed candle, ATR or symbol context is missing.")
    # An ambiguous order blocks retries for that pair only. Other pairs may
    # proceed through the normal account-wide position/pending-order risk gates.
    with db_connect() as conn:
        if has_unresolved_order_intent_for_symbol(
            conn, account_id=account_id, symbol=symbol,
        ):
            return {
                "status": "BLOCKED_UNRESOLVED_SYMBOL_INTENT",
                "symbol": symbol, "orders_submitted": False,
                "reason": "A prior broker submission for this symbol still requires reconciliation.",
            }

    token = token_provider()
    common = _common_credentials(token)
    # Capture the daily-history window once. The initial account snapshot,
    # symbol contract and daily history are independent reads and can start
    # together. The second account snapshot must happen only AFTER daily
    # history completes, preserving the original balance-version consistency
    # check across the risk-history read.
    now = datetime.now(timezone.utc)
    from_ms, to_ms = nairobi_daily_history_window(now)
    stage_started = time.perf_counter()
    before, contract, daily_history = _fetch_concurrently(
        lambda: fetch_demo_account_state(**common, account_id=account_id, authorized_accounts=authorized_accounts),
        lambda: fetch_demo_symbol_contract(**common, account_id=account_id, symbol=symbol, authorized_accounts=authorized_accounts),
        lambda: fetch_demo_daily_history(
            **common, account_id=account_id,
            from_timestamp=from_ms, to_timestamp=to_ms,
            authorized_accounts=authorized_accounts,
        ),
    )
    initial_reads_ms = round((time.perf_counter() - stage_started) * 1000)
    logger.info("CANDLE_PREFLIGHT_TIMING symbol=%s stage=initial_account_contract_daily_ms duration_ms=%s", symbol, initial_reads_ms)
    if before.get("mode") != "DEMO" or before.get("account_id") != account_id:
        raise CandleExecutionPipelineError("Selected account is not verified DEMO.")
    if before.get("balance_version") is None:
        raise CandleExecutionPipelineError("Broker balance version is missing.")
    if before.get("deposit_asset_id") is None:
        raise CandleExecutionPipelineError("Broker deposit asset is missing.")

    # Refresh the candle AFTER the slower daily-risk read. The scan's original
    # M1 candle may be over 90 seconds old by this point. We never relax the
    # freshness limit: a newer completed candle must independently reproduce
    # an entry signal or the candidate is safely not sent.
    execution_direction_assessment = decision.get("direction_assessment")
    if refresh_history is not None:
        refresh_started = time.perf_counter()
        fresh_history = refresh_history(symbol=symbol, period="M1", count=200)
        refreshed_now = datetime.now(timezone.utc).timestamp()
        candle, atr, refreshed_age = _fresh_completed_m1_context(
            fresh_history,
            now_timestamp=refreshed_now,
            preferred_candle_timestamp=decision.get("_completed_candle", {}).get("timestamp"),
        )
        # Never pair a refreshed execution candle with a stale scan-time assessment.
        # Recompute from the same completed history, ending exactly at the candle
        # that will be sized and submitted.
        execution_direction_assessment = _assess_refreshed_direction(
            fresh_history, candle_timestamp=candle["timestamp"],
            now_timestamp=refreshed_now,
        )
        logger.info(
            "CANDLE_PREFLIGHT_TIMING symbol=%s stage=fresh_m1_refresh_ms duration_ms=%s candle_age_seconds=%.1f candle_timestamp=%s",
            symbol, round((time.perf_counter() - refresh_started) * 1000),
            refreshed_age, candle["timestamp"],
        )

    # Only after the daily-history response is complete, fetch the second
    # account snapshot. Spot and conversion quotes are independent of it and
    # can share the same network wait. Conversion uses the first snapshot's
    # deposit asset; equality is verified before the candidate can proceed.
    stage_started = time.perf_counter()
    after, spot, conversion = _fetch_concurrently(
        lambda: fetch_demo_account_state(**common, account_id=account_id, authorized_accounts=authorized_accounts),
        lambda: fetch_demo_spot_prices(
            **common, account_id=account_id, symbols=(symbol,), authorized_accounts=authorized_accounts,
        ),
        lambda: fetch_demo_conversion_quotes(
            **common, account_id=account_id,
            source_asset_id=contract["contract"]["quote_asset_id"],
            deposit_asset_id=before["deposit_asset_id"],
            authorized_accounts=authorized_accounts,
        ),
    )
    refreshed_reads_ms = round((time.perf_counter() - stage_started) * 1000)
    logger.info("CANDLE_PREFLIGHT_TIMING symbol=%s stage=refreshed_account_spot_conversion_ms duration_ms=%s", symbol, refreshed_reads_ms)
    if (
        after.get("balance_version") != before.get("balance_version")
        or after.get("balance") != before.get("balance")
        or after.get("mode") != "DEMO"
        or after.get("account_id") != account_id
        or after.get("deposit_asset_id") != before.get("deposit_asset_id")
    ):
        raise CandleExecutionPipelineError("Account changed during daily-risk reconciliation; candidate discarded.")
    daily = summarise_daily_loss(
        account_id=account_id,
        deals_response=daily_history["deals"],
        cashflow_response=daily_history["cashflows"],
        current_balance=after["balance"],
        current_equity=after["equity"],
        net_unrealized_pnl=after["net_unrealized_pnl"],
        money_digits=after["money_digits"],
        bonus_balances={
            "manager_bonus": after["manager_bonus"],
            "ib_bonus": after["ib_bonus"],
            "non_withdrawable_bonus": after["non_withdrawable_bonus"],
        },
        from_timestamp=from_ms, to_timestamp=to_ms,
    )
    _log_daily_risk_snapshot(symbol, daily)
    verified_account = {
        **after, **daily,
        "token_trade_permission_confirmed": daily_history.get("trade_permission_confirmed"),
        "token_permission_scope": daily_history.get("permission_scope"),
        "as_of_utc": datetime.now(timezone.utc).isoformat(),
    }

    stage_started = time.perf_counter()
    candidate = build_demo_candle_candidate(
        symbol=symbol, candle=candle, atr=atr,
        quote_snapshot=spot, contract_response=contract,
        conversion_snapshot=conversion, account_state=verified_account,
        now_timestamp=datetime.now(timezone.utc).timestamp(),
        direction_assessment=execution_direction_assessment,
        assessment_candle_timestamp=candle.get("timestamp"),
    )
    if isinstance(execution_direction_assessment, dict):
        candidate["direction_assessment"] = execution_direction_assessment
    candidate_build_ms = round((time.perf_counter() - stage_started) * 1000)
    logger.info(
        "CANDLE_PREFLIGHT_TIMING symbol=%s stage=candidate_build_ms duration_ms=%s total_before_candidate_ms=%s",
        symbol, candidate_build_ms, round((time.perf_counter() - pipeline_started) * 1000),
    )
    if not candidate.get("candidate"):
        return _no_candidate_execution_result(symbol, candidate)
    candidate_audit = _execution_signal_audit_fields(decision, candidate)

    # Broker margin is checked before reserving or sending an order. Stop-loss
    # sizing remains the upper risk bound; margin may only reduce that volume.
    try:
        if verified_account.get("is_limited_risk"):
            return {
                "status": "BLOCKED_MARGIN_MODEL_UNSUPPORTED", "symbol": symbol,
                "orders_submitted": False,
                "reason": "Limited-risk GSL margin calculation is not covered by the standard expected-margin estimate.",
            }
        if int(verified_account.get("pending_orders_count", 0)) > 0:
            return {
                "status": "BLOCKED_PENDING_ORDER_MARGIN", "symbol": symbol,
                "orders_submitted": False,
                "reason": "Existing pending orders make available margin uncertain.",
            }
        free_margin = verified_account.get("free_margin")
        if not verified_account.get("used_margin_verified") or free_margin is None or float(free_margin) <= 0:
            return {
                "status": "BLOCKED_MARGIN_UNVERIFIED", "symbol": symbol,
                "orders_submitted": False,
                "reason": "Broker used margin or free margin could not be verified.",
            }
        original_volume = int(candidate["volume_protocol_units"])
        trial_volumes = candidate_margin_volumes(
            original_volume, int(contract["contract"]["min_volume"]),
            int(contract["contract"]["step_volume"]),
        )
        stage_started = time.perf_counter()
        margin_snapshot = fetch_demo_expected_margin(
            **common, account_id=account_id,
            symbol_id=int(candidate["symbol_id"]), volumes=trial_volumes,
            fallback_money_digits=int(verified_account["money_digits"]),
            authorized_accounts=authorized_accounts,
        )
        logger.info(
            "CANDLE_PREFLIGHT_TIMING symbol=%s stage=expected_margin_ms duration_ms=%s total_ms=%s",
            symbol, round((time.perf_counter() - stage_started) * 1000),
            round((time.perf_counter() - pipeline_started) * 1000),
        )
        if (margin_snapshot.get("mode") != "DEMO"
                or margin_snapshot.get("account_id") != account_id
                or margin_snapshot.get("symbol_id") != int(candidate["symbol_id"])
                or margin_snapshot.get("orders_submitted") is not False):
            return {
                "status": "BLOCKED_MARGIN_UNVERIFIED", "symbol": symbol,
                "orders_submitted": False,
                "reason": "Broker expected-margin response failed account/symbol verification.",
            }
        margin_choice = select_margin_compatible_volume(
            margins=margin_snapshot["margins"], side=candidate["side"],
            free_margin=float(free_margin), reserve_fraction=0.50,
        )
        if margin_choice is None:
            return {
                "status": "BLOCKED_INSUFFICIENT_MARGIN", "symbol": symbol,
                "orders_submitted": False,
                "reason": "Even the broker minimum volume exceeds the reserved free-margin limit.",
                "free_margin": float(free_margin),
            }
        selected_volume = int(margin_choice["volume"])
        candidate["expected_margin"] = float(margin_choice["required_margin"])
        candidate["margin_reserve_fraction"] = 0.50
        if selected_volume > original_volume:
            raise CandleExecutionPipelineError("Broker margin selector exceeded the stop-loss-sized volume.")
        scale = selected_volume / original_volume
        candidate["volume_protocol_units"] = selected_volume
        candidate["volume_underlying_units"] = selected_volume / 100
        candidate["risk_budget"] = float(candidate["risk_budget"]) * scale
        candidate["estimated_stop_loss"] = float(candidate["estimated_stop_loss"]) * scale
        margin_sizing = {
            **margin_choice,
            "original_risk_sized_volume": original_volume,
            "selected_volume": selected_volume,
            "volume_reduced_for_margin": selected_volume < original_volume,
            "broker_expected_margin_verified": True,
        }
    except Exception as exc:
        logger.warning("CANDLE_MARGIN_CHECK symbol=%s status=BLOCKED reason_type=%s", symbol, type(exc).__name__)
        return {
            "status": "BLOCKED_MARGIN_CHECK_FAILED", "symbol": symbol,
            "orders_submitted": False,
            "reason": "Broker margin could not be verified; no order was sent.",
        }

    relative_stop = int(round(abs(candidate["entry_price"] - candidate["stop_loss"]) * 100000))
    relative_target = int(round(abs(candidate["take_profit"] - candidate["entry_price"]) * 100000))
    if relative_stop <= 0 or relative_target <= 0:
        raise CandleExecutionPipelineError("Broker-relative protection distances are invalid.")
    # Persist intended protection alongside the eventual broker-confirmed prices.
    # This makes later manual-close / missing-stop-loss investigations auditable.
    candidate_audit.update({
        "planned_entry_price": float(candidate["entry_price"]),
        "planned_stop_loss_price": float(candidate["stop_loss"]),
        "planned_take_profit_price": float(candidate["take_profit"]),
        "planned_relative_stop_loss_units": relative_stop,
        "planned_relative_take_profit_units": relative_target,
        "planned_volume_protocol_units": int(candidate["volume_protocol_units"]),
    })
    fingerprint = order_fingerprint(
        account_id=account_id, symbol_id=int(candidate["symbol_id"]),
        side=candidate["side"], volume=int(candidate["volume_protocol_units"]),
        relative_stop_loss=relative_stop,
        relative_take_profit=relative_target,
        client_order_id=candidate["client_order_id"],
    )

    with db_connect() as conn:
        reserved = reserve_order_intent(
            conn, account_id=account_id, signal_key=candidate["signal_key"],
            client_order_id=candidate["client_order_id"],
            request_fingerprint=fingerprint,
        )
    if not reserved["created"]:
        return {
            "status": "DUPLICATE_OR_ALREADY_PROCESSED",
            "intent_state": reserved["state"],
            "orders_submitted": (
                None if reserved["state"] in {"SENT", "UNKNOWN"}
                else reserved["state"] in {"FILLED_UNVERIFIED", "PROTECTED"}
            ),
        }

    try:
        _preflight(
            candidate=candidate, account_state=verified_account, account_id=account_id,
        )
    except DemoExecutionError as exc:
        with db_connect() as conn:
            transition_order_intent(
                conn, account_id=account_id,
                client_order_id=candidate["client_order_id"],
                target_state="ABORTED",
                details={"preflight_rejected": str(exc)[:240], "orders_submitted": False},
            )
        return {"status": "PREFLIGHT_REJECTED", "orders_submitted": False, "reason": str(exc)}

    with db_connect() as conn:
        transition_order_intent(
            conn, account_id=account_id,
            client_order_id=candidate["client_order_id"],
            target_state="SENT",
            details={
                "strategy_version": candidate["strategy_version"],
                "symbol": symbol,
                "candle_timestamp": candidate["candle_timestamp"],
                # Preserve the exact signal context that led to this broker
                # attempt alongside the eventual broker-confirmed PnL. This is
                # audit/learning metadata only; it never changes order decisions.
                **candidate_audit,
                "direction_assessment": (
                    candidate.get("direction_assessment")
                    if isinstance(candidate.get("direction_assessment"), dict) else None
                ),
                "candle_context": {
                    key: decision.get(key)
                    for key in (
                        "reason", "pre_cost_signal", "body_ratio",
                        "close_location", "range_to_atr", "atr_pips",
                        "spread_pips", "spread_to_atr", "cost_status",
                    )
                    if decision.get(key) is not None
                },
            },
        )
    try:
        result = execute_reserved_demo_market_order(
            **common, account_id=account_id, candidate=candidate,
            account_state=verified_account, intent_state="SENT",
            authorized_accounts=authorized_accounts,
            daily_history_snapshot=daily_history,
        )
    except DemoExecutionNotSentError as exc:
        # The broker request was never transmitted. Mark this as a proven
        # pre-send abort so a later fresh quote/candidate may safely retry.
        with db_connect() as conn:
            transition_order_intent(
                conn, account_id=account_id,
                client_order_id=candidate["client_order_id"],
                target_state="ABORTED",
                details={"reason": str(exc)[:240], "orders_submitted": False,
                         "submission_state": "NOT_SENT", "retry_allowed": True},
            )
        logger.info("CANDLE_EXECUTION symbol=%s status=NOT_SENT reason=%s",
                    symbol, str(exc)[:160])
        return {"status": "NOT_SENT", "symbol": symbol, "orders_submitted": False,
                "retry_allowed": True, "reason": str(exc)[:240]}
    except Exception as exc:
        # Once the actual broker send may have happened, ambiguity is preserved.
        # have accepted the request before the transport failed. Never retry.
        with db_connect() as conn:
            transition_order_intent(
                conn, account_id=account_id,
                client_order_id=candidate["client_order_id"],
                target_state="UNKNOWN",
                details={"reason": str(exc)[:240], "retry_allowed": False,
                         "submission_state": "UNKNOWN"},
            )
        raise

    result.update(candidate_audit)
    result["margin_sizing"] = margin_sizing
    status = result.get("status")
    if status == "FILLED_AND_PROTECTED" and result.get("protection_verified") is True:
        with db_connect() as conn:
            transition_order_intent(
                conn, account_id=account_id, client_order_id=candidate["client_order_id"],
                target_state="FILLED_UNVERIFIED", details=result,
            )
            transition_order_intent(
                conn, account_id=account_id, client_order_id=candidate["client_order_id"],
                target_state="PROTECTED", details=result,
            )
    elif status == "REJECTED":
        target = "REJECTED"
        with db_connect() as conn:
            transition_order_intent(
                conn, account_id=account_id, client_order_id=candidate["client_order_id"],
                target_state=target, details=result,
            )
    elif status == "NOT_SENT" and result.get("orders_submitted") is False:
        with db_connect() as conn:
            transition_order_intent(
                conn, account_id=account_id, client_order_id=candidate["client_order_id"],
                target_state="ABORTED", details=result,
            )
    else:
        with db_connect() as conn:
            transition_order_intent(
                conn, account_id=account_id, client_order_id=candidate["client_order_id"],
                target_state="UNKNOWN", details={**result, "retry_allowed": False},
            )
    logger.info(
        "CANDLE_EXECUTION symbol=%s side=%s status=%s submitted=%s",
        symbol, candidate["side"], status, result.get("orders_submitted"),
    )
    return result
