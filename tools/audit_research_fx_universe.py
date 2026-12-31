#!/usr/bin/env python3
"""Audit all downloaded independent FX M15 CSV chunks without database writes."""
from __future__ import annotations
import csv, hashlib, math, sys
from collections import defaultdict
from datetime import date, datetime, timezone
from pathlib import Path
from research_market_calendar import count_missing_m15_bars

ROOT = Path(sys.argv[1]).expanduser()
START = datetime(2026, 3, 26, tzinfo=timezone.utc)
END = datetime(2026, 12, 26, tzinfo=timezone.utc)
PAIRS = ["EURUSD","GBPUSD","USDJPY","USDCHF","AUDUSD","USDCAD","NZDUSD","EURJPY","GBPJPY","EURGBP","AUDJPY"]
MONTHS = [f"2026-{m:02d}" for m in range(3, 13)]
EXPECTED_COLUMNS = {"symbol","timestamp","open","high","low","close","tick_volume","spread_pips"}

def parse_stamp(value):
    dt = datetime.fromisoformat(value.replace("Z","+00:00"))
    if dt.tzinfo is None: raise ValueError("timezone missing")
    return dt.astimezone(timezone.utc)

missing=[]; bad=[]; reports=[]; total_rows=0; total_bytes=0
pair_rows=defaultdict(int); pair_chunks=defaultdict(int); all_hashes=set()
for pair in PAIRS:
    for month in MONTHS:
        path=ROOT/pair/month/f"{pair.lower()}_m15.csv"
        if not path.is_file():
            missing.append(f"{pair}/{month}")
            continue
        digest=hashlib.sha256(path.read_bytes()).hexdigest()
        if digest in all_hashes: bad.append(f"{pair}/{month}: duplicate file hash")
        all_hashes.add(digest)
        count=0; invalid=0; duplicates=0; stamps=[]; seen=set()
        try:
            with path.open(newline="",encoding="utf-8-sig") as f:
                reader=csv.DictReader(f)
                if not reader.fieldnames or not EXPECTED_COLUMNS.issubset(set(reader.fieldnames)):
                    raise ValueError(f"required columns absent: {reader.fieldnames}")
                for row in reader:
                    count+=1
                    try:
                        if row["symbol"].strip().upper()!=pair: raise ValueError("symbol mismatch")
                        t=parse_stamp(row["timestamp"])
                        if t.minute%15 or t.second or t.microsecond: raise ValueError("not M15 aligned")
                        if not (START<=t<END): raise ValueError("timestamp outside requested range")
                        if t.strftime("%Y-%m")!=month: raise ValueError("timestamp in wrong month")
                        vals={k:float(row[k]) for k in ("open","high","low","close")}
                        if any(not math.isfinite(v) or v<=0 for v in vals.values()): raise ValueError("invalid OHLC")
                        if vals["high"]<max(vals.values()) or vals["low"]>min(vals.values()): raise ValueError("inconsistent OHLC")
                        spread=float(row["spread_pips"])
                        if not math.isfinite(spread) or spread<0: raise ValueError("invalid spread proxy")
                        if t in seen: duplicates+=1
                        seen.add(t); stamps.append(t)
                    except Exception as e:
                        invalid+=1
                        if invalid<=3: bad.append(f"{pair}/{month} row {count}: {e}")
        except Exception as e:
            bad.append(f"{pair}/{month}: {e}")
            continue
        if count==0: bad.append(f"{pair}/{month}: empty file")
        if duplicates: bad.append(f"{pair}/{month}: {duplicates} duplicate timestamps")
        if invalid: bad.append(f"{pair}/{month}: {invalid} invalid rows")
        stamps.sort()
        gaps=sum(max(0,int((b-a).total_seconds()/900)-1) for a,b in zip(stamps,stamps[1:]))
        market_open_gaps=sum(count_missing_m15_bars(int(a.timestamp()),int(b.timestamp())) for a,b in zip(stamps,stamps[1:]))
        total_rows+=count; total_bytes+=path.stat().st_size
        pair_rows[pair]+=count; pair_chunks[pair]+=1
        reports.append((pair,month,count,stamps[0].isoformat() if stamps else "-",stamps[-1].isoformat() if stamps else "-",gaps,market_open_gaps,digest[:12]))
print(f"ROOT={ROOT}")
print(f"EXPECTED_CHUNKS={len(PAIRS)*len(MONTHS)} PRESENT={len(reports)} MISSING={len(missing)}")
print(f"TOTAL_ROWS={total_rows} TOTAL_SIZE_MB={total_bytes/1048576:.2f}")
for pair in PAIRS:
    print(f"PAIR {pair} chunks={pair_chunks[pair]}/{len(MONTHS)} rows={pair_rows[pair]}")
for pair,month,count,first,last,gaps,market_open_gaps,digest in reports:
    print(f"CHUNK {pair} {month} rows={count} first={first} last={last} intrachunk_gaps_including_closures={gaps} expected_market_open_gaps={market_open_gaps} sha256={digest}")
for item in missing: print("MISSING "+item)
for item in bad: print("ISSUE "+item)
print(f"AUDIT_STATUS={'PASS' if not missing and not bad and len(reports)==len(PAIRS)*len(MONTHS) else 'FAIL'}")
sys.exit(0 if not missing and not bad and len(reports)==len(PAIRS)*len(MONTHS) else 2)
