import pytest

from shadow_strategy_switching import propose_shadow_switch
from satan_outcome_store import SATAN_STRATEGIES, record_satan_outcome
from rejection_events import (REJECTION_STAGES, record_rejection_event,
                              rejection_event_summary, daily_rejection_event_summary)
from cost_complete_validation import net_trade_pips, validate_cost_complete_trades, m15_data_freshness


def test_daily_strategy_outcomes_report_wins_losses_and_loss_amount_by_pair_day():
    from research_pipeline import _daily_strategy_outcome_metrics
    trades=[
      {"entry_timestamp":1766620800,"strategy":"satan_displacement_retest",
       "symbol":"EURUSD","timeframe":"M15","direction":"BUY","regime":"TREND",
       "exit_profile":"fixed_1r","net_pips":4.0,"gross_pips":5.0},
      {"entry_timestamp":1766620801,"strategy":"satan_displacement_retest",
       "symbol":"EURUSD","timeframe":"M15","direction":"BUY","regime":"TREND",
       "exit_profile":"fixed_1r","net_pips":-2.0,"gross_pips":-1.0},
    ]
    rows=_daily_strategy_outcome_metrics(trades)
    assert len(rows)==1
    assert rows[0]["trades"]==2
    assert rows[0]["wins"]==1 and rows[0]["losses"]==1
    assert rows[0]["win_profit_pips"]==4.0
    assert rows[0]["loss_amount_pips"]==2.0
    assert rows[0]["spread_proxy_net_pips"]==2.0
    assert rows[0]["result_basis"]=="simulated_spread_proxy_not_live_pnl"


def test_shadow_switch_proposal_is_observation_only_and_does_not_switch_execution():
    events=[]
    result=propose_shadow_switch(active_strategy="base",symbol="EURUSD",regime="TREND",
      candidates=[{"strategy":"base","side":"BUY","score":0.5,"eligible":True},
                  {"strategy":"challenger","side":"SELL","score":0.8,"eligible":True}],
      event_sink=events.append)
    assert result["proposed_strategy"]=="challenger"
    assert result["proposed_side"]=="SELL"
    assert result["shadow_only"] is True
    assert result["execution_enabled"] is False
    assert result["orders_submitted"] is False
    assert events==[result]


def test_shadow_switch_keeps_active_strategy_on_tie():
    result=propose_shadow_switch(active_strategy="base",symbol="GBPUSD",regime="RANGE",
      candidates=[{"strategy":"base","side":"BUY","score":0.7,"eligible":True},
                  {"strategy":"other","side":"SELL","score":0.7,"eligible":True}])
    assert result["proposed_strategy"]=="base"


def test_satan_identity_is_exactly_the_three_existing_strategies():
    assert SATAN_STRATEGIES=={"satan_displacement_retest","satan_failed_break_reclaim","satan_trend_acceleration"}


def test_satan_outcome_persistence_keeps_identity_context_and_all_costs():
    class Cursor:
        def fetchone(self): return (17,)
    class Conn:
        def execute(self,sql,args):
            self.sql,self.args=sql,args
            return Cursor()
    conn=Conn()
    row_id=record_satan_outcome(conn,account_id=49889986,
      strategy_name="satan_displacement_retest",strategy_version="v1",
      symbol="eurusd",timeframe="M15",side="BUY",regime="TREND",
      entry_timestamp=1000,entry_price=1.1,exit_profile="fixed_1_5r",
      entry_context={"atr":0.001,"session":"LONDON"},
      spread_cost_pips=0.8,commission_cost_pips=0.2,slippage_cost_pips=0.1,
      financing_cost_pips=0.0,exit_timestamp=1900,exit_price=1.102,gross_pips=20.0)
    assert row_id==17
    assert conn.args[1]=="satan_displacement_retest"
    assert conn.args[3]=="EURUSD"
    assert conn.args[5]=="BUY"
    assert conn.args[6]=="TREND"
    assert conn.args[17]==18.9
    assert '"atr": 0.001' in conn.args[18]


def test_satan_outcome_persists_gross_result_without_fabricating_unknown_costs():
    class Cursor:
        def fetchone(self): return (18,)
    class Conn:
        def execute(self,sql,args):
            self.args=args
            return Cursor()
    conn=Conn()
    record_satan_outcome(conn,account_id=1,strategy_name="satan_trend_acceleration",
      strategy_version="v1",symbol="GBPUSD",timeframe="M15",side="SELL",
      regime="TREND",entry_timestamp=100,entry_price=1.25,exit_profile="fixed_1r",
      entry_context={"slope":-0.3},spread_cost_pips=0.7,
      exit_timestamp=1000,exit_price=1.248,gross_pips=20)
    assert conn.args[17] is None
    assert conn.args[13] == 0.7
    assert conn.args[14:17] == (None,None,None)


def test_satan_store_rejects_unknown_strategy_identity():
    class Conn:
        def execute(self,*args): raise AssertionError("must validate before SQL")
    with pytest.raises(ValueError,match="unknown SATAN"):
        record_satan_outcome(Conn(),account_id=1,strategy_name="invented",
          strategy_version="v",symbol="EURUSD",timeframe="M15",side="BUY",
          regime="TREND",entry_timestamp=1,entry_price=1,exit_profile="x",
          entry_context={},spread_cost_pips=0)


def test_rejection_event_accepts_each_operational_stage_and_is_idempotent():
    class Cursor:
        def fetchone(self): return (9,)
    class Conn:
        def execute(self,sql,args): self.sql,self.args=sql,args; return Cursor()
    for stage in REJECTION_STAGES:
        conn=Conn()
        result=record_rejection_event(conn,event_key="key-"+stage,stage=stage,
          reason_code="TEST_REASON",source_component="unit-test",
          event_status="BLOCKED",symbol="eurusd",side="SELL",
          context={"detail":"captured"})
        assert result==9
        assert conn.args[7]=="SELL"
        assert conn.args[8]==stage
        assert conn.args[-2]=='{"detail": "captured"}'
        assert conn.args[-1] is False


def test_rejection_event_preserves_true_and_unknown_submission_states():
    class Cursor:
        def fetchone(self): return (10,)
    class Conn:
        def execute(self,sql,args): self.args=args; return Cursor()
    for context, expected in (({"orders_submitted": True}, True),
                              ({"orders_submitted": None}, None)):
        conn=Conn()
        record_rejection_event(conn,event_key="submission-"+str(expected),
          stage="BROKER",reason_code="TEST",source_component="unit-test",
          event_status="FAILED",context=context)
        assert conn.args[-1] is expected


def test_rejection_event_rejects_invalid_submission_state():
    with pytest.raises(ValueError,match="orders_submitted"):
        record_rejection_event(object(),event_key="invalid-submission",
          stage="BROKER",reason_code="TEST",source_component="unit-test",
          context={"orders_submitted":"maybe"})


def test_rejection_summary_separates_submitted_and_not_submitted_events():
    class Conn:
        def execute(self,sql,args):
            assert "orders_submitted" in sql
            return self
        def fetchall(self):
            return [("BROKER","ORDER_NOT_SENT","FAILED","demo",False,3),
                    ("BROKER","CLOSE_UNKNOWN","FAILED","demo",None,1),
                    ("BROKER","CLOSE_FAILED","FAILED","demo",True,2)]
    rows=rejection_event_summary(Conn())
    assert {row["orders_submitted"]:row["count"] for row in rows}=={False:3,None:1,True:2}


def test_daily_rejection_summary_preserves_exact_reason_and_submission_state():
    class Conn:
        def execute(self,sql,args):
            assert "AT TIME ZONE 'UTC'" in sql
            assert args==(49889986,49889986,None,None)
            return self
        def fetchall(self):
            from datetime import date
            return [(date(2026,12,25),"satan_displacement_retest","EURUSD","BUY",
                     "BROKER","ORDER_SUBMISSION_OUTCOME_UNKNOWN","FAILED",None,2)]
    rows=daily_rejection_event_summary(Conn(),account_id=49889986)
    assert rows[0]["utc_day"]=="2026-12-25"
    assert rows[0]["reason_code"]=="ORDER_SUBMISSION_OUTCOME_UNKNOWN"
    assert rows[0]["orders_submitted"] is None
    assert rows[0]["count"]==2


def test_rejection_event_rejects_unknown_stage():
    with pytest.raises(ValueError):
        record_rejection_event(object(),event_key="x",stage="MYSTERY",
          reason_code="x",source_component="test")


def test_all_in_cost_math_includes_spread_commission_slippage_and_financing():
    assert net_trade_pips(gross_pips=10,spread_cost_pips=1,
      commission_cost_pips=0.5,slippage_cost_pips=0.25,financing_cost_pips=0.25)==8


def test_cost_validation_excludes_incomplete_rows_instead_of_zero_filling():
    rows=[{"strategy":"s","symbol":"EURUSD","direction":"BUY","regime":"TREND",
      "exit_profile":"1R","gross_pips":10,"spread_cost_pips":1,
      "commission_cost_pips":1,"slippage_cost_pips":1,"financing_cost_pips":1},
      {"strategy":"s","symbol":"EURUSD","direction":"SELL","regime":"TREND",
      "exit_profile":"1R","gross_pips":10,"spread_cost_pips":1}]
    result=validate_cost_complete_trades(rows)
    assert result["cells"][0]["net_total_pips"]==6
    assert result["excluded"]==[{"index":1,"reason":"incomplete_cost_evidence",
      "missing":["commission_cost_pips","slippage_cost_pips","financing_cost_pips"]}]


def test_m15_freshness_requires_complete_contiguous_recent_bars():
    candles=[{"timestamp":1000+i*900,"complete":True} for i in range(4)]
    assert m15_data_freshness(candles,now_timestamp=4600)["fresh"] is True
    stale=m15_data_freshness(candles,now_timestamp=10000)
    assert stale["reason"]=="STALE_CANDLES"
    gap=[candles[0],candles[2]]
    assert m15_data_freshness(gap,now_timestamp=4600)["reason"]=="MARKET_DATA_GAP"



def test_all_in_net_calculation_does_not_assume_zero_financing():
    with pytest.raises(ValueError, match="finite numbers"):
        net_trade_pips(gross_pips=10, spread_cost_pips=1,
          commission_cost_pips=1, slippage_cost_pips=1)
