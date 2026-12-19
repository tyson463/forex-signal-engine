# Forex Signal Engine

A research, signal-validation, and autonomous **demo-trading** system. It is not a promise of profitability and must not place live orders by default.

## Non-negotiable safety policy

- Default mode is `DEMO`; live mode is disabled in code and configuration.
- Demo performance never automatically enables live trading.
- Live trading requires separate explicit authorization, separate live credentials, fresh risk-limit confirmation, and independent safety checks.
- No credentials, API tokens, account numbers, or broker secrets belong in source control.
- A missing stop-loss, stale quote, excessive spread, breached daily-loss limit, invalid price geometry, or excessive risk rejects a trade.
- Rejected trades must never be retried by silently weakening controls.
- The cTrader OAuth foundation is implemented: consent URL construction, authorization-code exchange, refresh-token rotation handling, and a fail-closed demo-account guard. The persistent DEMO M1 market-data session and same-socket read paths are implemented but remain disabled by default pending real-broker validation. A low-level DEMO order/close/cancel transport is guarded by `DEMO_AUTONOMOUS_TRADING_ENABLED=false` and requires protected order fields plus callback verification of a durable `SENT` order/profit-exit intent. The app now injects that verifier, but the transport is not yet connected to intrabar entry candidates or a complete execution/reconciliation state machine, so autonomous execution remains disabled.

## Architecture roadmap

1. Market-data adapters (read-only first; source and freshness metadata required).
2. Feature engine (trend, momentum, volatility, session and spread context).
3. Transparent, versioned signal engine.
4. Independent signal challenger.
5. Risk engine and account-level circuit breakers.
6. Signal-plus-risk decision gate.
7. Isolated demo execution adapter.
8. Trade journal and immutable decision snapshots.
9. Cost-aware backtesting with time-ordered splits.
10. Walk-forward and out-of-sample validation.
11. Monitoring, alerts, model versioning and rollback.

## Locked V1 operating profile

- Seven major FX pairs plus XAUUSD (Gold) as a broker-verified DEMO-only pilot.
- Gold uses its broker-returned `lotSize` and `measurementUnits`, the account-currency conversion chain, and a spread-to-ATR ceiling of 0.10; no Gold candidate can be sized if those contract fields are absent.
- Analysis timeframes: H4, H1 and M15.
- Maximum risk per trade: 0.5% of equity.
- Daily loss circuit breaker: 1.5%.
- Maximum simultaneous positions: 2.
- Minimum planned reward-to-risk ratio: 1:2.
- No martingale, averaging down, or unprotected positions.

## Implemented foundation

- Fail-closed configuration: `DEMO` default and `LIVE_TRADING_ENABLED = False`.
- Deterministic pre-trade risk checks for per-trade risk (0.5%), daily loss (1.5%), open positions (2), minimum 1:2 reward-to-risk, stop-loss/take-profit geometry, quote freshness and spread.
- Completed-candle OHLC validation plus EMA(50/200), RSI(14), ATR(14), and recent market-structure features.
- Transparent H4/H1 trend confluence with M15 trend, momentum and structure scoring. Scores classify as REJECT (<60), WATCH (60–69), CANDIDATE (70–79), or STRONG (80+); candidate scores still require independent risk approval.
- The first multi-timeframe strategy is a research hypothesis, not a validated trading edge.
- Combined signal/risk gate: the strategy direction and risk engine must both approve before a setup is considered valid.
- Integrated H4/H1/M15 decision path: confluence must reach the candidate threshold, match the proposed direction, and pass the independent risk engine before a setup is approved. This remains analysis-only and does not execute orders.
- Close-to-close research backtest harness that charges spread, slippage and commission.

## cTrader integration status

- Uses the official cTrader Open API OAuth flow and the dedicated demo endpoint; the account owner must approve the application and grant trading scope.
- OAuth tokens must be provided and stored only in deployment secrets; never commit tokens or client secrets.
- The adapter must verify the returned account is demo (`isLive == false`) before account authorisation or any order request. Account selection requires an explicitly present `isLive` field; missing or ambiguous identity fails closed.
- A persistent read-only M1 cTrader session is implemented behind `CTRADER_M1_STREAM_ENABLED=false` (disabled by default). If explicitly enabled, startup refreshes stored OAuth credentials when needed, authenticates the application, verifies exactly one DEMO account unless a specific account is configured in code, discovers the configured FX watchlist, loads broker price precision, and subscribes to spot events.
- The session uses the official SDK's reconnecting ClientService, checks/rotates the encrypted OAuth token before each connection handshake, and re-authenticates/resubscribes after reconnects. An exclusive process-level connection lease prevents the existing short-lived cTrader workflows from opening competing connections while the stream owns the socket.
- Developing-candle BUY/SELL candidates are stored in `m1_intrabar_observations` with a durable account/symbol/candle/strategy uniqueness key. Completed bid/ask M1 OHLC bars are stored compactly in `m1_intrabar_candles`; the research pipeline measures conservative 1/3/5/10 completed-M1-bar favorable/adverse excursions in `m1_intrabar_outcomes`, starting with the first full candle after entry. The protected `GET /m1/shadow-performance?days=30` endpoint summarizes average excursions and positive final-move rate; this is research data, not a realized trade win rate. All research tables are separate from execution claims, and 30-day retention bounds database growth. Recording a candidate or candle never reserves or submits an order. A separate `m1_intrabar_entry_claims` gate is ready to reserve at most one order per account/symbol/candle across strategy versions; the current shadow scanner does not create those claims. `m1_intrabar_candidate_builder.py` can revalidate a live quote, produce an ATR-protected 2R DEMO sizing preview, and build a protected protobuf request; neither step reserves a claim or submits an order.
- The public `/health` response reports whether the M1 stream is disabled, connecting, streaming, or unhealthy. It never exposes credentials or the account ID.
- While the persistent stream holds the single cTrader DEMO connection, existing short-lived cTrader workflows are deliberately rejected rather than opening competing connections. The protected account-list, symbol-list, spot-price, and historical-candle endpoints now reuse the authenticated stream/cache. M1/M5/M15 shadow scans also use same-socket trendbar requests and cached quotes, and are forced research-only while the stream is active. Execution-read workflows still need migration; account-state, daily-history, conversion, and contract reads now use the persistent request queue and quote cache. Keep `CTRADER_M1_STREAM_ENABLED=false` until the remaining required workflows are migrated and validated.
- The persistent dispatcher now supports request-scoped execution responses and guarded DEMO market/close/cancel messages. Order-error events are treated as ambiguous and poison the session until reconciliation; they never advance FIFO or authorize an automatic retry. The transport also requires `MODE=DEMO`, `LIVE_TRADING_ENABLED=false`, `DEMO_AUTONOMOUS_TRADING_ENABLED=true`, and a durable `SENT` intent. No app route enables this switch, and the full execution/reconciliation/profit-exit workflow is still not ready.
- The cTrader foundation includes OAuth helpers, official-SDK request builders, granted-account listing, and a protected read-only `/ctrader/symbols?account_id=<DEMO_ACCOUNT_ID>` endpoint. That endpoint re-verifies the selected account is explicitly DEMO, authenticates the account, and returns broker symbol IDs for the configured major FX pairs, research crosses, and a separately identified Gold symbol. It does not submit orders. Gold remains in DEMO evaluation only and is rejected if its broker contract metadata is incomplete. Demo order execution remains disabled until price-data freshness, symbol metadata, position reconciliation, and risk checks are implemented and tested.

## Not yet implemented or validated

There is not yet a verified broker session or a real-broker validation of the persistent M1 stream. The stream's lifecycle and authentication sequence are covered by fake-client tests only. Demo order execution, a persistent trade journal, an independent strategy challenger, and verified profitability are not yet complete. The current backtest is an approximation, not a tick-level MT5 simulation. Strategy performance must be assessed on time-ordered unseen data with realistic execution costs before any deployment decision.

## Development

```bash
python -m pip install -r requirements.txt
python -m pytest -q
```

GitHub Actions runs the automated tests on pushes and pull requests. Live trading remains disabled by default and cannot be enabled automatically because demo results look good.
