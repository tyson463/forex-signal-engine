"""Stateless, idempotent M1 scanner with an optional guarded DEMO execution handoff.

It evaluates only completed broker M1 candles, persists each decision once,
and calls the separately risk-gated DEMO executor only for newly saved BUY/SELL signals.
"""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone

from candle_shadow_evaluator import CandleShadowEvaluator
from candle_structure_confirmation import evaluate_candle_with_structure
from config import EXECUTION_SYMBOLS
from directional_assessment import assess_direction
from directional_edge_policy import evaluate_paired_direction_edge
from signal_skill_policy import evaluate_engine_directional_skill
from directional_outcomes import (
    ensure_directional_outcome_schema,
    record_two_sided_observation,
    resolve_two_sided_observations,
)

PIP_SIZES = {
    "EURUSD": 0.0001, "GBPUSD": 0.0001, "USDJPY": 0.01,
    "USDCHF": 0.0001, "AUDUSD": 0.0001, "USDCAD": 0.0001,
    "NZDUSD": 0.0001,
}


def _timestamp_seconds(value):
    """Normalize broker epoch timestamps (seconds or milliseconds) to UTC seconds."""
    if value is None:
        return None
    try:
        timestamp = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return timestamp / 1000.0 if timestamp > 10_000_000_000 else timestamp


def ensure_m1_shadow_schema(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS candle_shadow_decisions (
            id BIGSERIAL PRIMARY KEY,
            symbol TEXT NOT NULL,
            candle_timestamp BIGINT NOT NULL,
            signal TEXT NOT NULL,
            strategy_version TEXT NOT NULL,
            decision JSONB NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            UNIQUE (symbol, candle_timestamp, strategy_version)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS m1_scan_runs (
            id BIGSERIAL PRIMARY KEY,
            scanned_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            mode TEXT NOT NULL CHECK (mode = 'DEMO'),
            scanned_symbols INTEGER NOT NULL,
            evaluated_symbols INTEGER NOT NULL,
            signals INTEGER NOT NULL,
            errors JSONB NOT NULL DEFAULT '[]'::jsonb
        )
    """)


def _load_regime_directional_edge(conn, *, account_id, symbol, strategy_version, regime):
    """Return a research-only paired BUY/SELL edge for this symbol and regime."""
    if regime not in {"TRENDING_UP", "TRENDING_DOWN", "RANGE", "TRANSITION"}:
        return {
            "status": "NOT_ASSESSED_NO_REGIME",
            "preferred_side": None,
            "samples": 0,
            "execution_enabled": False,
            "signal_count_impact": 0,
            "research_only": True,
        }
    rows = conn.execute("""
        SELECT (candle_timestamp / 3600) AS hour_bucket,
               AVG(outcome_1h_pips) FILTER (WHERE side = 'BUY') AS buy_pips,
               AVG(outcome_1h_pips) FILTER (WHERE side = 'SELL') AS sell_pips
        FROM directional_outcome_observations
        WHERE account_id = %s
          AND symbol = %s
          AND strategy_version = %s
          AND observed_at >= NOW() - INTERVAL '30 days'
          AND outcome_1h_pips IS NOT NULL
          AND decision_context->'direction_assessment'->>'market_regime' = %s
        GROUP BY hour_bucket
        HAVING COUNT(DISTINCT side) = 2
        ORDER BY hour_bucket DESC
        LIMIT 500
    """, (int(account_id), str(symbol).upper(), str(strategy_version), regime)).fetchall()
    paired = [
        {"buy_pips": row[1], "sell_pips": row[2]}
        for row in rows
        if len(row) >= 3 and row[1] is not None and row[2] is not None
    ]
    result = evaluate_paired_direction_edge(paired)
    result["symbol"] = str(symbol).upper()
    result["market_regime"] = regime
    result["horizon"] = "1h"
    result["lookback_days"] = 30
    return result



def _load_engine_signal_skill(conn, *, account_id, symbol, strategy_version, regime):
    """Compare the engine's actual BUY/SELL choice with the opposite on each candle."""
    if regime not in {"TRENDING_UP", "TRENDING_DOWN", "RANGE", "TRANSITION"}:
        return {
            "status": "NOT_ASSESSED_NO_REGIME",
            "skill_assessment": "UNPROVEN",
            "hourly_blocks": 0,
            "signals": 0,
            "execution_enabled": False,
            "signal_count_impact": 0,
            "research_only": True,
        }
    rows = conn.execute("""
        WITH paired AS (
            SELECT
                (buy.candle_timestamp / 3600) AS hour_bucket,
                CASE WHEN buy.engine_signal = 'BUY'
                     THEN buy.outcome_1h_pips ELSE sell.outcome_1h_pips END AS chosen_pips,
                CASE WHEN buy.engine_signal = 'BUY'
                     THEN sell.outcome_1h_pips ELSE buy.outcome_1h_pips END AS opposite_pips
            FROM directional_outcome_observations AS buy
            JOIN directional_outcome_observations AS sell
              ON sell.account_id = buy.account_id
             AND sell.symbol = buy.symbol
             AND sell.strategy_version = buy.strategy_version
             AND sell.candle_timestamp = buy.candle_timestamp
             AND sell.engine_signal = buy.engine_signal
             AND sell.side = 'SELL'
            WHERE buy.account_id = %s
              AND buy.symbol = %s
              AND buy.strategy_version = %s
              AND buy.side = 'BUY'
              AND buy.engine_signal IN ('BUY', 'SELL')
              AND buy.observed_at >= NOW() - INTERVAL '30 days'
              AND buy.outcome_1h_pips IS NOT NULL
              AND sell.outcome_1h_pips IS NOT NULL
              AND buy.decision_context->'direction_assessment'->>'market_regime' = %s
        )
        SELECT hour_bucket,
               AVG(chosen_pips) AS chosen_pips,
               AVG(opposite_pips) AS opposite_pips,
               COUNT(*) AS signals
        FROM paired
        GROUP BY hour_bucket
        ORDER BY hour_bucket DESC
        LIMIT 500
    """, (int(account_id), str(symbol).upper(), str(strategy_version), regime)).fetchall()
    hourly = [
        {"chosen_pips": row[1], "opposite_pips": row[2], "signals": row[3]}
        for row in rows
        if len(row) >= 4 and row[1] is not None and row[2] is not None
    ]
    result = evaluate_engine_directional_skill(hourly)
    result["symbol"] = str(symbol).upper()
    result["market_regime"] = regime
    result["horizon"] = "1h"
    result["lookback_days"] = 30
    return result


def _persist_decision(conn, decision):
    symbol = str(decision["symbol"]).upper()
    stamp = int(decision["candle_timestamp"])
    version = str(decision.get("strategy_version") or "single-candle-direction-consensus-0.2")
    safe = {k: v for k, v in decision.items() if not k.startswith("_")}
    row = conn.execute("""
        INSERT INTO candle_shadow_decisions
            (symbol, candle_timestamp, signal, strategy_version, decision)
        VALUES (%s, %s, %s, %s, %s::jsonb)
        ON CONFLICT (symbol, candle_timestamp, strategy_version) DO NOTHING
        RETURNING id
    """, (symbol, stamp, str(decision.get("signal", "WAIT")), version,
          json.dumps(safe, default=str))).fetchone()
    return row is not None


def _persist_execution_result(conn, decision, execution_result):
    """Attach the real execution outcome to the saved candle decision for audit."""
    if not isinstance(execution_result, dict):
        return
    allowed = {
        "status", "error_type", "reason", "orders_submitted",
        "submission_state", "retry_allowed", "broker_error",
        "order_id", "position_id", "entry_order_id", "entry_position_id",
        "closing_order_id", "margin_sizing", "candidate_signal",
        "cost_status", "spread_pips", "candle_age_seconds", "direction_selection",
    }
    safe_result = {
        key: value for key, value in execution_result.items()
        if key in allowed
    }
    audit = {
        "execution": safe_result,
        # This row began as a research-style candle decision. Once the guarded
        # execution callback has actually run, make the persisted state explicit
        # so downstream analytics do not misclassify a broker attempt as research.
        "research_only": False,
        "execution_enabled": True,
        "execution_attempted": True,
        "signal": decision.get("signal"),
        "strategy_version": decision.get("strategy_version"),
        "direction_assessment": decision.get("direction_assessment"),
        "candle_context": {
            key: decision.get(key)
            for key in (
                "reason", "pre_cost_signal", "body_ratio", "close_location",
                "range_to_atr", "atr_pips", "spread_pips", "spread_to_atr",
                "cost_status", "candle_timestamp",
            )
            if decision.get(key) is not None
        },
        "execution_recorded_at": datetime.now(timezone.utc).isoformat(),
    }
    conn.execute("""
        UPDATE candle_shadow_decisions
        SET decision = decision || %s::jsonb
        WHERE symbol = %s AND candle_timestamp = %s AND strategy_version = %s
    """, (
        json.dumps(audit, default=str),
        str(decision["symbol"]).upper(),
        int(decision["candle_timestamp"]),
        str(decision.get("strategy_version") or "single-candle-direction-consensus-0.2"),
    ))


def run_m1_shadow_scan(*, account_id, fetch_history, fetch_quotes, connect,
                       now_timestamp=None, symbols=EXECUTION_SYMBOLS,
                       execute_signal=None, candle_period="M1"):
    """Fetch broker M1 data concurrently, evaluate and persist closed candles."""
    if isinstance(account_id, bool) or not isinstance(account_id, int) or account_id <= 0:
        raise ValueError("A verified DEMO account ID is required.")
    if candle_period not in {"M1", "M5", "M15", "H1"}:
        raise ValueError("Only M1, M5, M15 and H1 shadow scans are supported.")
    if candle_period != "M1" and execute_signal is not None:
        raise ValueError("Higher-timeframe scans are strictly research-only.")
    period_seconds = {"M1": 60, "M5": 300, "M15": 900, "H1": 3600}[candle_period]
    strategy_version = "single-candle-direction-consensus-0.2" if candle_period == "M1" else f"single-candle-impulse-0.1-{candle_period}"
    selected = tuple(symbols)
    if not selected or len(set(selected)) != len(selected) or any(s not in PIP_SIZES for s in selected):
        raise ValueError("Only unique configured FX major symbols are supported.")
    # An injected clock is retained for deterministic tests/replays. In production,
    # take the reference time only after history and live quotes have been fetched;
    # otherwise fresh broker timestamps can appear to be in the future relative to
    # the stale scan-start clock captured before the network requests.
    histories = {}
    errors = []
    with ThreadPoolExecutor(max_workers=min(7, len(selected))) as pool:
        jobs = {
            pool.submit(fetch_history, account_id=account_id, symbol=symbol,
                        period=candle_period, count=200): symbol
            for symbol in selected
        }
        for future in as_completed(jobs):
            symbol = jobs[future]
            try:
                histories[symbol] = future.result()
            except Exception as exc:
                errors.append({
                    "symbol": symbol,
                    "error": type(exc).__name__,
                    "reason": str(exc)[:180],
                })

    # Fetch the live quote after historical bars so the bid/ask snapshot is as fresh as possible.
    # Refresh stale completed histories BEFORE taking the live quote snapshot.
    # Slow history refreshes must not age quotes for symbols scanned later.
    history_check_now = float(
        now_timestamp if now_timestamp is not None
        else datetime.now(timezone.utc).timestamp()
    )
    for symbol in selected:
        history_result = histories.get(symbol)
        if not history_result:
            continue
        candles = history_result.get("candles", [])
        if len(candles) < 15 or not isinstance(candles[-1], dict):
            continue
        if candles[-1].get("complete") is not True:
            continue
        candle_stamp = _timestamp_seconds(candles[-1].get("timestamp"))
        max_history_age = period_seconds * 1.5
        if candle_stamp is None or history_check_now - candle_stamp <= max_history_age:
            continue
        try:
            refreshed = fetch_history(
                account_id=account_id, symbol=symbol,
                period=candle_period, count=200,
            )
            refreshed_candles = refreshed.get("candles", []) if isinstance(refreshed, dict) else []
            if (len(refreshed_candles) >= 15
                    and isinstance(refreshed_candles[-1], dict)
                    and refreshed_candles[-1].get("complete") is True):
                histories[symbol] = refreshed
            else:
                errors.append({
                    "symbol": symbol,
                    "error": "stale_history_refresh_incomplete",
                })
        except Exception as exc:
            errors.append({
                "symbol": symbol,
                "error": "stale_history_refresh_failed",
                "reason": str(exc)[:180],
            })

    quotes_result = fetch_quotes(account_id=account_id, symbols=selected)
    quote_by_symbol = {
        row.get("symbol"): row for row in quotes_result.get("prices", [])
        if row.get("status") == "available"
    }
    # Compare broker quote timestamps with a clock sampled after quote retrieval.
    # This prevents network/history latency from making fresh quotes look future-dated.
    now = float(now_timestamp if now_timestamp is not None else datetime.now(timezone.utc).timestamp())

    evaluator = CandleShadowEvaluator(atr_period=14)
    decisions = []
    hybrid_decisions = []
    inserted = 0
    # Keep database transactions short: evaluate candles and perform broker
    # callbacks outside transactions, persisting each decision atomically.
    with connect() as conn:
        ensure_m1_shadow_schema(conn)
        if candle_period == "M1":
            try:
                ensure_directional_outcome_schema(conn)
            except Exception as exc:
                errors.append({
                    "error": "directional_outcome_schema_" + type(exc).__name__,
                    "reason": str(exc)[:180],
                })

    for symbol in selected:
        history_result = histories.get(symbol)
        quote = quote_by_symbol.get(symbol)
        if not history_result:
            continue
        if not quote:
            errors.append({"symbol": symbol, "error": "fresh_quote_unavailable"})
            continue
        def seconds(value):
            if value is None:
                return None
            value = float(value)
            return value / 1000.0 if value > 10_000_000_000 else value

        def normalize_candles(rows):
            # cTrader timestamps can arrive in milliseconds; all strategy layers
            # compare UTC epoch seconds, so normalize every bar before evaluation.
            normalized = []
            for row in rows:
                if not isinstance(row, dict):
                    normalized.append(row)
                    continue
                item = dict(row)
                item["timestamp"] = seconds(item.get("timestamp"))
                normalized.append(item)
            return normalized

        raw_candles = normalize_candles(history_result.get("candles", []))

        def closed_candles(rows):
            # cTrader can mark the newest returned bar complete before its
            # timestamped interval has actually elapsed. Trust both signals:
            # broker complete=true AND timestamp + timeframe <= quote snapshot time.
            eligible = []
            for row in rows:
                if not isinstance(row, dict) or row.get("complete") is not True:
                    continue
                stamp = seconds(row.get("timestamp"))
                if stamp is not None and stamp + period_seconds <= now:
                    eligible.append(row)
            return sorted(eligible, key=lambda row: float(row["timestamp"]))

        candles = closed_candles(raw_candles)
        if len(candles) < 15:
            errors.append({"symbol": symbol, "error": f"insufficient_completed_{candle_period.lower()}_history"})
            continue
        candle = candles[-1]
        candle_stamp = seconds(candle.get("timestamp"))
        max_age = period_seconds * 1.5
        if candle_stamp is not None and now - (candle_stamp + period_seconds) > max_age:
            try:
                refreshed = fetch_history(account_id=account_id, symbol=symbol, period=candle_period, count=200)
                refreshed_candles = closed_candles(normalize_candles(refreshed.get("candles", [])))
                if len(refreshed_candles) >= 15:
                    history_result, candles, candle = refreshed, refreshed_candles, refreshed_candles[-1]
                    candle_stamp = seconds(candle.get("timestamp"))
            except Exception as exc:
                errors.append({"symbol": symbol, "error": "stale_history_refresh_failed", "reason": str(exc)[:180]})
        q = {
            "bid": quote.get("bid"), "ask": quote.get("ask"),
            "bid_timestamp": seconds(quote.get("bid_received_at") or quote.get("bid_timestamp")),
            "ask_timestamp": seconds(quote.get("ask_received_at") or quote.get("ask_timestamp")),
            "broker_bid_timestamp": seconds(quote.get("bid_timestamp")),
            "broker_ask_timestamp": seconds(quote.get("ask_timestamp")),
        }
        # All symbols share one broker quote snapshot. Use the snapshot reference time
        # for every decision so sequential persistence/evaluation work cannot age later
        # symbols past the freshness limit after the quotes were already received.
        evaluation_now = now
        try:
            decision = evaluator.process(
                symbol=symbol, candle=candle, history=candles, quote=q,
                now_timestamp=evaluation_now, pip_size=PIP_SIZES[symbol],
                candle_period_seconds=period_seconds,
                max_candle_age_seconds=period_seconds * 1.5,
                strategy_version=strategy_version,
            )
            decision.update({
                "mode": "DEMO", "account_id": account_id,
                "broker_bid_timestamp": q["broker_bid_timestamp"],
                "broker_ask_timestamp": q["broker_ask_timestamp"],
                "bid_received_at": q["bid_timestamp"],
                "ask_received_at": q["ask_timestamp"],
                "execution_path_armed": execute_signal is not None,
            })
            directional_outcomes_recorded = 0
            direction_assessment = None
            if candle_period == "M1":
                # Assess the same completed candle with independent trend, structure
                # and momentum evidence. The guarded execution builder may use only
                # a same-candle, high-conviction consensus to correct the impulse side.
                try:
                    direction_assessment = assess_direction(candles)
                    decision["direction_assessment"] = direction_assessment
                except (TypeError, ValueError, KeyError) as exc:
                    errors.append({
                        "symbol": symbol,
                        "error": "direction_assessment_" + type(exc).__name__,
                        "reason": str(exc)[:180],
                    })
                # The research journal is deliberately independent of the selected
                # signal: every fresh completed candle records BUY and SELL markouts,
                # including WAIT decisions. Research failures never gate execution.
                quote_ages = (
                    evaluation_now - float(q["bid_timestamp"])
                    if q.get("bid_timestamp") is not None else float("inf"),
                    evaluation_now - float(q["ask_timestamp"])
                    if q.get("ask_timestamp") is not None else float("inf"),
                )
                if all(0 <= age <= period_seconds * 1.5 for age in quote_ages):
                    try:
                        with connect() as conn:
                            resolve_two_sided_observations(
                                conn, account_id=account_id, symbol=symbol,
                                bid=float(q["bid"]), ask=float(q["ask"]),
                                now=datetime.fromtimestamp(evaluation_now, timezone.utc),
                            )
                            directional_outcomes_recorded = record_two_sided_observation(
                                conn, account_id=account_id, symbol=symbol,
                                strategy_version=strategy_version,
                                candle_timestamp=int(candle_stamp),
                                bid=float(q["bid"]), ask=float(q["ask"]),
                                pip_size=PIP_SIZES[symbol],
                                observed_at=datetime.fromtimestamp(evaluation_now, timezone.utc),
                                engine_signal=decision.get("signal", "WAIT"),
                                decision_context={
                                    "candle": {
                                        key: candle.get(key)
                                        for key in ("open", "high", "low", "close", "timestamp")
                                    },
                                    **({"direction_assessment": direction_assessment} if direction_assessment else {}),
                                    **{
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
                    except Exception as exc:
                        errors.append({
                            "symbol": symbol,
                            "error": "directional_outcome_capture_" + type(exc).__name__,
                            "reason": str(exc)[:180],
                        })
                decision["directional_outcomes_recorded"] = directional_outcomes_recorded
                # Historical markouts are grouped into hourly blocks to reduce
                # false confidence from adjacent M1 observations. This is
                # diagnostic only and cannot change the execution side.
                try:
                    regime = (
                        direction_assessment.get("market_regime")
                        if isinstance(direction_assessment, dict) else None
                    )
                    with connect() as conn:
                        decision["directional_edge_policy"] = _load_regime_directional_edge(
                            conn, account_id=account_id, symbol=symbol,
                            strategy_version=strategy_version, regime=regime,
                        )
                except Exception as exc:
                    decision["directional_edge_policy"] = {
                        "status": "UNAVAILABLE",
                        "preferred_side": None,
                        "execution_enabled": False,
                        "signal_count_impact": 0,
                        "research_only": True,
                    }
                    errors.append({
                        "symbol": symbol,
                        "error": "directional_edge_policy_" + type(exc).__name__,
                        "reason": str(exc)[:180],
                    })
                # Measure the model's chosen side against the opposite outcome
                # on the exact same signal candle. This remains research-only.
                try:
                    with connect() as conn:
                        decision["signal_skill_policy"] = _load_engine_signal_skill(
                            conn, account_id=account_id, symbol=symbol,
                            strategy_version=strategy_version, regime=regime,
                        )
                except Exception as exc:
                    decision["signal_skill_policy"] = {
                        "status": "UNAVAILABLE",
                        "skill_assessment": "UNPROVEN",
                        "execution_enabled": False,
                        "signal_count_impact": 0,
                        "research_only": True,
                    }
                    errors.append({
                        "symbol": symbol,
                        "error": "signal_skill_policy_" + type(exc).__name__,
                        "reason": str(exc)[:180],
                    })
            execution_result = None
            if not decision.get("duplicate"):
                with connect() as conn:
                    saved = _persist_decision(conn, decision)
                inserted += int(saved)
                if not saved:
                    # Preserve the BUY/SELL identity. The persistent order ledger
                    # decides whether this candle's earlier attempt is retryable.
                    decision.update({
                        "duplicate": True,
                        "reason": "Decision already recorded; checking prior execution retry eligibility.",
                    })
                if execute_signal is not None and decision.get("signal") in {"BUY", "SELL"}:
                    # Re-enter the idempotent ledger for duplicates: SENT/UNKNOWN
                    # remain blocked; only proven NOT_SENT aborts can be re-armed.
                    try:
                        execution_result = execute_signal(decision)
                    except Exception as exc:
                        # Candidate construction and the account/contract/quote
                        # checks happen before an order intent is marked SENT.
                        # These typed failures therefore prove no broker order
                        # request was transmitted and must not poison the ledger.
                        from candle_candidate_engine import CandleCandidateError
                        from candle_demo_execution import CandleExecutionPipelineError
                        if isinstance(exc, (CandleCandidateError, CandleExecutionPipelineError)):
                            execution_result = {
                                "status": "NOT_SENT",
                                "error_type": type(exc).__name__,
                                "reason": str(exc)[:240],
                                "orders_submitted": False,
                                "submission_state": "NOT_SENT",
                                "retry_allowed": True,
                            }
                        else:
                            execution_result = {
                                "status": "EXECUTION_ERROR",
                                "error_type": type(exc).__name__,
                                "reason": str(exc)[:240],
                                "orders_submitted": None,
                                "submission_state": "UNKNOWN",
                                "retry_allowed": False,
                            }
            decision.pop("_completed_candle", None)
            decision.pop("_atr", None)
            if execution_result is not None:
                decision["execution"] = execution_result
                # The initial decision is saved before broker work so a crash
                # cannot lose the signal. Persist the broker outcome separately
                # after the callback so every attempted signal is diagnosable.
                with connect() as conn:
                    _persist_execution_result(conn, decision, execution_result)
            decisions.append(decision)

            if candle_period == "M1" and len(candles) >= 40:
                try:
                    hybrid = evaluate_candle_with_structure(
                        candles=candles, bid=q["bid"], ask=q["ask"],
                        bid_timestamp=q["bid_timestamp"], ask_timestamp=q["ask_timestamp"],
                        now_timestamp=evaluation_now, pip_size=PIP_SIZES[symbol],
                        candle_period_seconds=period_seconds,
                        max_candle_age_seconds=period_seconds * 1.5,
                    )
                    hybrid.update({
                        "symbol": symbol, "candle_timestamp": int(candle["timestamp"]),
                        "mode": "DEMO", "account_id": account_id,
                        "broker_bid_timestamp": q["broker_bid_timestamp"],
                        "broker_ask_timestamp": q["broker_ask_timestamp"],
                        "bid_received_at": q["bid_timestamp"], "ask_received_at": q["ask_timestamp"],
                        "duplicate": False, "research_only": True,
                        "execution_enabled": False, "execution_path_armed": False,
                        "orders_submitted": False,
                    })
                    with connect() as conn:
                        hybrid_saved = _persist_decision(conn, hybrid)
                    inserted += int(hybrid_saved)
                    if not hybrid_saved:
                        hybrid.update({
                            "duplicate": True, "signal": "SKIP",
                            "reason": "Hybrid decision already recorded for this candle.",
                        })
                    hybrid_decisions.append(hybrid)
                except (ValueError, TypeError, KeyError) as exc:
                    errors.append({
                        "symbol": symbol,
                        "error": "hybrid_evaluation_" + type(exc).__name__,
                        "reason": str(exc)[:180],
                    })
        except (ValueError, TypeError, KeyError) as exc:
            error_row = {
                "symbol": symbol,
                "error": type(exc).__name__,
                "reason": str(exc)[:180],
                "candle_timestamp": candle_stamp,
                "evaluation_timestamp": round(evaluation_now, 3),
                "candle_period_seconds": period_seconds,
            }
            if candle_stamp is not None:
                error_row["seconds_from_expected_close"] = round(
                    evaluation_now - (candle_stamp + period_seconds), 3
                )
            errors.append(error_row)

    signal_count = sum(1 for d in decisions if not d.get("duplicate") and d.get("signal") in {"BUY", "SELL"})
    with connect() as conn:
        conn.execute("""
            INSERT INTO m1_scan_runs (mode, scanned_symbols, evaluated_symbols, signals, errors)
            VALUES ('DEMO', %s, %s, %s, %s::jsonb)
        """, (len(selected), len(decisions), signal_count, json.dumps(errors)))

    execution_results = [
        d["execution"] for d in decisions if isinstance(d.get("execution"), dict)
    ]
    submitted_states = [r.get("orders_submitted") for r in execution_results]
    orders_submitted = (
        None if any(value is None for value in submitted_states)
        else any(value is True for value in submitted_states)
    )
    return {
        "status": "SCANNED" if decisions else "NO_DATA",
        "mode": "DEMO",
        "timeframe": candle_period,
        "strategy_version": strategy_version,
        "scanned_symbols": len(selected),
        "evaluated_symbols": len(decisions),
        "new_decisions_saved": inserted,
        "signals": sum(1 for d in decisions if not d.get("duplicate") and d.get("signal") in {"BUY", "SELL"}),
        "decisions": decisions,
        "hybrid_decisions": hybrid_decisions,
        "hybrid_signals": sum(1 for d in hybrid_decisions if not d.get("duplicate") and d.get("signal") in {"BUY", "SELL"}),
        "directional_outcomes_recorded": sum(int(d.get("directional_outcomes_recorded", 0)) for d in decisions),
        "errors": errors,
        "research_only": execute_signal is None,
        "execution_enabled": execute_signal is not None,
        "execution_path_armed": execute_signal is not None,
        "decision_generation_research_only": True,
        "execution_attempts": len(execution_results),
        "orders_submitted": orders_submitted,
        "live_trading_enabled": False,
        "scanned_at": datetime.fromtimestamp(now, timezone.utc).isoformat(),
    }
