"""All-in execution-cost accounting and pair/side/exit-profile research summaries."""
from __future__ import annotations
from math import isfinite

COST_FIELDS=("spread_cost_pips","commission_cost_pips","slippage_cost_pips","financing_cost_pips")

def net_trade_pips(*, gross_pips, spread_cost_pips, commission_cost_pips,
                   slippage_cost_pips, financing_cost_pips=None):
    values=[gross_pips,spread_cost_pips,commission_cost_pips,slippage_cost_pips,financing_cost_pips]
    if any(isinstance(v,bool) or not isinstance(v,(int,float)) or not isfinite(float(v)) for v in values):
        raise ValueError("gross and cost values must be finite numbers")
    if any(float(v)<0 for v in values[1:]):
        raise ValueError("execution costs cannot be negative")
    return float(gross_pips)-sum(float(v) for v in values[1:])

def validate_cost_complete_trades(trades):
    """Return grouped results; incomplete cost rows are excluded, never zero-filled."""
    if not isinstance(trades,(list,tuple)):
        raise ValueError("trades must be a list or tuple")
    groups={}
    rejected=[]
    for index,t in enumerate(trades):
        if not isinstance(t,dict):
            rejected.append({"index":index,"reason":"invalid_trade"})
            continue
        key=(str(t.get("strategy","")),str(t.get("symbol","")).upper(),
             str(t.get("direction","")),str(t.get("regime","")),str(t.get("exit_profile","")))
        if t.get("direction") not in {"BUY","SELL"} or not all(key):
            rejected.append({"index":index,"reason":"missing_cell_identity"}); continue
        missing=[field for field in COST_FIELDS if field not in t or t[field] is None]
        if missing or t.get("gross_pips") is None:
            rejected.append({"index":index,"reason":"incomplete_cost_evidence","missing":missing}); continue
        try:
            net=net_trade_pips(gross_pips=t["gross_pips"],**{f:t[f] for f in COST_FIELDS})
        except (TypeError,ValueError):
            rejected.append({"index":index,"reason":"invalid_cost_evidence"});continue
        row=groups.setdefault(key,{"trades":0,"wins":0,"losses":0,"gross_total_pips":0.0,
          "net_total_pips":0.0,"cost_total_pips":0.0,"net_values":[]})
        row["trades"]+=1; row["wins"]+=net>0; row["losses"]+=net<0
        row["gross_total_pips"]+=float(t["gross_pips"]); row["net_total_pips"]+=net
        row["cost_total_pips"]+=sum(float(t[f]) for f in COST_FIELDS); row["net_values"].append(net)
    results=[]
    for k,v in sorted(groups.items()):
        vals=v.pop("net_values")
        results.append({"strategy":k[0],"symbol":k[1],"direction":k[2],"regime":k[3],
          "exit_profile":k[4],**v,"win_rate":v["wins"]/v["trades"],
          "average_net_pips":sum(vals)/len(vals),"sample_stddev_net_pips":
          (sum((x-sum(vals)/len(vals))**2 for x in vals)/(len(vals)-1))**0.5 if len(vals)>1 else None})
    return {"cells":results,"excluded":rejected,"cost_model":"spread+commission+slippage+financing"}

def m15_data_freshness(candles, *, now_timestamp, timeframe_seconds=900,
                       max_age_bars=2, allow_clock_skew_seconds=30):
    """Fail closed unless the latest completed M15 candle is fresh and contiguous."""
    if not candles or not isinstance(candles,(list,tuple)):
        return {"fresh":False,"reason":"NO_CANDLES"}
    if any(not isinstance(c,dict) or c.get("complete") is not True for c in candles):
        return {"fresh":False,"reason":"INCOMPLETE_CANDLE"}
    stamps=[c.get("timestamp") for c in candles]
    if any(isinstance(x,bool) or not isinstance(x,int) or x<=0 for x in stamps):
        return {"fresh":False,"reason":"INVALID_TIMESTAMP"}
    if stamps!=sorted(set(stamps)):
        return {"fresh":False,"reason":"NON_MONOTONIC_TIMESTAMPS"}
    if any(b-a!=timeframe_seconds for a,b in zip(stamps,stamps[1:])):
        return {"fresh":False,"reason":"MARKET_DATA_GAP"}
    age=int(now_timestamp)-stamps[-1]-timeframe_seconds
    if age < -allow_clock_skew_seconds:
        return {"fresh":False,"reason":"FUTURE_CANDLE"}
    if age > max_age_bars*timeframe_seconds:
        return {"fresh":False,"reason":"STALE_CANDLES","age_seconds":age}
    return {"fresh":True,"reason":"FRESH_CONTIGUOUS_M15","age_seconds":max(0,age),
            "resume_allowed":True,"research_only":True,"orders_submitted":False}
