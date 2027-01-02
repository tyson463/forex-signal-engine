# End-to-end research track contract

This document describes the evidence gates that must pass before the research tournament is allowed to run.

## 1. Historical candle coverage

- The existing cTrader DEMO account is used only for read-only historical candles.
- The research universe is the full configured 11-pair set.
- Candle checkpoints are stored per symbol and reused on job resume.
- A research job must not silently drop a pair because its candle or spread data is incomplete.

## 2. Historical paired BID/ASK spread coverage

- Production spread collection uses Dukascopy historical tick rows, which contain a timestamp, bid price and ask price on the same observation.
- The downloader is pinned to dukascopy-node@1.52.0. It starts with one day ending at the latest candle timestamp and expands to 3, 5 or 10 days only if the pair has fewer than 500 valid paired observations; cached hours are reused during expansion.
- Every row is filtered to the requested time range, positive/non-crossed BID/ASK, a positive spread, a maximum 100-pip spread guard, and a tighter 0.90x–1.10x candle-price envelope.
- Each pair must contribute at least 500 valid paired BID/ASK observations.
- All 11 pairs must pass. Partial-universe strategy simulation is prohibited.
- Each pair's report records provider/version, requested time range, SHA-256 of the downloaded CSV, accepted/rejected counts, paired sample count, UTC-hour spread profile, and empirical p50/p90/p95.
- The old cTrader DEMO tick collector remains available for diagnostics. Its rejected 0.001/0.002 placeholder values are not reinterpreted or allowed through by weakening price or quote-age guards.
- The Dukascopy CLI cache is stored at /tmp/dukascopy-cache so completed hourly downloads can be reused across retries while the container persists. Completed per-symbol spread results are durably checkpointed in Neon.

## 3. Strategy tournament and validation

Only after all 11 spread gates pass may the job run the full configured strategy universe. The persisted result must retain:

- Full ecosystem and global portfolio risk reports.
- Tournament and directional tournament results.
- Daily performance and rejection counts/reasons.
- Independence-group diagnostics.
- Specialist discovery, rankings, rolling out-of-sample results, promotion gate and validation.
- Conditional strategy-switching replay.
- Supervised dataset summary and model evaluation.
- Spread sensitivity and directional spread sensitivity.

A stage marked COMPUTED means the calculation ran and its report was persisted; it does not mean a strategy passed statistical qualification or should be promoted.

## 4. Cost and execution limits

- The current cost basis is an empirical historical spread proxy (per-pair p90, with UTC-hour p90 where there are at least 20 observations).
- Commission, slippage and financing/swap are not yet verified in this research track. Therefore all-in cost qualification remains NOT_VALIDATED; this report cannot establish all-in profitability.
- Research is read-only. orders_submitted=false, execution_enabled=false, and live_trading_enabled=false remain mandatory.
- A failed provider request must preserve the same job ID and checkpoints. It must not create a replacement research job or weaken a data-quality gate.
