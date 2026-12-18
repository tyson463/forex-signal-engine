# Single-candle opportunity strategy (research only)

The Candle Opportunity Engine tests the idea that one sufficiently strong candle
can be an entry signal without waiting for multiple completed candles.

## Current implementation boundary

- Pure, deterministic signal evaluator in `candle_opportunity.py`.
- Evaluates exactly one completed candle and a fresh executable bid/ask quote.
- Includes a causal ATR helper computed from prior completed candles; no future bars are used.
- cTrader read-only historical trendbar retrieval now accepts M1 for the configured major FX pairs.
- Uses the broker-side ask as a BUY reference and bid as a SELL reference.
- Rejects weak bodies, small impulses, overextended candles, stale quotes,
  stale candles, and spreads that are expensive relative to both pips and ATR.
- Emits BUY, SELL, or WAIT with diagnostics.
- It never sizes a position, submits an order, changes an open position, or
  bypasses existing risk controls.

## Why it is not connected to autonomous execution yet

The production candidate pipeline currently builds its execution decision from
completed M15, H1 and H4 features. Its scheduled runner is five-minute cadence.
That is not an intrabar/tick engine and cannot honestly claim to act on every
M1 candle. This module is intentionally isolated until a proper low-timeframe
market-data feed, event-driven evaluation, risk sizing, duplicate-signal
protection, and execution-cost backtests are connected.

## Validation required before promotion

1. Collect broker M1 bars and timestamped bid/ask quotes for every supported FX pair.
2. Evaluate each candle only after its close; never backdate an entry.
3. Model spread, commission, slippage and order latency.
4. Resolve stop/target touches with lower-timeframe or tick data; OHLC alone does
   not reveal which level was reached first.
5. Report net expectancy, win rate, average win/loss, drawdown, trade count and
   results by pair/session, then run walk-forward DEMO shadow evaluation.
6. Promote only if results remain positive after realistic costs and the existing
   DEMO position, daily-loss, and account-risk safeguards remain in force.

A signal from one candle is a faster hypothesis, not a promise that each candle
will be profitable.
