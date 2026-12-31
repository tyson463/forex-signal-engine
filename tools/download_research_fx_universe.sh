#!/data/data/com.termux/files/usr/bin/bash
# Download and aggregate the full supported FX research universe.
# Research data only: no cTrader, broker, order, or execution operations.
set -euo pipefail

START_DATE="${1:-2026-03-26}"
END_EXCLUSIVE="${2:-2026-12-26}"
OUT_DIR="${3:-$HOME/forex-research-universe}"
REPO_DIR="${REPO_DIR:-$HOME/forex-signal-engine}"

command -v python >/dev/null
command -v npx >/dev/null
test -f "$REPO_DIR/tools/aggregate_dukascopy_m1_bid_ask_to_m15.py"
test -f "$REPO_DIR/tools/import_research_m15_csv.py"

mkdir -p "$OUT_DIR"
PAIRS=(eurusd gbpusd usdjpy usdchf audusd usdcad nzdusd eurjpy gbpjpy eurgbp audjpy)

# Produce non-overlapping calendar-month chunks; END_EXCLUSIVE is never downloaded.
while IFS=' ' read -r FROM TO LABEL; do
  for PAIR in "${PAIRS[@]}"; do
    UPPER="$(printf '%s' "$PAIR" | tr '[:lower:]' '[:upper:]')"
    CHUNK_DIR="$OUT_DIR/$UPPER/$LABEL"
    mkdir -p "$CHUNK_DIR/bid" "$CHUNK_DIR/ask"
    BID_PREFIX="$PAIR-m1-bid-$LABEL"
    ASK_PREFIX="$PAIR-m1-ask-$LABEL"

    echo "=== $UPPER $FROM to $TO (end exclusive): BID ==="
    npx --yes dukascopy-node -i "$PAIR" -from "$FROM" -to "$TO" -t m1 -p bid -f csv -v \
      -dir "$CHUNK_DIR/bid" -fn "$BID_PREFIX" --batch-size 5 --batch-pause 2000 --retries 3 --cache

    echo "=== $UPPER $FROM to $TO (end exclusive): ASK ==="
    npx --yes dukascopy-node -i "$PAIR" -from "$FROM" -to "$TO" -t m1 -p ask -f csv -v \
      -dir "$CHUNK_DIR/ask" -fn "$ASK_PREFIX" --batch-size 5 --batch-pause 2000 --retries 3 --cache

    mapfile -t BID_FILES < <(find "$CHUNK_DIR/bid" -maxdepth 1 -type f -name '*.csv' -print)
    mapfile -t ASK_FILES < <(find "$CHUNK_DIR/ask" -maxdepth 1 -type f -name '*.csv' -print)
    if [ "${#BID_FILES[@]}" -ne 1 ] || [ "${#ASK_FILES[@]}" -ne 1 ]; then
      echo "ERROR: expected exactly one BID and one ASK CSV for $UPPER $LABEL; found BID=${#BID_FILES[@]} ASK=${#ASK_FILES[@]}" >&2
      exit 2
    fi

    OUTPUT="$CHUNK_DIR/${UPPER,,}_m15.csv"
    python "$REPO_DIR/tools/aggregate_dukascopy_m1_bid_ask_to_m15.py" \
      --bid "${BID_FILES[0]}" --ask "${ASK_FILES[0]}" --symbol "$UPPER" --output "$OUTPUT"

    python - "$OUTPUT" <<'PY'
import csv, hashlib, sys
from pathlib import Path
p=Path(sys.argv[1])
with p.open(newline='', encoding='utf-8') as f:
    rows=list(csv.DictReader(f))
if not rows:
    raise SystemExit(f"ERROR: no complete M15 bars in {p}")
print(f"VALIDATED file={p} rows={len(rows)} sha256={hashlib.sha256(p.read_bytes()).hexdigest()}")
PY

    if [ -n "${DATABASE_URL:-}" ]; then
      python "$REPO_DIR/tools/import_research_m15_csv.py" "$OUTPUT" \
        --source dukascopy_m1_bid_ask_aggregated \
        --reference "$UPPER $FROM to $TO UTC (end exclusive)" \
        --notes "Paired M1 BID/ASK; incomplete M15 buckets excluded; spread is minute-close proxy; non-spread execution costs unknown."
    else
      echo "DATABASE_URL not set; retained validated CSV for later import: $OUTPUT"
    fi
  done
done < <(python - "$START_DATE" "$END_EXCLUSIVE" <<'PY'
from datetime import date
import sys
start=date.fromisoformat(sys.argv[1])
end=date.fromisoformat(sys.argv[2])
if end <= start:
    raise SystemExit("END_EXCLUSIVE must be after START_DATE")
cursor=start
while cursor < end:
    next_month=(cursor.replace(day=28)+__import__('datetime').timedelta(days=4)).replace(day=1)
    stop=min(next_month,end)
    print(cursor.isoformat(),stop.isoformat(),cursor.strftime('%Y-%m'))
    cursor=stop
PY
)

echo "ALL REQUESTED PAIR/MONTH CHUNKS PROCESSED."
echo "Review every per-chunk report and Recovery batch/quality record before any research run."
