# DEMO autonomous execution setup

## Safety defaults

- The application runs against cTrader's DEMO host only.
- `LIVE_TRADING_ENABLED=false` must remain false in Render.
- `DEMO_AUTONOMOUS_TRADING_ENABLED` defaults to false. With it false, the scheduler can wake the service but it cannot submit orders.
- Each signal is reserved in the Postgres idempotency ledger before network submission. A `SENT` or `UNKNOWN` intent is never automatically resent.
- A broker fill is accepted only after volume, order identity, position identity, stop loss and take profit are reconciled.
- Partial fills first cancel the unfilled order remainder, then reconcile and emergency-close the partial position. Unprotected fills also trigger emergency closure. If cancellation or closure cannot be confirmed, the ledger records an unresolved state and requires manual reconciliation.
- This is a DEMO validation system, not a proven profitable strategy.

## Required setup after the PRs are merged

1. Deploy the merged code to the existing Render service `forex-signal-engine-v2`. No new Render service is required.
2. Keep `LIVE_TRADING_ENABLED=false`.
3. Keep `DEMO_AUTONOMOUS_TRADING_ENABLED=false` during initial verification.
4. In GitHub repository settings, add an Actions repository secret named `OAUTH_START_KEY`. Its value must exactly match the existing Render `OAUTH_START_KEY`. Never put the key in source code, an issue, or a chat message.
5. Add the Actions repository variable `DEMO_SCHEDULER_ENABLED=true` only after the updated service is deployed and its read-only checks pass. Until then, scheduled runs exit without calling Render.
6. Wait for the scheduled workflow or run **DEMO Trading Scheduler** manually. While the Render flag is false, the endpoint returns `DISABLED` and submits no orders.
6. Verify the deployed read-only endpoints first:
   - `/health`
   - `/ctrader/credentials/status`
   - `/ctrader/account-state?account_id=...`
   - `/ctrader/daily-loss?account_id=...`
   - `/ctrader/contracts?account_id=...&symbol=EURUSD`
   - `/ctrader/conversion-quotes?account_id=...&source_asset_id=...`
   - `/ctrader/candidate?account_id=...&symbol=EURUSD`
7. Only after those return verified DEMO data, the user may explicitly set `DEMO_AUTONOMOUS_TRADING_ENABLED=true` in Render to permit the scheduled DEMO execution route. The existing `OAUTH_START_KEY` is used by the workflow to call the service.
8. To stop autonomous DEMO submissions, immediately set `DEMO_AUTONOMOUS_TRADING_ENABLED=false`. Keep `LIVE_TRADING_ENABLED=false` permanently.

## Scheduler behavior

- GitHub Actions wakes the existing Render service every 15 minutes.
- Each tick scans one configured major FX pair, rotating through the list.
- A tick can return `NO_TRADE`, `DUPLICATE_INTENT_NOT_RESENT`, `PROTECTED`, `REJECTED`, or an unresolved state requiring reconciliation.
- Unknown or unresolved order intents must be reconciled against cTrader before any further manual action. Do not delete ledger rows or retry an unknown client order ID.
- Render Free may sleep between requests; the scheduled request wakes it, but startup and broker latency can still delay a tick.
