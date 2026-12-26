#!/usr/bin/env python3
"""Read-only recovery planning for missing BID/ASK M1 source observations."""
from __future__ import annotations
import csv, sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from research_market_calendar import fx_market_open

ROOT=Path(sys.argv[1]).expanduser()
PAIRS=["EURUSD","GBPUSD","USDJPY","USDCHF","AUDUSD","USDCAD","NZDUSD","EURJPY","GBPJPY","EURGBP","AUDJPY"]
MONTHS=[f"2026-{m:02d}" for m in range(3,13)]
M1=60_000; M15=900_000

def stamps(path):
    out=set()
    with path.open(newline="",encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            try: out.add(int(row["timestamp"]))
            except (KeyError,TypeError,ValueError): pass
    return out

grand=Counter(); monthly=defaultdict(Counter); pairtot=defaultdict(Counter)
missing_runs=Counter(); examples=defaultdict(list); position_hist=Counter()
for pair in PAIRS:
  for month in MONTHS:
    d=ROOT/pair/month
    bf=sorted((d/"bid").glob("*.csv")); af=sorted((d/"ask").glob("*.csv"))
    if len(bf)!=1 or len(af)!=1:
      print(f"ERROR {pair} {month} bid_files={len(bf)} ask_files={len(af)}")
      continue
    bid,ask=stamps(bf[0]),stamps(af[0])
    lo=min(bid|ask) if bid or ask else 0; hi=max(bid|ask) if bid or ask else 0
    missing=[]
    for start in range((lo//M15)*M15,(hi//M15)*M15+1,M15):
      if not fx_market_open(start//1000): continue
      expected=range(start,start+M15,M1)
      absent=[i for i,t in enumerate(expected) if t not in bid or t not in ask]
      if absent:
        paired_missing=sum(1 for t in expected if t not in bid and t not in ask)
        one_side=sum(1 for t in expected if (t in bid) != (t in ask))
        key=f"missing_minutes_{len(absent)}"
        c=Counter({"buckets":1,"missing_pair_minutes":paired_missing,"one_side_minutes":one_side})
        c.update({f"minute_index_{i}":1 for i in absent})
        monthly[(pair,month)].update(c); pairtot[pair].update(c); grand.update(c)
        for i in absent: position_hist[i]+=1
        missing.append((start,len(absent),paired_missing,one_side,absent))
    # contiguous groups of missing M1 timestamps across raw coverage
    absent_stamps=sorted(t for t in set(range((lo//M1)*M1,((hi//M1)*M1)+1,M1)) if fx_market_open(t//1000) and (t not in bid or t not in ask))
    if absent_stamps:
      run=[absent_stamps[0]]
      for t in absent_stamps[1:]:
        if t==run[-1]+M1: run.append(t)
        else:
          missing_runs[len(run)]+=1
          if len(examples[len(run)])<5: examples[len(run)].append(f"{pair} {datetime.fromtimestamp(run[0]/1000,tz=timezone.utc).isoformat()}..{datetime.fromtimestamp(run[-1]/1000,tz=timezone.utc).isoformat()}")
          run=[t]
      missing_runs[len(run)]+=1
      if len(examples[len(run)])<5: examples[len(run)].append(f"{pair} {datetime.fromtimestamp(run[0]/1000,tz=timezone.utc).isoformat()}..{datetime.fromtimestamp(run[-1]/1000,tz=timezone.utc).isoformat()}")
    print(f"CHUNK {pair} {month} missing_buckets={len(missing)} paired_missing_m1={monthly[(pair,month)]['missing_pair_minutes']} one_side_m1={monthly[(pair,month)]['one_side_minutes']}")
print("PAIR TOTALS")
for p in PAIRS:
 c=pairtot[p]; print(f"{p} buckets={c['buckets']} paired_missing_m1={c['missing_pair_minutes']} one_side_m1={c['one_side_minutes']}")
print("MISSING MINUTE POSITION HISTOGRAM (0=first minute of M15)")
for i,n in sorted(position_hist.items()): print(f"minute_index={i} count={n}")
print("CONTIGUOUS MISSING M1 RUN LENGTHS")
for n,count in sorted(missing_runs.items()):
 print(f"run_minutes={n} runs={count}")
 for ex in examples[n]: print("  "+ex)
print("TOTALS "+ " ".join(f"{k}={v}" for k,v in sorted(grand.items())))
