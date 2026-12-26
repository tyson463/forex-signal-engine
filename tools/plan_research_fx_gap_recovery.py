#!/usr/bin/env python3
"""Read-only recovery planning for missing BID/ASK M1 source observations."""
from __future__ import annotations
import csv, sys, subprocess
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from research_market_calendar import fx_market_open

ROOT=Path(sys.argv[1]).expanduser()
PAIRS=["EURUSD","GBPUSD","USDJPY","USDCHF","AUDUSD","USDCAD","NZDUSD","EURJPY","GBPJPY","EURGBP","AUDJPY"]
MONTHS=[f"2026-{m:02d}" for m in range(3,13)]
M1=60_000; M15=900_000

# Run deterministic calendar/coverage tests before inspecting or planning any data recovery.
test_file = Path(__file__).with_name("test_research_market_calendar.py")
test_result = subprocess.run(
    [sys.executable, str(test_file)], text=True,
    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
)
test_lines = [line.strip() for line in test_result.stdout.splitlines() if line.strip()]
if test_result.returncode:
    print("BOUNDARY_TESTS=FAIL")
    print("\\n".join(test_lines[-12:]))
    raise SystemExit(test_result.returncode)
passed = sum(1 for line in test_lines if line.startswith("test_") and line.endswith("... ok"))
print(f"BOUNDARY_TESTS=PASS passed={passed} expected=5")
if passed != 5:
    raise SystemExit(3)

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


# Cross-pair synchronization: distinguish isolated no-tick gaps from broad feed/session outages.
# A minute is considered missing for a pair when either BID or ASK lacks that M1 candle.
print("CROSS-PAIR SYNCHRONIZED MISSING WINDOWS (>=8 of 11 pairs)")
all_stamps=[]
pair_sets={}
for pair in PAIRS:
  chunks=[]
  for month in MONTHS:
    d=ROOT/pair/month
    bf=sorted((d/"bid").glob("*.csv")); af=sorted((d/"ask").glob("*.csv"))
    if len(bf)==1 and len(af)==1:
      chunks.append((stamps(bf[0]),stamps(af[0])))
  bset=set().union(*(x[0] for x in chunks)) if chunks else set()
  aset=set().union(*(x[1] for x in chunks)) if chunks else set()
  pair_sets[pair]=(bset,aset)
  all_stamps.extend(bset); all_stamps.extend(aset)
if all_stamps:
  lo=(min(all_stamps)//M1)*M1
  hi=(max(all_stamps)//M1)*M1
  sync_runs=[]
  run_start=None; run_end=None; run_peak=0; run_minutes=0
  for t in range(lo,hi+1,M1):
    if not fx_market_open(t//1000):
      count=0
    else:
      count=sum(1 for b,a in pair_sets.values() if t not in b or t not in a)
    if count>=8:
      if run_start is None:
        run_start=t; run_minutes=0; run_peak=0
      run_end=t; run_minutes+=1; run_peak=max(run_peak,count)
    elif run_start is not None:
      sync_runs.append((run_start,run_end,run_minutes,run_peak))
      run_start=None
  if run_start is not None:
    sync_runs.append((run_start,run_end,run_minutes,run_peak))
  for start,end,n,peak in sorted(sync_runs,key=lambda x:(-x[2],x[0]))[:40]:
    a=datetime.fromtimestamp(start/1000,tz=timezone.utc)
    z=datetime.fromtimestamp(end/1000,tz=timezone.utc)
    print(f"SYNC_GAP start={a.isoformat()} end={z.isoformat()} minutes={n} peak_pairs_missing={peak}")
  print(f"SYNC_TOTAL windows={len(sync_runs)} minutes={sum(x[2] for x in sync_runs)}")


# Calendar classification of synchronized windows. This is a triage label, not
# proof that a provider had no prices. Holiday dates are explicitly identified
# as candidates unless confirmed by Dukascopy's instrument-specific schedule.
from zoneinfo import ZoneInfo
NY = ZoneInfo("America/New_York")
print("SYNCHRONIZED WINDOW CALENDAR CLASSIFICATION (triage only)")
for start,end,n,peak in sorted(sync_runs,key=lambda x:x[0]):
    a=datetime.fromtimestamp(start/1000,tz=timezone.utc)
    z=datetime.fromtimestamp(end/1000,tz=timezone.utc)
    ny=a.astimezone(NY)
    if a.date().isoformat() == "2026-12-25":
        category="CHRISTMAS_DAY_MAJOR_HOLIDAY_CANDIDATE"
    elif a.date().isoformat() == "2026-12-24":
        category="CHRISTMAS_EVE_HOLIDAY_PERIOD_REVIEW"
    elif a.weekday() == 6 and (a.hour in (20,21,22,23) or z.hour in (20,21,22,23)):
        category="SUNDAY_WEEKLY_OPEN_BOUNDARY_REVIEW"
    elif a.weekday() == 4 and (a.hour >= 20 or z.hour >= 20):
        category="FRIDAY_WEEKLY_CLOSE_BOUNDARY_REVIEW"
    else:
        category="SYNCHRONIZED_FEED_GAP_INVESTIGATE"
    print(f"CLASSIFIED start={a.isoformat()} end={z.isoformat()} ny_start={ny.isoformat()} minutes={n} peak_pairs_missing={peak} category={category}")
print("NOTE Calendar categories are triage only; do not delete or fabricate data. Confirm feed-specific holiday hours before excluding any interval.")

# Emit a deterministic, pair-specific recovery manifest alongside the console plan.
# This is a derived report only; raw BID/ASK inputs and M15 outputs are untouched.
manifest = ROOT / "recovery_gap_manifest.csv"
manifest_tool = Path(__file__).with_name("export_research_fx_gap_manifest.py")
manifest_result = subprocess.run(
    [sys.executable, str(manifest_tool), str(ROOT), str(manifest)],
    text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=1800,
)
print("PAIR-SPECIFIC GAP MANIFEST")
print(f"COMMAND: python {manifest_tool.name} {ROOT} {manifest}")
print(manifest_result.stdout)
if manifest_result.returncode:
    raise SystemExit(manifest_result.returncode)
print(f"MANIFEST_PATH={manifest}")

