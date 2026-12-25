from datetime import date, datetime, timezone

from strategy_performance_report import build_daily_strategy_performance


def utc(hour, day=24):
    return datetime(2026, 12, day, hour, 0, tzinfo=timezone.utc)


def test_daily_report_separates_executions_from_reconciled_realized_results():
    rows = [
        (
            "PROTECTED", utc(2), utc(2),
            {
                "strategy_version": "alpha-v2",
                "symbol": "EURUSD",
                "side": "BUY",
                "direction_assessment": {"market_regime": "TRENDING_UP"},
                "orders_submitted": True,
            },
        ),
        (
            "CLOSED", utc(3), utc(5),
            {
                "strategy_version": "alpha-v2",
                "symbol": "EURUSD",
                "side": "BUY",
                "direction_assessment": {"market_regime": "TRENDING_UP"},
                "realized_pnl_status": "COMPLETE",
                "broker_reconciliation_complete": True,
                "broker_close_deal_confirmed": True,
                "realized_pnl_account_currency": 4.25,
                "realized_gross_profit_account_currency": 4.5,
                "realized_commission_account_currency": -0.25,
                "realized_swap_account_currency": 0.0,
                "realized_pnl_conversion_fee_account_currency": 0.0,
                "realized_pnl_recorded_at": "2026-12-24T05:00:00+00:00",
            },
        ),
        (
            "CLOSED", utc(3), utc(6),
            {
                "strategy_version": "alpha-v2",
                "symbol": "EURUSD",
                "side": "BUY",
                "direction_assessment": {"market_regime": "TRENDING_UP"},
                "realized_pnl_status": "COMPLETE",
                "broker_reconciliation_complete": True,
                "broker_close_deal_confirmed": True,
                "realized_pnl_account_currency": -1.75,
                "realized_gross_profit_account_currency": -1.5,
                "realized_commission_account_currency": -0.25,
                "realized_swap_account_currency": 0.0,
                "realized_pnl_conversion_fee_account_currency": 0.0,
                "realized_pnl_recorded_at": "2026-12-24T06:00:00+00:00",
            },
        ),
    ]
    report = build_daily_strategy_performance(
        rows, start_date=date(2026, 12, 24), end_date=date(2026, 12, 24),
    )
    day = report["days"][0]
    alpha = next(item for item in day["strategies"] if item["strategy_version"] == "alpha-v2")
    assert alpha["executed_trades"] == 3
    assert alpha["closed_trades"] == 2
    assert alpha["wins"] == 1
    assert alpha["losses"] == 1
    assert alpha["gross_profit"] == 4.5
    assert alpha["gross_loss"] == 1.5
    assert alpha["commission_total"] == -0.5
    assert alpha["swap_total"] == 0.0
    assert alpha["conversion_fee_total"] == 0.0
    assert alpha["gross_pnl_unavailable"] == 0
    assert alpha["missing_cost_component_values"] == 0
    assert alpha["net_realized_pnl"] == 2.5
    assert alpha["win_rate"] == 0.5


def test_rejections_and_aborts_are_separate_and_keep_exact_reasons():
    rows = [
        (
            "ABORTED", utc(4), utc(4),
            {
                "strategy_version": "beta-v1",
                "symbol": "GBPUSD",
                "side": "SELL",
                "reason_code": "STALE_QUOTE",
                "rejection_stage": "quote_validation",
                "reason": "Fresh executable bid or ask is stale.",
            },
        ),
        (
            "REJECTED", utc(4), utc(4),
            {
                "strategy_version": "beta-v1",
                "symbol": "GBPUSD",
                "side": "SELL",
            },
        ),
    ]
    report = build_daily_strategy_performance(
        rows, start_date=date(2026, 12, 24), end_date=date(2026, 12, 24),
    )
    beta = report["days"][0]["strategies"][0]
    assert beta["aborted_intents"] == 1
    assert beta["rejected_intents"] == 1
    reasons = {item["reason_code"]: item for item in beta["rejection_reasons"]}
    assert reasons["STALE_QUOTE"]["stage"] == "quote_validation"
    assert reasons["STALE_QUOTE"]["count"] == 1
    assert reasons["LEGACY_REASON_UNCLASSIFIED"]["reason"] == "Reason missing from legacy intent"


def test_unreconciled_closed_order_is_not_counted_as_win_or_loss():
    rows = [
        (
            "CLOSED", utc(3), utc(5),
            {
                "strategy_version": "gamma-v1",
                "symbol": "USDJPY",
                "side": "SELL",
                "realized_pnl_account_currency": 9.0,
                "realized_pnl_status": "INCOMPLETE",
                "broker_reconciliation_complete": False,
                "broker_close_deal_confirmed": False,
            },
        ),
    ]
    report = build_daily_strategy_performance(
        rows, start_date=date(2026, 12, 24), end_date=date(2026, 12, 24),
    )
    gamma = report["days"][0]["strategies"][0]
    assert gamma["closed_trades"] == 0
    assert gamma["closed_unreconciled"] == 1
    assert gamma["wins"] == 0
    assert gamma["net_realized_pnl"] == 0.0


def test_nairobi_day_boundary_is_used_for_trade_counts():
    rows = [
        (
            "PROTECTED", datetime(2026, 12, 23, 21, 30, tzinfo=timezone.utc),
            datetime(2026, 12, 23, 21, 31, tzinfo=timezone.utc),
            {"strategy_version": "delta-v1", "symbol": "AUDUSD", "side": "BUY"},
        ),
    ]
    report = build_daily_strategy_performance(
        rows, start_date=date(2026, 12, 24), end_date=date(2026, 12, 24),
    )
    assert report["days"][0]["date"] == "2026-12-24"
    assert report["days"][0]["strategies"][0]["executed_trades"] == 1


def test_closed_trade_pnl_is_reported_on_realization_day_even_if_entry_was_earlier():
    rows = [
        (
            "CLOSED", datetime(2026, 12, 23, 20, 0, tzinfo=timezone.utc),
            utc(5),
            {
                "strategy_version": "epsilon-v1",
                "symbol": "NZDUSD",
                "side": "BUY",
                "realized_pnl_status": "COMPLETE",
                "broker_reconciliation_complete": True,
                "broker_close_deal_confirmed": True,
                "realized_pnl_account_currency": -2.0,
                "realized_gross_profit_account_currency": -1.8,
                "realized_commission_account_currency": -0.2,
                "realized_swap_account_currency": 0.0,
                "realized_pnl_conversion_fee_account_currency": 0.0,
                "realized_pnl_recorded_at": "2026-12-24T05:00:00+00:00",
            },
        ),
    ]
    report = build_daily_strategy_performance(
        rows, start_date=date(2026, 12, 24), end_date=date(2026, 12, 24),
    )
    epsilon = report["days"][0]["strategies"][0]
    assert epsilon["executed_trades"] == 0
    assert epsilon["closed_trades"] == 1
    assert epsilon["losses"] == 1
    assert epsilon["net_realized_pnl"] == -2.0


class ReportConnection:
    def __init__(self, rows):
        self.rows = rows
        self.calls = []

    def execute(self, sql, params):
        self.calls.append((sql, params))
        return self

    def fetchall(self):
        return self.rows


def test_database_reader_scopes_to_verified_account_and_nairobi_range():
    from strategy_performance_report import get_daily_strategy_performance

    conn = ReportConnection([])
    report = get_daily_strategy_performance(
        conn, account_id=123,
        start_date=date(2026, 12, 24), end_date=date(2026, 12, 24),
    )
    assert report["days"] == []
    sql, params = conn.calls[0]
    assert "WHERE account_id=%s" in sql
    assert params[0] == 123
    assert params[1].hour == 21
    assert params[2].hour == 21


def test_daily_report_measures_directional_agreement_without_changing_trade_counts():
    rows = [
        (
            "CLOSED", utc(3), utc(5),
            {
                "strategy_version": "impulse-v1", "symbol": "GBPUSD", "side": "SELL",
                "direction_assessment": {
                    "preferred_side": "BUY", "score": 73.96,
                    "market_regime": "RANGE", "research_only": True,
                },
                "realized_pnl_status": "COMPLETE",
                "broker_reconciliation_complete": True,
                "broker_close_deal_confirmed": True,
                "realized_pnl_account_currency": -2.17,
                "realized_gross_profit_account_currency": -2.17,
                "realized_commission_account_currency": 0.0,
                "realized_swap_account_currency": 0.0,
                "realized_pnl_conversion_fee_account_currency": 0.0,
                "realized_pnl_recorded_at": "2026-12-24T05:00:00+00:00",
            },
        ),
        (
            "CLOSED", utc(3), utc(6),
            {
                "strategy_version": "impulse-v1", "symbol": "GBPUSD", "side": "SELL",
                "direction_assessment": {
                    "preferred_side": "SELL", "score": -90.0,
                    "market_regime": "RANGE", "research_only": True,
                },
                "realized_pnl_status": "COMPLETE",
                "broker_reconciliation_complete": True,
                "broker_close_deal_confirmed": True,
                "realized_pnl_account_currency": 1.0,
                "realized_gross_profit_account_currency": 1.0,
                "realized_commission_account_currency": 0.0,
                "realized_swap_account_currency": 0.0,
                "realized_pnl_conversion_fee_account_currency": 0.0,
                "realized_pnl_recorded_at": "2026-12-24T06:00:00+00:00",
            },
        ),
    ]
    report = build_daily_strategy_performance(
        rows, start_date=date(2026, 12, 24), end_date=date(2026, 12, 24),
    )
    item = report["days"][0]["strategies"][0]
    assert item["executed_trades"] == 2
    assert item["closed_trades"] == 2
    assert item["wins"] == 1
    assert item["losses"] == 1
    assert item["directional_assessment_samples"] == 2
    assert item["directional_agreements"] == 1
    assert item["directional_disagreements"] == 1
    assert item["directional_assessment_unavailable"] == 0
    assert item["directional_agreement_rate"] == 0.5
    assert report["totals"]["directional_disagreements"] == 1
    assert report["totals"]["directional_agreement_rate"] == 0.5
    assert "does not prove" in report["definitions"]["directional_comparison"]

def test_preintent_blocks_are_reported_separately_from_order_intents():
    events = [
        (
            utc(4), "CANDIDATE_NOT_ELIGIBLE", "candidate_evaluation",
            {
                "strategy_version": "alpha-v2",
                "symbol": "EURUSD",
                "side": "WAIT",
                "market_regime": "RANGE",
                "status": "NO_TRADE",
                "reason": "No eligible setup.",
                "orders_submitted": False,
            },
        ),
        (
            utc(4), "INSUFFICIENT_FREE_MARGIN", "broker_margin_preflight",
            {
                "strategy_version": "beta-v1",
                "symbol": "GBPUSD",
                "side": "SELL",
                "status": "BLOCKED_INSUFFICIENT_MARGIN",
                "reason": "Insufficient free margin.",
                "orders_submitted": False,
            },
        ),
    ]
    report = build_daily_strategy_performance(
        [], start_date=date(2026, 12, 24), end_date=date(2026, 12, 24),
        decision_events=events,
    )
    assert report["totals"]["preintent_blocked_decisions"] == 2
    assert report["totals"]["executed_trades"] == 0
    rows = report["days"][0]["strategies"]
    alpha = next(row for row in rows if row["strategy_version"] == "alpha-v2")
    beta = next(row for row in rows if row["strategy_version"] == "beta-v1")
    assert alpha["preintent_blocked_decisions"] == 1
    assert beta["preintent_blocked_decisions"] == 1
    assert beta["rejection_reasons"][0]["reason_code"] == "INSUFFICIENT_FREE_MARGIN"


def test_database_reader_queries_preintent_events_separately():
    from strategy_performance_report import get_daily_strategy_performance

    class TwoQueryConnection:
        def __init__(self):
            self.calls = []
        def execute(self, sql, params):
            self.calls.append((sql, params))
            return self
        def fetchall(self):
            return []

    conn = TwoQueryConnection()
    report = get_daily_strategy_performance(
        conn, account_id=123,
        start_date=date(2026, 12, 24), end_date=date(2026, 12, 24),
    )
    assert len(conn.calls) == 2
    assert "FROM demo_order_intents" in conn.calls[0][0]
    assert "FROM demo_order_decision_events" in conn.calls[1][0]
    assert "PRE_INTENT_REJECTION" in conn.calls[1][0]
    assert report["totals"]["preintent_blocked_decisions"] == 0
