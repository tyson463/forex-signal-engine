# Christmas Eve Forex Signal Engine — Consolidated Engineering Programme

**Status:** design and implementation programme; not authorization to change live-trading permissions, place live orders, promote strategies, or weaken safeguards.

## Purpose

Consolidate the Christmas Eve planning decisions into one coherent programme. Improve the engine's ability to discover, evaluate, evolve, select, execute, and protect strategies using auditable evidence. Preserve trading opportunity flow; do not improve headline performance by silently reducing trade frequency, shrinking volume, deleting strategies, or loosening/altering risk controls.

## Non-negotiable operating constraints

- DEMO only. Keep `live_trading_enabled=false`; no live trading unless the user explicitly authorizes it.
- Preserve broker permissions, account classification, sizing, stop-loss requirements, daily-loss controls, position limits, execution gates, and all other risk safeguards.
- No forced trades, synthetic executions, bypassed gates, or fabricated performance.
- Keep the full strategy set in the research lab. Weak results do not cause global deletion.
- Promote no more than the top two evidence-qualified candidates at a time.
- Promotion is strategy × pair × direction × market-regime specific. A strategy may be promoted only on cells with positive, independently validated evidence. A negative cell stays excluded from that strategy's promotion allowlist but remains available for research.
- Do not use reduced trade count, smaller trade volume, or tighter arbitrary filters as a substitute for improving signal quality.
- M1 execution/scan continuity has priority over research data collection. Research must yield shared market-data capacity fairly and resume from durable checkpoints.
- Research pause/resume control affects research only; it must not stop M1 operation.
- Keep original strategies immutable and version evolved variants separately.

## Programme workstreams

### 1. Strategy discovery, specialist design, and evolution

Build specialist candidates by:
- currency pair;
- BUY versus SELL direction;
- market condition/regime;
- relevant session/volatility/structure context where data supports it.

Preserve each original strategy and create traceable evolved versions. Record parent strategy/version, exact parameter or logic changes, research dataset, code version, and evaluation run. Do not globally discard a strategy because one pair/direction/regime assignment fails. A failed assignment is excluded only for that exact cell; other cells remain eligible for evaluation.

Candidate outcomes must be explicit:
- `RESEARCH_CANDIDATE`
- `VALIDATED_FOR_THIS_CELL`
- `FAILED_VALIDATION_FOR_THIS_CELL`
- `UNVERIFIED`

#### SATAN experimental strategy families

Treat SATAN as the user's name for nuclear-grade experimental strategy research, not as a production strategy designation. Keep these families strictly research-only:
- `satan_displacement_retest`
- `satan_trend_acceleration`
- `satan_failed_break_reclaim`

Compare each family with existing lab strategies using net-of-cost expectancy, profit factor, drawdown, independent validation groups, BUY/SELL stability, regime coverage, and data quality. Preserve all originals and unsuccessful SATAN variants in the lab. Require `research_only=true`, `execution_enabled=false`, and `orders_submitted=false` throughout evaluation. No SATAN strategy is promoted or routed to the broker by this research programme.

### 2. Fair and recoverable research orchestration

- Maintain the daily target of 10 research sessions; do not silently reduce the quota.
- Preserve the 14-hour East Africa operating window, 05:00–19:00 EAT, with the ten scheduled session starts at 05:00, 06:33, 08:07, 09:40, 11:13, 12:47, 14:20, 15:53, 17:27, and 19:00 EAT. Each session reuses the same durable job/checkpoints; a monitor handoff or one-hour pause is not a completed research run.
- Design each session around the agreed approximately one-hour estimate while allowing longer runs, interruptions, and recovery time.
- M1 gets priority for shared market-data access. Research yields the lease when M1 needs it and resumes after M1 completes. Both initial research acquisition and every checkpoint reacquisition must atomically check for queued/running M1 requests; a grace-period sleep alone is not a sufficient priority guarantee.
- Make checkpoints durable and idempotent. A restart must resume from the last verified page/checkpoint, not silently restart or double-count.
- Correct attempt/interruption accounting and stale-job detection. Distinguish a genuinely stalled job from a job that is alive but waiting for a lease.
- Research pause/resume must be independent of M1.
- Track run ID, strategy/version, pair, timeframe, dataset range, page/candle/tick counts, gaps, attempts, interruptions, heartbeat, lease state, completion state, and error details.

### 3. Quote and market-data integrity

Before using tick/spread data for strategy evaluation:
- validate bid/ask pairing, timestamps, ordering, stale and unmatched quotes, crossed quotes, zero spreads, outlier spreads, and price plausibility against corresponding candle ranges;
- record every exclusion count and the reason;
- calculate spread distributions (including median and upper percentiles) only from valid observations;
- require the established minimum of 500 valid paired quotes per pair; do not lower this threshold to make a run pass;
- mark a pair's spread estimate unavailable and block promotion eligibility when data is insufficient or invalid;
- keep raw-source evidence and decoder/scaling diagnostics so a suspicious value is traced to its source rather than assumed to be a broker defect or decoder bug.

A research run is not complete merely because candle pages downloaded. It must pass data-quality gates and clearly report unavailable/incomplete components.

### 4. BUY/SELL direction and market-regime validation

Evaluate directional choices separately rather than assuming a strategy works symmetrically:
- BUY and SELL outcomes independently;
- pair × direction × regime cells;
- out-of-sample and independent holdout periods;
- realistic spread, commission, slippage, and execution assumptions;
- event/dependency clustering so overlapping observations are not misrepresented as independent samples;
- multiple-testing correction when many candidates/cells are examined.

Report sample size, coverage, expectancy, win rate, average win/loss, drawdown, net results after costs, and uncertainty. No direction is promoted because of in-sample accuracy alone.

### 5. Exit and profit-protection research

Compare the planned 1R, 1.5R, and 2R exit approaches using the same underlying event set and fair evaluation. Record:
- gross and net outcome after costs;
- maximum adverse/favourable excursion where available;
- realized R and time in trade;
- stop-loss outcome, target outcome, and any early/protective exit;
- drawdown and profit giveback;
- whether an exit rule improves net expectancy without hiding missed opportunities.

Design and test protective profit handling and reconciliation. Fix the known `profit_exit_intents.target_volume` schema mismatch through a reviewed migration and tests. Do not apply a destructive or production database migration as part of this planning step; first inspect the schema, prepare a safe migration, and validate it on an isolated/test branch.

### 6. Strategy Performance & Rejection Intelligence — newly added

Every strategy must have a daily performance ledger and report. It must show, at minimum:
- executed trades per day;
- wins and winning-trade count;
- gross profit;
- losses and losing-trade count;
- gross loss;
- net P&L after costs;
- win rate and average win/loss;
- results by currency pair;
- BUY and SELL breakdown;
- results by regime where attribution is reliable;
- rejected/blocked intent count;
- exact rejection reason and pipeline stage for every rejected intent.

Keep distinct lifecycle states for signal/intent, rejected or blocked, approved, submitted, broker-accepted, filled/executed, partially filled, cancelled, expired, closed, and reconciled. Do not count an intent or submitted order as an executed trade. Do not count an open trade as a realized win/loss. Attribute realized results to the correct strategy version and pair, and retain daily historical snapshots so performance can be compared over time.

Rejection intelligence must explain:
- which gate rejected the opportunity;
- the exact reason and measured value/threshold where available;
- whether the rejection was a risk/safety protection, data-quality issue, execution constraint, strategy rule, or operational failure;
- whether the opportunity later became executable and what its observed outcome was, when safely measurable without inventing a counterfactual fill.

The goal is to distinguish protective rejections from avoidable missed opportunities. Do not automatically loosen a gate because its rejection count is high.

### 7. Trade-flow and execution reliability

Restore reliable signal-to-broker traceability without bypassing safeguards. Correlate each intent through approval, order submission, broker response, fill, position, exit, and reconciliation. Investigate discrepancies such as an order filled at the broker but marked UNKNOWN internally. Every failure must have an explicit stage and reason. Never fabricate a fill or assume a trade executed from an intent alone.

Monitor M1 continuity, cTrader DEMO connectivity, broker responses, stale data, order/position reconciliation, and stop-loss presence. Any missing required protective stop or uncertain broker state must be surfaced as a safety-critical incident.

### 8. Evidence-based promotion and research retention

- Keep all strategies and their variants in the lab.
- Rank candidates only after data-quality and independent validation gates pass.
- Promote at most two candidates at a time.
- Promotion allowlists are pair/cell-specific, not blanket strategy enablement.
- Exclude negative-performing pair/direction/regime cells from that strategy's promotion allowlist while retaining them in research.
- Re-evaluate after new independent evidence; preserve prior promotion decisions and their evidence snapshots.
- No promotion is implied by a research run finishing or by a high raw win rate.

### 9. Reporting and operator visibility

Provide one coherent research/operations view with:
- current M1 health and DEMO-only state;
- active/recent research runs, progress, lease state, checkpoint age, and completion status;
- data-quality results per pair/timeframe;
- strategy and evolved-version registry;
- specialist cell results (pair × direction × regime);
- daily strategy performance and rejection ledger;
- promotion eligibility and the exact evidence/gates still missing;
- profit-exit/reconciliation health;
- errors, stale states, and required operator actions.

Reports must distinguish verified facts, estimates, unavailable data, and hypotheses. Never label a partial assessment as complete.

## Implementation and release sequence

1. Inventory the existing code, schemas, tests, PRs, and deployed behaviour against this programme. Mark each requirement implemented, partial, missing, or blocked with file/test evidence.
2. Complete/recover the active M15 run and validate quote integrity; preserve M1 priority and the 10-session daily research target.
3. Implement durable research orchestration and diagnostics where gaps are found.
4. Implement strategy/version lineage and specialist-cell evaluation while preserving originals.
5. Implement the daily strategy ledger and rejection reason/event lifecycle, with tests for attribution and non-double-counting.
6. Validate BUY/SELL and 1R/1.5R/2R exit research on independent holdouts with realistic costs.
7. Complete the profit-exit schema/consumer contract audit; add a safe additive migration only if a persisted target-volume snapshot is required, then test reconciliation.
8. Integrate and regression-test the complete programme in a separate branch. Verify DEMO-only and every existing safeguard.
9. Produce a full evidence-based assessment and deployment checklist. Deploy only the approved, tested software changes; do not change live permissions, place live trades, or promote strategies without separate explicit authorization.

## Definition of complete

The programme is not complete until:
- every requirement has an implementation status and evidence;
- M1 remains healthy and DEMO-only;
- research jobs recover correctly and the M15 dataset/quotes pass declared quality gates;
- original strategies remain intact and evolved versions are traceable;
- strategy metrics and rejected-trade reasons reconcile to broker/order/position records;
- directional and exit conclusions are supported by independent, cost-aware validation;
- promotion is limited to at most two evidence-qualified candidates and only positive pair-specific cells;
- profit protection and reconciliation tests pass;
- the full assessment states remaining uncertainties and blockers honestly.

**No profitability guarantee is implied.** This programme is designed to make decisions measurable, auditable, and safer—not to promise profits.
