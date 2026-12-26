# Independent M15 research data: Android / Termux pilot

This is a research-only data-ingestion procedure. It does not enable the research
runtime, contact cTrader, submit orders, or change DEMO trading.

## Pilot scope

Start with EURUSD for one complete historical day. Do not begin with a multi-year
or multi-pair tick download: raw tick files can be large. The pilot validates the
download -> bid/ask aggregation -> CSV validation -> Recovery database path.

Example date below: 2026-12-22 (UTC). Choose another completed trading day if needed.
The end date is exclusive.

## 1. Prepare Termux

In Termux:

```sh
pkg update -y
pkg install -y nodejs-lts python git
python -m pip install --upgrade pip
python -m pip install "psycopg[binary]>=3.1,<4"
```

If Termux's Python blocks global pip installation, use a virtual environment:

```sh
python -m venv ~/research-venv
. ~/research-venv/bin/activate
python -m pip install "psycopg[binary]>=3.1,<4"
```

## 2. Download one day of EURUSD bid/ask ticks

```sh
mkdir -p ~/forex-research-pilot
cd ~/forex-research-pilot
npx --yes dukascopy-node -i eurusd -from 2026-12-22 -to 2026-12-23 -t tick -f csv -dir ./ticks -fn eurusd-20261222 --batch-size 5 --batch-pause 2000 --retries 3 --cache
```

The downloader writes a CSV with `timestamp,askPrice,bidPrice` (and normally
ask/bid volume). Tick timestamps are Unix milliseconds in UTC. The end date is
exclusive. The downloader is a third-party open-source wrapper for Dukascopy's
historical feed; verify the applicable source terms before large-scale use.

Check the output exists:

```sh
ls -lh ./ticks
```

## 3. Convert ticks to M15 candles plus spread observations

From the cloned repository root (or copy the repository scripts into the working
folder), run:

```sh
python tools/aggregate_dukascopy_ticks_to_m15.py ./ticks/eurusd-20261222.csv --symbol EURUSD --output ./eurusd_m15.csv
```

Use the actual filename printed by the downloader if it differs. The converter
creates bid-side OHLC bars and a per-bar nearest-rank p90 spread estimate from
observed ask-minus-bid ticks. It reports received/valid/rejected ticks, rejection
reasons, bar count, and UTC coverage.

Inspect the output before importing:

```sh
head -5 ./eurusd_m15.csv
wc -l ./eurusd_m15.csv
```

A complete 24-hour calendar day is not expected to contain 96 FX bars because the
market is closed over the weekend and has a daily rollover break. The importer
and research adapter account for approximate weekly FX hours; public holidays
are not modelled and must be considered when reviewing gaps.

## 4. Import into the Recovery research database

Use the Recovery project's **read-write** connection string for the research
database, not the suspended original database. Keep the connection string private:
do not paste it into chat, commit it, or put it in shell history.

From the repository root, install dependencies and set the connection string
interactively:

```sh
python -m pip install "psycopg[binary]>=3.1,<4"
read -rsp "Recovery DATABASE_URL: " DATABASE_URL
printf '\\n'
export DATABASE_URL
python tools/import_research_m15_csv.py ./eurusd_m15.csv --source dukascopy_historical_ticks --reference "EURUSD 2026-12-22 UTC" --notes "One-day Termux pilot; bid OHLC; per-bar tick spread p90"
unset DATABASE_URL
```

The importer validates symbol, UTC timestamp alignment, OHLC, spread and volume;
deduplicates rows; records a SHA256 batch hash; and stores batch-level quality
counts. Re-running the exact same file is idempotent.

## 5. Verify before expanding

The import output must report `status=imported`, a positive inserted row count,
and the expected symbol. Then verify in Recovery:

```sql
SELECT symbol, count(*) AS candles,
       min(candle_at) AS first_utc, max(candle_at) AS last_utc,
       count(spread_pips) AS spread_observations
FROM research_market_candles
WHERE timeframe = 'M15'
GROUP BY symbol;

SELECT batch_id, source_name, rows_received, rows_inserted, rows_rejected,
       first_candle_at, last_candle_at
FROM research_market_data_batches
ORDER BY batch_id DESC
LIMIT 5;

SELECT *
FROM research_market_data_quality
ORDER BY quality_id DESC
LIMIT 10;
```

For the pilot, check:
- Candle count and first/last UTC timestamps match the downloaded day.
- Spread observations are present for the imported bars.
- Rejected/duplicate rows and calendar-aware gaps are understood.
- No unexplained data holes or impossible OHLC values exist.

Only after the one-day pilot is clean should we expand to multiple days and pairs.
A one-day pilot is an ingestion test, not enough history for a meaningful strategy
tournament or promotion decision.

## Important limits

- The runner requires the Recovery research switch to be explicitly enabled by
  the user; this guide does not enable it or start a research run.
- Commission, slippage, financing/swap and account-currency conversion are not
  supplied by this pipeline and remain unknown/unverified.
- The tick-to-bar spread is a historical observed spread proxy, not a complete
  execution-cost model.
- Never use this independent research database to route DEMO or live orders.
