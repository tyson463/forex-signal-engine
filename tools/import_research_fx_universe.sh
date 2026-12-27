#!/usr/bin/env bash
# Import the audited 11-pair independent M15 dataset into the Recovery research DB.
# Uses DATABASE_URL or the private local Recovery URL file. Never prints the connection string.
set -euo pipefail

ROOT="${1:-$HOME/forex-research-universe}"
REPO_DIR="${REPO_DIR:-$HOME/forex-signal-engine}"
if [ -z "${DATABASE_URL:-}" ]; then
  DATABASE_URL_FILE="${RESEARCH_DATABASE_URL_FILE:-$HOME/.config/forex-signal-engine/research_database_url}"
  if [ -r "$DATABASE_URL_FILE" ]; then
    IFS= read -r DATABASE_URL < "$DATABASE_URL_FILE" || true
    export DATABASE_URL
  fi
fi
if [ -z "${DATABASE_URL:-}" ]; then
  echo "ERROR: DATABASE_URL is unset and the local Recovery URL file is unavailable. Save it at ~/.config/forex-signal-engine/research_database_url or set RESEARCH_DATABASE_URL_FILE." >&2
  exit 2
fi

python "$REPO_DIR/tools/audit_research_fx_universe.py" "$ROOT"

# Fail closed if the research runtime has been enabled before import.
python - <<'PY'
import os, psycopg
with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
    row = conn.execute("SELECT enabled FROM research_runtime_control WHERE id=1").fetchone()
    if not row or row[0] is not False:
        raise SystemExit("ERROR: research runtime must remain OFF during data import")
    print("DATABASE_PREFLIGHT=PASS research_runtime_enabled=false")
PY

PAIRS=(EURUSD GBPUSD USDJPY USDCHF AUDUSD USDCAD NZDUSD EURJPY GBPJPY EURGBP AUDJPY)
MONTHS=(2026-03 2026-04 2026-05 2026-06 2026-07 2026-08 2026-09 2026-10 2026-11 2026-12)
for PAIR in "${PAIRS[@]}"; do
  for MONTH in "${MONTHS[@]}"; do
    FILE="$ROOT/$PAIR/$MONTH/${PAIR,,}_m15.csv"
    test -s "$FILE"
    echo "IMPORT $PAIR $MONTH"
    python "$REPO_DIR/tools/import_research_m15_csv.py" "$FILE" \
      --source dukascopy_m1_bid_ask_aggregated \
      --reference "$PAIR $MONTH UTC; Dukascopy M1 BID/ASK aggregated to complete M15" \
      --notes "Validated 15 paired M1 observations per M15; p90 minute-close spread proxy; no interpolation; commission, slippage, swap and conversion costs not included." \
      --replace-existing
  done
done

python - <<'PY'
import os, psycopg, sys
start="2026-03-26 00:00:00+00"
end="2026-12-26 00:00:00+00"
expected={"EURUSD","GBPUSD","USDJPY","USDCHF","AUDUSD","USDCAD","NZDUSD","EURJPY","GBPJPY","EURGBP","AUDJPY"}
with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
    rows=conn.execute("""
      SELECT symbol,count(*) AS candles,count(spread_pips) AS spread_rows,
             count(*) FILTER (WHERE source_name='dukascopy_m1_bid_ask_aggregated') AS dukascopy_rows,
             min(candle_at),max(candle_at),count(DISTINCT candle_at::date) AS days
      FROM research_market_candles
      WHERE timeframe='M15' AND candle_at >= %s::timestamptz AND candle_at < %s::timestamptz
      GROUP BY symbol ORDER BY symbol
    """,(start,end)).fetchall()
    symbols={r[0] for r in rows}
    print("POST_IMPORT_COVERAGE")
    for r in rows:
        print(f"PAIR {r[0]} candles={r[1]} spread_rows={r[2]} dukascopy_rows={r[3]} first={r[4]} last={r[5]} days={r[6]}")
    if symbols != expected:
        raise SystemExit(f"ERROR: expected 11 FX pairs, got {sorted(symbols)}")
    if any(r[1] <= 0 or r[1] != r[2] or r[1] != r[3] for r in rows):
        raise SystemExit("ERROR: empty series, incomplete spread coverage, or mixed source provenance")
    enabled=conn.execute("SELECT enabled FROM research_runtime_control WHERE id=1").fetchone()[0]
    if enabled is not False:
        raise SystemExit("ERROR: research runtime unexpectedly enabled")
    print(f"IMPORT_AUDIT=PASS pairs={len(rows)} full_spread_coverage=true research_runtime_enabled=false")
PY
\\r'}"
    export DATABASE_URL
  fi
fi
if [ -z "${DATABASE_URL:-}" ]; then
  echo "ERROR: DATABASE_URL is unset and the local Recovery URL file is unavailable. Save it at ~/.config/forex-signal-engine/research_database_url or set RESEARCH_DATABASE_URL_FILE." >&2
  exit 2
fi

python "$REPO_DIR/tools/audit_research_fx_universe.py" "$ROOT"

# Fail closed if the research runtime has been enabled before import.
python - <<'PY'
import os, psycopg
with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
    row = conn.execute("SELECT enabled FROM research_runtime_control WHERE id=1").fetchone()
    if not row or row[0] is not False:
        raise SystemExit("ERROR: research runtime must remain OFF during data import")
    print("DATABASE_PREFLIGHT=PASS research_runtime_enabled=false")
PY

PAIRS=(EURUSD GBPUSD USDJPY USDCHF AUDUSD USDCAD NZDUSD EURJPY GBPJPY EURGBP AUDJPY)
MONTHS=(2026-03 2026-04 2026-05 2026-06 2026-07 2026-08 2026-09 2026-10 2026-11 2026-12)
for PAIR in "${PAIRS[@]}"; do
  for MONTH in "${MONTHS[@]}"; do
    FILE="$ROOT/$PAIR/$MONTH/${PAIR,,}_m15.csv"
    test -s "$FILE"
    echo "IMPORT $PAIR $MONTH"
    python "$REPO_DIR/tools/import_research_m15_csv.py" "$FILE" \
      --source dukascopy_m1_bid_ask_aggregated \
      --reference "$PAIR $MONTH UTC; Dukascopy M1 BID/ASK aggregated to complete M15" \
      --notes "Validated 15 paired M1 observations per M15; p90 minute-close spread proxy; no interpolation; commission, slippage, swap and conversion costs not included." \
      --replace-existing
  done
done

python - <<'PY'
import os, psycopg, sys
start="2026-03-26 00:00:00+00"
end="2026-12-26 00:00:00+00"
expected={"EURUSD","GBPUSD","USDJPY","USDCHF","AUDUSD","USDCAD","NZDUSD","EURJPY","GBPJPY","EURGBP","AUDJPY"}
with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
    rows=conn.execute("""
      SELECT symbol,count(*) AS candles,count(spread_pips) AS spread_rows,
             count(*) FILTER (WHERE source_name='dukascopy_m1_bid_ask_aggregated') AS dukascopy_rows,
             min(candle_at),max(candle_at),count(DISTINCT candle_at::date) AS days
      FROM research_market_candles
      WHERE timeframe='M15' AND candle_at >= %s::timestamptz AND candle_at < %s::timestamptz
      GROUP BY symbol ORDER BY symbol
    """,(start,end)).fetchall()
    symbols={r[0] for r in rows}
    print("POST_IMPORT_COVERAGE")
    for r in rows:
        print(f"PAIR {r[0]} candles={r[1]} spread_rows={r[2]} dukascopy_rows={r[3]} first={r[4]} last={r[5]} days={r[6]}")
    if symbols != expected:
        raise SystemExit(f"ERROR: expected 11 FX pairs, got {sorted(symbols)}")
    if any(r[1] <= 0 or r[1] != r[2] or r[1] != r[3] for r in rows):
        raise SystemExit("ERROR: empty series, incomplete spread coverage, or mixed source provenance")
    enabled=conn.execute("SELECT enabled FROM research_runtime_control WHERE id=1").fetchone()[0]
    if enabled is not False:
        raise SystemExit("ERROR: research runtime unexpectedly enabled")
    print(f"IMPORT_AUDIT=PASS pairs={len(rows)} full_spread_coverage=true research_runtime_enabled=false")
PY
