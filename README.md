# Forex Signal Engine

A research, signal-validation, and autonomous **demo-trading** system. It is not a promise of profitability and must not place live orders by default.

## Non-negotiable safety policy

- Default mode is `DEMO`; live mode is disabled in code and configuration.
- Demo performance never automatically enables live trading.
- Live trading requires a separate, explicit authorization process, separate live credentials, fresh risk-limit confirmation, and independent safety checks.
- No credentials, API tokens, account numbers, or broker secrets belong in source control.
- A missing stop-loss, stale quote, excessive spread, breached daily-loss limit, invalid price geometry, or excessive risk rejects a trade.
- A rejected trade must never be retried by silently weakening its controls.
- The first implementation validates trade intents and includes a transparent EMA/RSI research baseline and a combined signal/risk decision gate; it does not connect to a broker or execute orders. The baseline is unvalidated. A first close-to-close backtest harness charges spread, slippage, and commission, but it is not a substitute for tick/MT5 execution simulation or out-of-sample validation.

## Planned architecture

1. Market data adapters (read-only first; freshness and source metadata required).
2. Feature engine (trend, momentum, volatility, session and spread context).
3. Signal engine (transparent, versioned rules; no opaque confidence claims).
4. Independent signal challenger.
5. Risk engine and account-level circuit breakers.
6. Signal-plus-risk decision gate (implemented; still no execution).\n7. Demo execution adapter (isolated from live execution).
8. Trade journal and immutable decision snapshots.
9. Backtesting with spread, slippage, commission and time-ordered splits.
9. Cost-aware close-to-close research backtesting, followed by walk-forward and out-of-sample validation.
11. Monitoring, alerts, model versioning and rollback.

## Current implementation status

The repository is at foundation stage. The risk-policy module and tests are the first deliverable. No broker integration, market-data feed, strategy edge, or profitability has been validated yet.

## Development

```bash
python -m pip install -r requirements.txt
python -m pytest -q
```

The automated test workflow runs on pushes and pull requests. Build and validate the demo system before considering any live capability.
