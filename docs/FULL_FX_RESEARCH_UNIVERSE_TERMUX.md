# Full FX research-universe data expansion (Termux)

This procedure expands the independent M15 research store across the engine's
11 supported FX pairs and historical days. It is research-only: it does not
connect to cTrader, place orders, enable DEMO execution, or switch on the
research runner.

## Coverage target

The current engine research FX universe is:

- Majors: EURUSD, GBPUSD, USDJPY, USDCHF, AUDUSD, USDCAD, NZDUSD
- Crosses: EURJPY, GBPJPY, EURGBP, AUDJPY

Gold (XAUUSD) is not included in this FX batch job: it requires a separate
instrument/pip/contract-cost model and must not be treated as a six-letter FX
pair.

Default date interval is 2026-03-26 through 2026-12-25 UTC inclusive
(the end argument is exclusive). Change the dates only when a different
historical window is explicitly intended. Dukascopy history availability and
source terms must be checked for every pair/date; the script stops on a missing
or ambiguous BID/ASK CSV rather than silently marking the pair complete.

## 1. Get the research branch in Termux

If the repository is already cloned:

```sh
cd ~/forex-signal-engine
git fetch origin research/independent-market-data-pipeline
git checkout research/independent-market-data-pipeline
git pull --ff-only origin research/independent-market-data-pipeline
```

Otherwise clone it:

```sh
git clone --branch research/independent-market-data-pipeline https://github.com/tyson463/forex-signal-engine.git ~/forex-signal-engine
```

Install the downloader/runtime prerequisites if they are not already present:

```sh
pkg update -y
pkg install -y nodejs-lts python git
python -m pip install --user "psycopg[binary]>=3.2,<4"
```

## 2. Run the all-pairs downloader and converter

```sh
cd ~/forex-signal-engine
bash tools/download_research_fx_universe.sh 2026-03-26 2026-12-26
```

It downloads monthly M1 BID and ASK CSVs for all 11 pairs, then uses the
paired-side converter to produce monthly M15 CSVs. A bar is emitted only when
all 15 minute timestamps exist on both BID and ASK. Missing/incomplete buckets
are excluded, never interpolated. Every chunk prints its row count and SHA-256.

Expected output root:

```
~/forex-research-universe/
```

Allow substantial network and phone storage. Keep the source BID and ASK CSVs;
they are provenance evidence and must not be deleted after aggregation. If a
chunk fails, fix/retry that exact pair/month before treating coverage as
complete. The script stops rather than silently skipping it.

## 3. Optional direct import into Recovery

The importer and one-shot runner first use DATABASE_URL. If it is unset, they
read one line from the private local file
`~/.config/forex-signal-engine/research_database_url`. Set
`RESEARCH_DATABASE_URL_FILE` to override that path. The URL is never printed.
Never paste it into chat or commit it.

If the file is not present, you can set DATABASE_URL for the current Termux
session without displaying it:

```sh
read -rsp "Recovery research DATABASE_URL: " DATABASE_URL
printf '\\n'
export DATABASE_URL
bash tools/download_research_fx_universe.sh 2026-03-26 2026-12-26
unset DATABASE_URL
```

If the CSVs were already downloaded without DATABASE_URL, import each generated
M15 CSV with the repository importer:

```sh
find ~/forex-research-universe -type f -name '*_m15.csv' -print
```

For each file, use:

```sh
python tools/import_research_m15_csv.py /absolute/path/to/pair_m15.csv \
  --source dukascopy_m1_bid_ask_aggregated \
  --reference "PAIR YYYY-MM UTC" \
  --notes "Paired M1 BID/ASK; incomplete M15 buckets excluded; spread is minute-close proxy; non-spread execution costs unknown."
```

The importer is SHA-256 idempotent. Review every import result and database
batch/quality record; a successful download alone is not a successful import.

## 4. Coverage and cost gate before any tournament

Recovery must be checked by pair and date, not just by total row count:

```sql
SELECT symbol, timeframe,
       count(*) AS candles,
       count(spread_pips) AS spread_observations,
       round(100.0 * count(spread_pips) / NULLIF(count(*),0), 2) AS spread_coverage_pct,
       min(candle_at) AS first_utc,
       max(candle_at) AS last_utc,
       count(DISTINCT candle_at::date) AS observed_days
FROM research_market_candles
WHERE timeframe='M15'
GROUP BY symbol,timeframe
ORDER BY symbol;
```

Also review `research_market_data_batches` and
`research_market_data_quality` for every batch. Investigate missing pairs,
missing dates, duplicates, invalid rows, and unexplained gaps. A one-day spread
sample must never be represented as if it were a full-history spread series.
Spread observations from M1 candle closes remain a proxy, not tick-level
intrabar execution costs. Commission, slippage, swap/financing and
account-currency conversion remain unknown unless independently sourced.

Do not enable the research runtime or run the tournament as part of this
download/import procedure. After full coverage and cost quality are reviewed,
a separate explicit authorization is required for a research-only run.

## 5. Research evaluation requirements

The tournament must retain the complete strategy universe (currently 16
baseline strategies plus generated candidates), report BUY and SELL separately,
and break results down by strategy, pair, regime, session and exit profile.
Retain daily wins, losses, gross profit/loss, net pips/R, trade counts and
rejected-candidate counts with explicit reasons. Do not count alternative exit
profiles as independent signals. Promotion remains capped at the top two
evidence-qualified strategies and only the validated pair/direction/regime
cells; negative and unproven cells stay in the lab.
