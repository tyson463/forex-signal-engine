#!/usr/bin/env python3
"""Import independently sourced M15 OHLC CSV into the research-only store.

Required columns: symbol,timestamp,open,high,low,close
Optional: tick_volume,spread_pips
Timestamp must be ISO-8601 with timezone or Unix seconds.
No broker API, credentials, order, or execution code is imported.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import math
import os
import re
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.research_market_calendar import count_missing_m15_bars

import psycopg

SYMBOL_RE = re.compile(r"^[A-Z]{6}$")
REQUIRED = {"symbol", "timestamp", "open", "high", "low", "close"}


def parse_time(value: str) -> datetime:
    raw = value.strip()
    if raw.isdigit():
        return datetime.fromtimestamp(int(raw), tz=timezone.utc)
    parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("timestamp must include timezone")
    return parsed.astimezone(timezone.utc)


def read_rows(path: Path):
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    accepted, rejected = [], 0
    rejected_by_symbol = defaultdict(int)
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames or not REQUIRED.issubset(set(reader.fieldnames)):
            raise ValueError("CSV requires columns: " + ",".join(sorted(REQUIRED)))
        for row in reader:
            raw_symbol = (row.get('symbol') or '').strip().upper()
            try:
                symbol = row["symbol"].strip().upper()
                if not SYMBOL_RE.fullmatch(symbol):
                    raise ValueError("invalid six-letter FX symbol")
                stamp = parse_time(row["timestamp"])
                if stamp.second or stamp.microsecond or stamp.minute % 15:
                    raise ValueError("timestamp is not aligned to an M15 boundary")
                prices = {key: float(row[key]) for key in ("open", "high", "low", "close")}
                if any(not math.isfinite(value) or value <= 0 for value in prices.values()):
                    raise ValueError("non-positive OHLC")
                if prices["high"] < max(prices.values()) or prices["low"] > min(prices.values()):
                    raise ValueError("inconsistent OHLC range")
                volume = int(row["tick_volume"]) if row.get("tick_volume", "").strip() else None
                spread = float(row["spread_pips"]) if row.get("spread_pips", "").strip() else None
                if volume is not None and volume < 0 or spread is not None and (not math.isfinite(spread) or spread < 0):
                    raise ValueError("negative volume or spread")
                accepted.append((symbol, stamp, prices["open"], prices["high"],
                                 prices["low"], prices["close"], volume, spread))
            except (ValueError, TypeError, OverflowError):
                rejected += 1
                rejected_by_symbol[raw_symbol if SYMBOL_RE.fullmatch(raw_symbol) else 'UNRESOLVED'] += 1
    # Deterministic de-duplication; last valid row wins for same pair/time.
    unique = {(r[0], r[1]): r for r in accepted}
    duplicate_by_symbol = defaultdict(int)
    for row in accepted:
        key = (row[0], row[1])
        if unique[key] is not row:
            duplicate_by_symbol[row[0]] += 1
    return digest, list(unique.values()), rejected, len(accepted) - len(unique), dict(rejected_by_symbol), dict(duplicate_by_symbol)


def import_csv(path: Path, source: str, reference: str | None, notes: str | None, replace_existing: bool = False):
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        raise RuntimeError("DATABASE_URL is required")
    digest, rows, rejected, duplicates, rejected_by_symbol, duplicate_by_symbol = read_rows(path)
    if not rows:
        raise ValueError('CSV contains no valid M15 candles; empty batches are not imported')
    grouped = defaultdict(list)
    for row in rows:
        grouped[row[0]].append(row)
    with psycopg.connect(database_url) as conn:
        existing = conn.execute(
            "SELECT batch_id FROM research_market_data_batches WHERE file_sha256=%s AND timeframe='M15'",
            (digest,),
        ).fetchone()
        if existing:
            return {"status": "already_imported", "batch_id": existing[0], "rows": len(rows)}
        first = min((r[1] for r in rows), default=None)
        last = max((r[1] for r in rows), default=None)
        batch_id = conn.execute(
            """INSERT INTO research_market_data_batches
               (source_name,source_reference,timeframe,file_sha256,rows_received,
                rows_inserted,rows_rejected,first_candle_at,last_candle_at,notes)
               VALUES (%s,%s,'M15',%s,%s,%s,%s,%s,%s,%s) RETURNING batch_id""",
            (source, reference, digest, len(rows)+rejected+duplicates,
             len(rows), rejected+duplicates, first, last, notes),
        ).fetchone()[0]
        inserted = 0
        for symbol, items in grouped.items():
            cursor = conn.cursor()
            conflict_sql = (\
                "DO UPDATE SET open=EXCLUDED.open, high=EXCLUDED.high, low=EXCLUDED.low, "\
                "close=EXCLUDED.close, tick_volume=EXCLUDED.tick_volume, "\
                "spread_pips=EXCLUDED.spread_pips, source_name=EXCLUDED.source_name, "\
                "source_batch_id=EXCLUDED.source_batch_id, ingested_at=NOW()"\
                if replace_existing else "DO NOTHING"\
            )\
            cursor.executemany(\
                """INSERT INTO research_market_candles\
                   (symbol,timeframe,candle_at,open,high,low,close,tick_volume,\
                    spread_pips,source_name,source_batch_id)\
                   VALUES (%s,'M15',%s,%s,%s,%s,%s,%s,%s,%s,%s)\
                   ON CONFLICT (symbol,timeframe,candle_at) """ + conflict_sql,
                [(r[0],r[1],r[2],r[3],r[4],r[5],r[6],r[7],source,batch_id) for r in items],
            )
            inserted += max(cursor.rowcount, 0)
            cursor.close()
            times = sorted(r[1] for r in items)
            gap_count = sum(
                count_missing_m15_bars(int(a.timestamp()), int(b.timestamp()))
                for a,b in zip(times, times[1:])
            )
            conn.execute(
                """INSERT INTO research_market_data_quality
                   (batch_id,symbol,timeframe,candle_count,duplicate_count,
                    invalid_count,gap_count,first_candle_at,last_candle_at)
                   VALUES (%s,%s,'M15',%s,%s,%s,%s,%s,%s)
                   ON CONFLICT (batch_id,symbol) DO NOTHING""",
                (batch_id,symbol,len(items),duplicate_by_symbol.get(symbol, 0),rejected_by_symbol.get(symbol, 0),gap_count,times[0],times[-1]),
            )
        conn.execute(
            "UPDATE research_market_data_batches SET rows_inserted=%s WHERE batch_id=%s",
            (inserted,batch_id),
        )
    return {"status":"imported","batch_id":batch_id,"file_sha256":digest,
            "valid_unique_rows":len(rows),"inserted_rows":inserted,
            "rejected_rows":rejected,"duplicate_rows":duplicates,
            "symbols":sorted(grouped)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv_file", type=Path)
    parser.add_argument("--source", required=True)
    parser.add_argument("--reference")
    parser.add_argument("--notes")
    parser.add_argument("--replace-existing", action="store_true",\
                        help="replace conflicting candle values and provenance with this validated source")
    args = parser.parse_args()
    print(import_csv(args.csv_file, args.source, args.reference, args.notes, args.replace_existing))


if __name__ == "__main__":
    main()
