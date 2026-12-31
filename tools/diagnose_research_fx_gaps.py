#!/usr/bin/env python3
"""Diagnose missing M15 bars against retained raw Dukascopy BID/ASK M1 files.

Read-only: never imports data or contacts a broker/database.
"""
from __future__ import annotations
import csv, sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from research_market_calendar import fx_market_open

ROOT = Path(sys.argv[1]).expanduser()
PAIRS = ["EURUSD","GBPUSD","USDJPY","USDCHF","AUDUSD","USDCAD","NZDUSD","EURJPY","GBPJPY","EURGBP","AUDJPY"]
MONTHS = [f"2026-{m:02d}" for m in range(3,13)]
M1=60_000
M15=900_000

def load(path):
    stamps=set()
    with path.open(newline="",encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            try: stamps.add(int(row["timestamp"]))
            except (KeyError,TypeError,ValueError): continue
    return stamps

grand=Counter()
for pair in PAIRS:
  for month in MONTHS:
    d=ROOT/pair/month
    out=d/f"{pair.lower()}_m15.csv"
    bid_files=sorted((d/"bid").glob("*.csv"))
    ask_files=sorted((d/"ask").glob("*.csv"))
    if not out.is_file() or len(bid_files)!=1 or len(ask_files)!=1:
      print(f"CHUNK {pair} {month} ERROR output={out.is_file()} bid_files={len(bid_files)} ask_files={len(ask_files)}")
      grand["chunk_errors"]+=1
      continue
    bid=load(bid_files[0]); ask=load(ask_files[0])
    observed=set()
    with out.open(newline="",encoding="utf-8-sig") as f:
      for row in csv.DictReader(f):
        try:
          dt=datetime.fromisoformat(row["timestamp"].replace("Z","+00:00"))
          observed.add(int(dt.timestamp()*1000))
        except Exception: pass
    # Consider only M15 starts inside the raw-data coverage envelope and
    # expected open intervals. Classify each absent output bucket by raw M1 coverage.
    lo=min(bid|ask) if bid or ask else 0
    hi=max(bid|ask) if bid or ask else 0
    categories=Counter()
    examples=defaultdict(list)
    for start in range((lo//M15)*M15, (hi//M15)*M15+1, M15):
      if start in observed or not fx_market_open(start//1000):
        continue
      expected=set(range(start,start+M15,M1))
      b=len(expected & bid); a=len(expected & ask); paired=len(expected & bid & ask)
      if paired==15 and b==15 and a==15: reason="complete_raw_but_output_missing"
      elif paired==0 and b==0 and a==0: reason="no_raw_minutes"
      elif b==15 and a<15: reason="ask_side_missing"
      elif a==15 and b<15: reason="bid_side_missing"
      elif b<15 and a<15 and paired<15: reason="both_sides_incomplete"
      else: reason="partial_or_unmatched_minutes"
      categories[reason]+=1
      if len(examples[reason])<3:
        examples[reason].append(datetime.fromtimestamp(start/1000,tz=timezone.utc).isoformat()+f" paired={paired}/15 bid={b}/15 ask={a}/15")
    grand.update(categories)
    summary=" ".join(f"{k}={v}" for k,v in sorted(categories.items()))
    print(f"CHUNK {pair} {month} raw_bid={len(bid)} raw_ask={len(ask)} output_m15={len(observed)} missing_open_buckets={sum(categories.values())} {summary}")
    for reason,items in examples.items():
      for item in items: print(f"  EXAMPLE {reason}: {item}")
print("TOTALS "+" ".join(f"{k}={v}" for k,v in sorted(grand.items())))
