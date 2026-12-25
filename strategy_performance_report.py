"""Read-only daily strategy execution, realized P&L, and rejection reporting."""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from math import isfinite
from zoneinfo import ZoneInfo

REPORT_TIMEZONE = ZoneInfo("Africa/Nairobi")
EXECUTED_STATES = frozenset({"PROTECTED", "PARTIAL", "CLOSED"})


def _as_datetime(value):
    if isinstance(value, datetime):
        stamp = value
    elif isinstance(value, str) and value.strip():
        raw = value.strip().replace("Z", "+00:00")
        try:
            stamp = datetime.fromisoformat(raw)
        except ValueError:
            return None
    else:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(timezone.utc)


def _day_key(stamp):
    if stamp is None:
        return None
    return stamp.astimezone(REPORT_TIMEZONE).date().isoformat()


def _finite_number(value):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if isfinite(number) else None


def _strategy_key(details):
    assessment = details.get("direction_assessment")
    if not isinstance(assessment, dict):
        assessment = details.get("direction_selection")
    if not isinstance(assessment, dict):
        assessment = {}
    return (
        str(details.get("strategy_version") or details.get("strategy_name") or "UNKNOWN_STRATEGY"),
        str(details.get("symbol") or "UNKNOWN_SYMBOL").upper(),
        str(details.get("side") or details.get("signal") or "UNKNOWN_SIDE").upper(),
        str(assessment.get("market_regime") or details.get("market_regime") or "UNKNOWN_REGIME"),
    )


def _empty_metrics():
    return {
        "executed_trades": 0,
        "partial_fills": 0,
        "closed_trades": 0,
        "closed_unreconciled": 0,
        "wins": 0,
        "losses": 0,
        "breakeven": 0,
        "gross_profit": 0.0,
        "gross_loss": 0.0,
        "commission_total": 0.0,
        "swap_total": 0.0,
        "conversion_fee_total": 0.0,
        "gross_pnl_unavailable": 0,
        "missing_cost_component_values": 0,
        "net_realized_pnl": 0.0,
        "rejected_intents": 0,
        "aborted_intents": 0,
        "preintent_blocked_decisions": 0,
        "rejection_reasons": {},
        "directional_assessment_samples": 0,
        "directional_agreements": 0,
        "directional_disagreements": 0,
        "directional_assessment_unavailable": 0,
    }


def _bucket(days, day, key):
    strategies = days[day]
    if key not in strategies:
        strategies[key] = _empty_metrics()
    return strategies[key]


def _record_directional_comparison(metrics, details, actual_side):
    """Count diagnostic side agreement without treating it as a proven edge."""
    assessment = details.get("direction_assessment")
    if not isinstance(assessment, dict):
        assessment = details.get("directional_intelligence")
    if not isinstance(assessment, dict):
        metrics["directional_assessment_unavailable"] += 1
        return
    preferred = str(
        assessment.get("preferred_side") or assessment.get("preferred_direction") or ""
    ).upper()
    if preferred not in {"BUY", "SELL"} or actual_side not in {"BUY", "SELL"}:
        metrics["directional_assessment_unavailable"] += 1
        return
    metrics["directional_assessment_samples"] += 1
    if preferred == actual_side:
        metrics["directional_agreements"] += 1
    else:
        metrics["directional_disagreements"] += 1


def build_daily_strategy_performance(rows, *, start_date, end_date, decision_events=()):
    """Build Nairobi-day cohorts without confusing signals, orders, fills, or closes.

    Rows are (state, created_at, updated_at, result_json). Only broker-state
    evidence counts as an executed trade; only broker-reconciled CLOSED rows
    with complete realized P&L count as wins/losses.
    """
    if not isinstance(start_date, date) or not isinstance(end_date, date) or start_date > end_date:
        raise ValueError("A valid inclusive date range is required.")

    days = defaultdict(dict)
    totals = _empty_metrics()
    for row in rows:
        if not isinstance(row, (tuple, list)) or len(row) < 4:
            continue
        state, created_value, updated_value, raw_details = row[:4]
        state = str(state or "").upper()
        details = raw_details if isinstance(raw_details, dict) else {}
        key = _strategy_key(details)
        created_at = _as_datetime(created_value)
        updated_at = _as_datetime(updated_value)
        entry_day = _day_key(created_at)
        if entry_day is None:
            continue
        entry_date = date.fromisoformat(entry_day)
        if not start_date <= entry_date <= end_date and state not in {"CLOSED"}:
            continue

        if state in EXECUTED_STATES and start_date <= entry_date <= end_date:
            metrics = _bucket(days, entry_day, key)
            metrics["executed_trades"] += 1
            totals["executed_trades"] += 1
            _record_directional_comparison(metrics, details, key[2])
            _record_directional_comparison(totals, details, key[2])
            if state == "PARTIAL":
                metrics["partial_fills"] += 1
                totals["partial_fills"] += 1

        if state == "CLOSED":
            pnl = _finite_number(details.get("realized_pnl_account_currency"))
            reconciled = (
                details.get("realized_pnl_status") == "COMPLETE"
                and details.get("broker_reconciliation_complete") is True
                and details.get("broker_close_deal_confirmed") is True
                and pnl is not None
            )
            close_stamp = _as_datetime(details.get("realized_pnl_recorded_at")) or updated_at
            close_day = _day_key(close_stamp)
            if close_day is not None:
                close_date = date.fromisoformat(close_day)
                if start_date <= close_date <= end_date:
                    metrics = _bucket(days, close_day, key)
                    if reconciled:
                        metrics["closed_trades"] += 1
                        totals["closed_trades"] += 1
                        if pnl > 0:
                            metrics["wins"] += 1
                            totals["wins"] += 1
                        elif pnl < 0:
                            metrics["losses"] += 1
                            totals["losses"] += 1
                        else:
                            metrics["breakeven"] += 1
                            totals["breakeven"] += 1

                        gross = _finite_number(details.get("realized_gross_profit_account_currency"))
                        if gross is None:
                            metrics["gross_pnl_unavailable"] += 1
                            totals["gross_pnl_unavailable"] += 1
                        elif gross > 0:
                            metrics["gross_profit"] += gross
                            totals["gross_profit"] += gross
                        elif gross < 0:
                            metrics["gross_loss"] += abs(gross)
                            totals["gross_loss"] += abs(gross)

                        cost_values = (
                            ("realized_commission_account_currency", "commission_total"),
                            ("realized_swap_account_currency", "swap_total"),
                            ("realized_pnl_conversion_fee_account_currency", "conversion_fee_total"),
                        )
                        for source_key, target_key in cost_values:
                            cost_value = _finite_number(details.get(source_key))
                            if cost_value is None:
                                metrics["missing_cost_component_values"] += 1
                                totals["missing_cost_component_values"] += 1
                            else:
                                metrics[target_key] += cost_value
                                totals[target_key] += cost_value

                        metrics["net_realized_pnl"] += pnl
                        totals["net_realized_pnl"] += pnl
                    else:
                        metrics["closed_unreconciled"] += 1
                        totals["closed_unreconciled"] += 1

        if state in {"REJECTED", "ABORTED"}:
            if not start_date <= entry_date <= end_date:
                continue
            metrics = _bucket(days, entry_day, key)
            field = "rejected_intents" if state == "REJECTED" else "aborted_intents"
            metrics[field] += 1
            totals[field] += 1
            reason = (
                details.get("reason")
                or details.get("preflight_rejected")
                or details.get("protection_failure_reason")
                or details.get("error")
            )
            reason = str(reason).strip()[:240] if reason else "Reason missing from legacy intent"
            reason_code = str(details.get("reason_code") or "LEGACY_REASON_UNCLASSIFIED")
            stage = str(
                details.get("rejection_stage")
                or details.get("pipeline_stage")
                or ("broker_rejection" if state == "REJECTED" else "pre_submission_or_execution_abort")
            )
            reason_key = (reason_code, stage, reason)
            reason_counts = metrics["rejection_reasons"]
            reason_counts[reason_key] = reason_counts.get(reason_key, 0) + 1
            total_reasons = totals["rejection_reasons"]
            total_reasons[reason_key] = total_reasons.get(reason_key, 0) + 1

    # Pre-intent blocks are separate from rejected/aborted order intents.
    for event in decision_events:
        if not isinstance(event, (tuple, list)) or len(event) < 4:
            continue
        event_at, reason_code, stage, raw_details = event[:4]
        details = raw_details if isinstance(raw_details, dict) else {}
        event_day = _day_key(_as_datetime(event_at))
        if event_day is None or not start_date <= date.fromisoformat(event_day) <= end_date:
            continue
        key = _strategy_key(details)
        metrics = _bucket(days, event_day, key)
        metrics["preintent_blocked_decisions"] += 1
        totals["preintent_blocked_decisions"] += 1
        reason = str(details.get("reason") or details.get("status") or "Reason missing")[:240]
        reason_key = (str(reason_code or "PREINTENT_REASON_UNCLASSIFIED"),
                      str(stage or "pre_intent"), reason)
        metrics["rejection_reasons"][reason_key] = metrics["rejection_reasons"].get(reason_key, 0) + 1
        totals["rejection_reasons"][reason_key] = totals["rejection_reasons"].get(reason_key, 0) + 1

    output_days = []
    for day in sorted(days):
        strategy_rows = []
        for key, metrics in sorted(days[day].items()):
            strategy, symbol, side, regime = key
            row = {
                "strategy_version": strategy,
                "symbol": symbol,
                "side": side,
                "market_regime": regime,
                **metrics,
                "rejection_reasons": [
                    {"reason_code": r[0], "stage": r[1], "reason": r[2], "count": count}
                    for r, count in sorted(metrics["rejection_reasons"].items())
                ],
            }
            row["win_rate"] = (
                round(metrics["wins"] / metrics["closed_trades"], 4)
                if metrics["closed_trades"] else None
            )
            row["directional_agreement_rate"] = (
                round(metrics["directional_agreements"] / metrics["directional_assessment_samples"], 4)
                if metrics["directional_assessment_samples"] else None
            )
            strategy_rows.append(row)
        output_days.append({"date": day, "strategies": strategy_rows})

    def clean_metrics(metrics):
        cleaned = {
            key: (round(value, 2) if isinstance(value, float) else value)
            for key, value in metrics.items() if key != "rejection_reasons"
        }
        cleaned["rejection_reasons"] = [
            {"reason_code": r[0], "stage": r[1], "reason": r[2], "count": count}
            for r, count in sorted(metrics["rejection_reasons"].items())
        ]
        cleaned["win_rate"] = (
            round(metrics["wins"] / metrics["closed_trades"], 4)
            if metrics["closed_trades"] else None
        )
        cleaned["directional_agreement_rate"] = (
            round(metrics["directional_agreements"] / metrics["directional_assessment_samples"], 4)
            if metrics["directional_assessment_samples"] else None
        )
        return cleaned

    return {
        "timezone": "Africa/Nairobi",
        "start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
        "days": output_days,
        "totals": clean_metrics(totals),
        "definitions": {
            "executed_trades": "Broker-state-confirmed PROTECTED, PARTIAL, or CLOSED intents; research signals are excluded.",
            "realized_results": "Only CLOSED intents with complete broker reconciliation, confirmed close-deal volume, and realized P&L are counted. Wins/losses use broker net P&L; gross trading profit/loss and commission/swap/conversion-fee components are reported separately.",
            "daily_trade_count_date": "Nairobi-local intent creation date.",
            "daily_realized_pnl_date": "Nairobi-local broker P&L recorded date, falling back to intent update time.",
            "rejections": "REJECTED and ABORTED intents are separate from append-only preintent_blocked_decisions; these are blocked decisions before an order intent and never count as executions.",
            "directional_comparison": "Counts agreement/disagreement between the executed BUY/SELL side and the recorded independent directional preference, grouped by intent-creation day; directional_agreement_rate is the share of assessable intents that agree. This is diagnostic only, not proven directional accuracy: disagreement does not prove the alternate side would have won and never reverses or filters execution.",
        },
        "research_only": True,
        "orders_submitted": False,
        "live_trading_enabled": False,
    }


def get_daily_strategy_performance(conn, *, account_id, start_date, end_date):
    """Read the persisted DEMO order ledger and build a daily report."""
    if isinstance(account_id, bool) or not isinstance(account_id, int) or account_id <= 0:
        raise ValueError("A verified positive DEMO account id is required.")
    start = datetime.combine(start_date, time.min, tzinfo=REPORT_TIMEZONE).astimezone(timezone.utc)
    end_exclusive = datetime.combine(end_date + timedelta(days=1), time.min, tzinfo=REPORT_TIMEZONE).astimezone(timezone.utc)
    rows = conn.execute(
        """
        SELECT state, created_at, updated_at, result_json
        FROM demo_order_intents
        WHERE account_id=%s
          AND (
            (created_at >= %s AND created_at < %s)
            OR (
              state='CLOSED'
              AND COALESCE(
                NULLIF(result_json->>'realized_pnl_recorded_at','')::timestamptz,
                updated_at
              ) >= %s
              AND COALESCE(
                NULLIF(result_json->>'realized_pnl_recorded_at','')::timestamptz,
                updated_at
              ) < %s
            )
          )
        ORDER BY created_at, id
        """,
        (account_id, start, end_exclusive, start, end_exclusive),
    ).fetchall()
    event_rows = conn.execute(
        """
        SELECT event_at, reason_code, rejection_stage, event_json
        FROM demo_order_decision_events
        WHERE account_id=%s AND event_type='PRE_INTENT_REJECTION'
          AND event_at >= %s AND event_at < %s
        ORDER BY event_at, event_id
        """,
        (account_id, start, end_exclusive),
    ).fetchall()
    return build_daily_strategy_performance(
        rows, start_date=start_date, end_date=end_date,
        decision_events=event_rows,
    )
