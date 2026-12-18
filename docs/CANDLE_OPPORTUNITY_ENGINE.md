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


## Tick-feed lifecycle groundwork

The pure `M1ShadowPipeline` module now consumes partial bid/ask spot events,
builds only completed bid-side M1 bars, and passes each completed bar to the
research evaluator. `CTraderStreamSupervisor` adds a transport-independent,
fail-closed connection state machine:

- A feed is not usable until connect, application/account authentication, and
  spot-subscription acknowledgement have all completed.
- Every connection has a generation number; callbacks from an old socket are
  ignored after disconnect, retry, or stop.
- Disconnect resets partial candles, cached quotes, and per-symbol history so
  reconnect cannot trade on stale feed state.
- Reconnect delay grows exponentially and is capped; an optional attempt limit
  leaves the feed DISCONNECTED rather than pretending it is healthy.
- Status explicitly reports `market_data_usable=false` unless STREAMING.
- This supervisor is not itself a socket client and does not start a background
  worker. The persistent cTrader adapter, secure token refresh/persistence,
  health endpoint, and deployment are still outstanding.

The next integration must use the existing confirmed DEMO account path, refresh
rotating OAuth credentials safely, subscribe to the configured FX symbols, and
feed timestamped `ProtoOASpotEvent` values into `M1ShadowPipeline`.
It must remain read-only and shadow-only until feed recovery, timestamp units,
quote freshness, and realistic net-cost performance are verified.


## Persistent DEMO stream implementation

`ctrader_demo_spot_stream.py` now implements the Spotware Python SDK connection
callbacks and the DEMO authentication sequence: application auth, verified
account auth, broker symbol discovery, symbol precision lookup, and spot
subscription. It routes timestamped `ProtoOASpotEvent` bid/ask updates into
`M1ShadowPipeline`. The stream sends protocol heartbeats every eight seconds,
uses the existing capped reconnect supervisor, and obtains a fresh access token
through an injected provider on every new connection.

`ctrader_stream_worker.py` is the standalone process entrypoint. It reads the
existing encrypted OAuth rows, refreshes and stores rotated tokens before expiry,
re-verifies the selected account as DEMO, warms each of the seven major-pair
histories with completed broker M1 bars, then starts the read-only shadow stream.
Shadow decisions are stored idempotently in the `candle_shadow_decisions` Postgres
table (one row per symbol/bar/strategy version) and also written to structured
logs; no orders or position changes are possible from this worker.

Required worker environment:
- `DATABASE_URL`
- `TOKEN_ENCRYPTION_KEY`
- `CTRADER_CLIENT_ID`
- `CTRADER_CLIENT_SECRET`
- `CTRADER_DEMO_ACCOUNT_ID` (the already confirmed DEMO account ID)

Run command: `python ctrader_stream_worker.py`.

**Deployment gate:** this worker is not wired into Render and has not been started.
It should be deployed only as a separate Render Background Worker after reviewing
the additional service/resource cost. The web service, existing five-minute
scheduler, existing trading route, and open position remain unchanged. The worker
is shadow-only even when running.


## DEMO execution handoff

The worker now queues completed M1 decisions outside the cTrader reactor callback.
When both `DEMO_AUTONOMOUS_TRADING_ENABLED=true` and
`ENABLE_CANDLE_DEMO_EXECUTION=true` are explicitly set, BUY/SELL decisions are
re-evaluated against a fresh broker quote, broker contract, account-currency
conversion, current DEMO account state, and reconstructed UTC-day loss history.
The candidate is sized by the existing `demo_risk.py` checks.

Before any network send, the worker persists a unique order intent in
`demo_order_intents`, runs the same execution preflight as the order executor,
then marks the intent SENT. The existing `demo_execution.py` path performs its
own fresh account/quote/daily-risk checks, submits only to cTrader DEMO, and
reconciles the filled position's broker-side stop and target. Ambiguous outcomes
are persisted UNKNOWN and are never retried automatically. Duplicate M1 signal
identities cannot create duplicate orders.

The worker remains disabled for execution by default. Production cutover also
requires the dedicated Render Background Worker to be provisioned with the
existing encrypted OAuth database credentials and the two explicit execution
switches. The current web service's Uvicorn command does not start this worker.
Do not enable the switches on the web service or merge/deploy this branch until
the worker deployment, exit-management loop, and broker-side demo verification
are completed.


## Replacing the legacy entry route

The existing five-minute scheduler still runs the DEMO profit manager first.
Set `CANDLE_ENGINE_PRIMARY=true` on the existing web service only after the
M1 worker is deployed and verified streaming. This makes both
`/ctrader/autonomous-tick` and `/ctrader/scheduled-deep-scan` return after
profit management and prevents the old MTF entry scanner from submitting any
new entries. The existing open positions are not closed or modified by the
cutover switch.

The M1 worker is a separate long-running process. It requires a Render
Background Worker command of `python ctrader_stream_worker.py`, the existing
database/encryption/cTrader credentials, and explicit
`DEMO_AUTONOMOUS_TRADING_ENABLED=true` plus
`ENABLE_CANDLE_DEMO_EXECUTION=true`. These switches must be set only on the
verified DEMO worker. The web service keeps `MODE=DEMO` and
`LIVE_TRADING_ENABLED=false`; live-money execution remains disabled.

The code path for protected exits already exists in the web service's
`/ctrader/profit-manager-tick` / unified scheduler and is preserved by the
cutover. It samples open-position PnL and peak PnL, applies the existing
meaningful-reversal/profit-protection checks, rechecks the broker before close,
and uses a durable one-shot close intent. Keep that scheduler active.

Deployment sequence: provision and verify the worker in shadow mode first;
verify M1 stream health and persistent decision rows; enable guarded DEMO
execution on the worker; verify a single protected DEMO order end-to-end; then
set `CANDLE_ENGINE_PRIMARY=true` on the web service to retire old MTF entries.
Do not reverse this order. The existing GBPUSD position and any other open
positions remain under the existing profit manager and broker protection.
