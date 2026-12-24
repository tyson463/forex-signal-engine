# Consolidated Release Plan and Strategy Recycle Lifecycle

Status: engineering specification; not enabled in production.

## Operating invariants

- DEMO only. `LIVE_TRADING_ENABLED=false` remains enforced.
- Research is read-only: `research_only=true`, `execution_enabled=false`, `orders_submitted=false`.
- Never lower risk limits, validation thresholds, or execution safeguards to increase activity.
- Never delete a strategy because it underperforms. Preserve source, version, observations, trades, metrics, and decision history.
- The 24-hour research period is a review cadence, not an automatic promotion timer.
- A strategy is eligible for DEMO only after independent, time-ordered validation and explicit promotion approval.
- Promote no more than two evidence-qualified strategy candidates in one release; all others remain in the research lab.
- Recycle decisions are strategy-specific and context-aware; they must not reduce the system's global scan coverage or impose a blanket trade-count reduction.

## Three strategy inventories

1. **Active DEMO** — only explicitly promoted, independently validated strategy versions. Each entry records strategy/version, eligible symbols and regimes, promotion evidence, activation time, and review deadline.
2. **Research lab** — the complete hypothesis universe, including new, unvalidated, and currently weak strategies. Research remains read-only.
3. **Special-case lab** — strategies temporarily removed from DEMO eligibility after credible underperformance, execution faults, or regime mismatch. This is a quarantine/requalification state, not deletion or permanent rejection.

A strategy may have different eligibility by symbol and market regime. Avoid a single global rating that hides a strategy's strong and weak contexts.

## Lifecycle

`RESEARCH_LAB -> ACTIVE_DEMO -> SPECIAL_CASE_LAB -> RESEARCH_LAB -> ACTIVE_DEMO`

- Research to DEMO: require independent walk-forward/out-of-sample evidence, enough non-overlapping trades, realistic spread/commission/slippage costs, stable BUY/SELL performance, acceptable drawdown, and no unresolved data-quality warnings. Promotion is explicit and auditable.
- Active DEMO review: evaluate realized broker outcomes and execution quality by strategy version, symbol, side, and regime. Also track slippage, spread, stop-loss integrity, adverse excursion, profit giveback, and portfolio overlap.
- DEMO to special-case: only after a minimum evidence window and a statistically meaningful deterioration, repeated operational/safety fault, or demonstrated context mismatch. Insufficient samples produce `INSUFFICIENT_EVIDENCE`, not a demotion.
- Special-case recovery: preserve all records; create a new evaluation/version when logic changes; re-run the full independent validation process. No direct return to DEMO based on a short winning streak.
- Failed validation: remain in research or special-case; do not delete, silently rename, or promote to fill slots.

## Decision safeguards

- Use net-of-cost outcomes and actual executable quote sides. Reject zero-width/invalid spread samples and surface sample coverage, missing data, candle gaps, and cost-proxy limitations.
- Prevent leakage with time-ordered splits, embargoes, and overlapping-outcome clustering.
- Evaluate BUY and SELL independently, then compare the chosen direction with its opposite on paired observations. Do not reverse a signal automatically from one noisy sample.
- Measure expectancy, profit factor, drawdown, tail loss, win rate, sample size, confidence/uncertainty, regime stability, and execution reliability together. No single metric or in-sample profit is sufficient.
- Keep an explicit `HOLD / INSUFFICIENT_EVIDENCE` outcome. The recycle system must not force promotions or demotions.
- Require an immutable decision record with evidence snapshot, policy version, actor/reason, prior state, next state, and timestamp.
- Recycle logic must never submit, close, or modify orders. Execution and risk gates remain separate.

## Release batches

### Batch 1 — market-data scheduling and scanner reliability
- Release the shared market-data lease after broker history/spread collection, before CPU-only simulations.
- Test lease ownership, crash/retry recovery, no overlapping broker data calls, M1 resumption, and queued research priority.
- Verify M1 persisted scan rows and fresh signal decisions after deployment; HTTP 202 alone is not proof of completion.

### Batch 2 — data integrity, directional evidence, and trade protection
- Validate historical spread percentiles against positive bid/ask samples, broker precision, and coverage; include commissions, slippage, and swap where available.
- Detect and segment candle gaps; never join disconnected market segments as if continuous.
- Audit BUY/SELL selection against paired counterfactual outcomes by symbol and regime.
- Audit stop-loss placement and broker reconciliation; test profit protection and exits against actual DEMO position history.
- Keep existing risk caps and position limits unchanged.

### Batch 3 — strategy recycle lifecycle
- Add durable strategy inventory/state tables and append-only lifecycle event history.
- Add evidence snapshots and policy-versioned eligibility decisions.
- Add read-only dashboards/endpoints for Active DEMO, Research, and Special-case inventories.
- Add explicit promotion/demotion approval workflow and requalification route.
- Add tests for insufficient evidence, deterioration, regime-specific eligibility, recovery, idempotency, and preservation of strategy history.

## Deployment and acceptance

Bundle all completed, related changes into as few releases as practical. Do not bundle unfinished code merely to make a release larger. Before deployment: full test suite, migration tests, static checks, and review of DEMO/live safety invariants. After deployment: health, cTrader DEMO account identity, queue state, lease state, completed M1 scans, order/risk audit, and rollback readiness.

A batch is deployable only when its acceptance checks pass. This document does not itself change production behavior.
