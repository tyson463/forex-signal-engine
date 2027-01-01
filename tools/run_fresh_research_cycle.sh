#!/data/data/com.termux/files/usr/bin/bash
# Refresh every required FX pair from Dukascopy, import complete paired M15 bars,
# then run one research-only tournament. Never touches cTrader or live trading.
set -euo pipefail

ROOT="${REPO_DIR:-$HOME/forex-signal-engine}"
OUT_BASE="${RESEARCH_FRESH_DATA_DIR:-$HOME/forex-research-universe/fresh_cycle}"
START="2026-12-28T00:00:00Z"
END="$(python - <<'PY'
from datetime import datetime, timezone
now = datetime.now(timezone.utc)
minute = (now.minute // 15) * 15
end = now.replace(minute=minute, second=0, microsecond=0)
print(end.strftime("%Y-%m-%dT%H:%M:00Z"))
PY
)"
END_TAG="$(printf '%s' "$END" | tr ':T-' '_')"

cd "$ROOT"
test -s tools/aggregate_dukascopy_m1_bid_ask_to_m15.py
test -s tools/import_research_m15_csv.py
test -s tools/run_independent_research.py
command -v npx >/dev/null
command -v python >/dev/null

if [ "$END" < "$START" ] || [ "$END" = "$START" ]; then
  echo "ERROR: end time must be later than the fixed refresh start" >&2
  exit 2
fi

mkdir -p "$OUT_BASE/$END_TAG"
PAIRS=(eurusd gbpusd usdjpy usdchf audusd usdcad nzdusd eurjpy gbpjpy eurgbp audjpy)

echo "FRESH_RESEARCH_START=$START"
echo "FRESH_RESEARCH_END_EXCLUSIVE=$END"
echo "PAIR_COUNT=${#PAIRS[@]}"

for PAIR in "${PAIRS[@]}"; do
  UPPER="$(printf '%s' "$PAIR" | tr '[:lower:]' '[:upper:]')"
  DIR="$OUT_BASE/$END_TAG/$UPPER"
  mkdir -p "$DIR"

  echo "=== DOWNLOAD $UPPER BID ==="
  npx --yes dukascopy-node -i "$PAIR" -from "$START" -to "$END" -t m1 -p bid -f csv \
    -dir "$DIR" -fn "${PAIR}_${END_TAG}_bid" \
    --batch-size 1 --batch-pause 1000 --request-interval 1000 --retries 2 --cache

  echo "=== DOWNLOAD $UPPER ASK ==="
  npx --yes dukascopy-node -i "$PAIR" -from "$START" -to "$END" -t m1 -p ask -f csv \
    -dir "$DIR" -fn "${PAIR}_${END_TAG}_ask" \
    --batch-size 1 --batch-pause 1000 --request-interval 1000 --retries 2 --cache

  BID="$DIR/${PAIR}_${END_TAG}_bid.csv"
  ASK="$DIR/${PAIR}_${END_TAG}_ask.csv"
  M15="$DIR/${PAIR,,}_m15.csv"
  test -s "$BID"
  test -s "$ASK"

  python tools/aggregate_dukascopy_m1_bid_ask_to_m15.py \
    --bid "$BID" --ask "$ASK" --symbol "$UPPER" --output "$M15"

  python tools/import_research_m15_csv.py "$M15" \
    --source dukascopy_m1_bid_ask_aggregated \
    --reference "$UPPER $START to $END UTC; paired Dukascopy M1 BID/ASK" \
    --notes "Fresh paired M1 data aggregated to complete M15 only; spread is p90 minute-close proxy; commission, actual slippage, financing and conversion remain unknown."

  echo "IMPORTED_PAIR=$UPPER"
done

echo "=== STARTING ONE-SHOT INTEGRATED RESEARCH ==="
python tools/run_independent_research.py --one-shot
