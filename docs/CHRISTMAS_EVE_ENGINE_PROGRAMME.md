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

### 2. Conditional Strategy Orchestration & Switching Layer

This is a distinct engine layer, not merely another strategy or a research report. Its job is to decide **which eligible strategy or specialist should handle the current market condition**, when to switch, when to retain the current strategy, and when no strategy is sufficiently supported.

#### Decision inputs evaluated continuously

For each pair and decision cycle, assemble a timestamp-aligned context snapshot containing:
- market regime: trend, range, breakout/transition, compression, or uncertain;
- volatility state and change: low/normal/high or expanding/contracting, using calibrated pair/timeframe baselines;
- market structure: displacement, momentum, pullback/retest, failed breakout/reclaim, range boundaries and trend integrity;
- session/time-of-day context and liquidity conditions where reliable data exists;
- spread, quote freshness, slippage/execution quality and data-quality status;
- BUY and SELL evidence separately;
- each strategy's current validation state and performance for this exact pair × direction × regime × session cell;
- current strategy assignment, recent switch history, open exposure and any strategy-specific cooldown/state.

#### Routing and switching behaviour

1. **Regime/context classifier:** classify the current context and confidence; retain an explicit `UNCERTAIN` state instead of forcing a label.
2. **Eligibility resolver:** retrieve strategies validated for the exact pair × direction × regime cell. Research-only, failed, unverified, stale-evidence or negative cells cannot enter the execution candidate set.
3. **Specialist selector:** compare eligible candidates using independently validated, net-of-cost expectancy, drawdown, reliability, sample sufficiency, current regime fit and execution quality. Do not rank by win rate alone.
4. **Switch controller:** switch the pair's active strategy assignment only when the incoming specialist is eligible and its evidence advantage clears a pre-calibrated switching margin for the required confirmation window. Use hysteresis and a minimum dwell/cooldown to prevent rapid flip-flopping. Calibrate these values from walk-forward research; do not invent fixed thresholds.
5. **Direction resolver:** evaluate BUY and SELL independently. A strategy change must not silently reverse direction; the selected strategy and direction each need their own valid evidence.
6. **Conflict resolver:** if multiple specialists disagree, use the pre-tested arbitration policy. If evidence is tied, stale, contradictory or insufficient, retain a still-valid incumbent where appropriate; otherwise return `NO_QUALIFIED_STRATEGY` rather than manufacture a trade.
7. **Safety/execution gate:** pass the selected signal through all existing risk, broker, spread, freshness, position, stop-loss and daily-loss controls. The orchestration layer cannot override or weaken these controls.
8. **Assignment lifecycle:** support `ACTIVE`, `CANDIDATE`, `COOLDOWN`, `SUSPENDED_FOR_CELL`, and `NO_QUALIFIED_STRATEGY` states. A failure in one cell suspends only that strategy's exact cell, not the entire strategy or other pairs.

#### Required audit trail and measurements

For every decision and every switch, persist:
- timestamp, pair, timeframe, context snapshot, regime and classifier confidence;
- incumbent strategy/version and all considered candidate versions;
- eligibility reasons and evidence metrics for each candidate;
- selected strategy/version and BUY/SELL direction, or explicit no-selection reason;
- switch-from/switch-to, trigger condition, measured switching margin, confirmation count, dwell/cooldown state;
- whether the decision reached signal, intent, risk gate, submission and broker execution;
- subsequent realized outcome attributed to the strategy assignment that generated it.

Expose daily counts for strategy activations, switches in/out, time active, signals, executed trades, rejected opportunities and net results. This must join the strategy daily performance/rejection report so we can answer: **which strategy was active, why it was selected, what condition caused a switch, how often it traded, and whether that assignment made or lost money.**

#### Research and release rules

- Replay the switching layer chronologically on unseen/walk-forward data; compare it against each fixed-strategy baseline and a no-switch baseline using identical opportunities and costs.
- Measure switch frequency, false switches, delayed switches, time spent with no qualified strategy, missed opportunities, trade count, net expectancy and drawdown.
- Test regime-boundary noise, missing/stale data, conflicting specialists, rapid alternation and restart/recovery.
- The layer is initially shadow/research-only. It cannot route orders until independently validated, reviewed and explicitly approved for DEMO rollout. No live authorization is implied.

#### Initial shadow implementation status (PR #177)

A standalone conditional assignment evaluator has been added in `conditional_strategy_orchestrator.py` with focused tests. It is deliberately disconnected from broker execution. It requires caller-supplied, independently validated exact-cell evidence and an explicitly walk-forward-verified configuration; it proposes or retains assignments only in shadow mode. It is not yet integrated with the specialist-validation pipeline, durable assignment state, switch-event persistence, or M1. No thresholds are considered production-calibrated until the walk-forward replay produces and records them. This component must pass CI, be adapted to the actual validation output, and be replayed against fixed-strategy and no-switch baselines before any DEMO routing is considered.

### 3. Fair and recoverable research orchestration

- Maintain the daily target of 10 research sessions; do not silently reduce the quota.
- Preserve the 14-hour East Africa operating window, 05:00–19:00 EAT, with the ten scheduled session starts at 05:00, 06:33, 08:07, 09:40, 11:13, 12:47, 14:20, 15:53, 17:27, and 19:00 EAT. Each session reuses the same durable job/checkpoints; a monitor handoff or one-hour pause is not a completed research run.
- Design each session around the agreed approximately one-hour estimate while allowing longer runs, interruptions, and recovery time.
- M1 gets priority for shared market-data access. Research yields the lease when M1 needs it and resumes after M1 completes. Both initial research acquisition and every checkpoint reacquisition must atomically check for queued/running M1 requests; a grace-period sleep alone is not a sufficient priority guarantee.
- Make checkpoints durable and idempotent. A restart must resume from the last verified page/checkpoint, not silently restart or double-count.
- Correct attempt/interruption accounting and stale-job detection. Distinguish a genuinely stalled job from a job that is alive but waiting for a lease.
- Research pause/resume must be independent of M1.
- Track run ID, strategy/version, pair, timeframe, dataset range, page/candle/tick counts, gaps, attempts, interruptions, heartbeat, lease state, completion state, and error details.

### 3A. Ten-session accounting — required, not yet implemented

The ten daily cron starts are a schedule, not proof that ten research work sessions occurred. Persist one idempotent record per scheduled workflow run with the East Africa local date, session number (1–10), GitHub workflow run ID/attempt, scheduled cron, linked research job, start/end times, actual worker work interval, elapsed work seconds, checkpoint/progress deltas, and terminal outcome.

Distinguish these outcomes explicitly:
- `WORK_COMPLETED`: the worker completed the intended session work slice or completed the research job;
- `WORK_PAUSED_AT_BUDGET`: a real work slice ran and yielded at its safe one-hour budget;
- `WORK_INTERRUPTED`: the worker was interrupted and did not complete its planned slice;
- `MONITOR_ONLY`: the workflow found an already-running job and only observed it; this does not count as a completed work session;
- `RESUME_QUEUED`: a paused job was queued for a new work slice; it counts only after the worker actually starts and records work;
- `FAILED`: the session failed before completing useful work.

Make retries idempotent by workflow run ID plus run attempt. Provide a daily EAT report with scheduled starts, actual work sessions started/completed, total active work time, interruptions, monitor-only handoffs, checkpoint deltas, and quota remaining. Do not count a workflow monitor, API 202 response, queued job, or repeated poll as a completed research session. The daily quota remains ten actual work sessions; never lower it to make a dashboard green.

### 4. Quote and market-data integrity

Before using tick/spread data for strategy evaluation:
- validate bid/ask pairing, timestamps, ordering, stale and unmatched quotes, crossed quotes, zero spreads, outlier spreads, and price plausibility against corresponding candle ranges;
- record every exclusion count and the reason;
- calculate spread distributions (including median and upper percentiles) only from valid observations;
- require the established minimum of 500 valid paired quotes per pair; do not lower this threshold to make a run pass;
- mark a pair's spread estimate unavailable and block promotion eligibility when data is insufficient or invalid;
- keep raw-source evidence and decoder/scaling diagnostics so a suspicious value is traced to its source rather than assumed to be a broker defect or decoder bug.

A research run is not complete merely because candle pages downloaded. It must pass data-quality gates and clearly report unavailable/incomplete components.

### 5. BUY/SELL direction and market-regime validation

Evaluate directional choices separately rather than assuming a strategy works symmetrically:
- BUY and SELL outcomes independently;
- pair × direction × regime cells;
- out-of-sample and independent holdout periods;
- realistic spread, commission, slippage, and execution assumptions;
- event/dependency clustering so overlapping observations are not misrepresented as independent samples;
- multiple-testing correction when many candidates/cells are examined.

Report sample size, coverage, expectancy, win rate, average win/loss, drawdown, net results after costs, and uncertainty. No direction is promoted because of in-sample accuracy alone.

### 6. Exit and profit-protection research

Compare the planned 1R, 1.5R, and 2R exit approaches using the same underlying event set and fair evaluation. Record:
- gross and net outcome after costs;
- maximum adverse/favourable excursion where available;
- realized R and time in trade;
- stop-loss outcome, target outcome, and any early/protective exit;
- drawdown and profit giveback;
- whether an exit rule improves net expectancy without hiding missed opportunities.

Design and test protective profit handling and reconciliation. Fix the known `profit_exit_intents.target_volume` schema mismatch through a reviewed migration and tests. Do not apply a destructive or production database migration as part of this planning step; first inspect the schema, prepare a safe migration, and validate it on an isolated/test branch.

### 7. Strategy Performance & Rejection Intelligence — newly added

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

### 8. Trade-flow and execution reliability

Restore reliable signal-to-broker traceability without bypassing safeguards. Correlate each intent through approval, order submission, broker response, fill, position, exit, and reconciliation. Investigate discrepancies such as an order filled at the broker but marked UNKNOWN internally. Every failure must have an explicit stage and reason. Never fabricate a fill or assume a trade executed from an intent alone.

Monitor M1 continuity, cTrader DEMO connectivity, broker responses, stale data, order/position reconciliation, and stop-loss presence. Any missing required protective stop or uncertain broker state must be surfaced as a safety-critical incident.

### 9. Evidence-based promotion and research retention

- Keep all strategies and their variants in the lab.
- Rank candidates only after data-quality and independent validation gates pass.
- Promote at most two candidates at a time.
- Promotion allowlists are pair/cell-specific, not blanket strategy enablement.
- Exclude negative-performing pair/direction/regime cells from that strategy's promotion allowlist while retaining them in research.
- Re-evaluate after new independent evidence; preserve prior promotion decisions and their evidence snapshots.
- No promotion is implied by a research run finishing or by a high raw win rate.

### 10. Reporting and operator visibility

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


### Shadow switching replay implementation status

PR #177 now contains a standalone chronological replay harness alongside the pure shadow assignment controller. It compares the switching policy with a first-assignment no-switch baseline and per-strategy fixed baselines on the same opportunity records, reports paired net-R deltas, and keeps missing outcomes distinct from zero. CI has passed for the controller, adapter, replay tests, container build and health-startup smoke test. This does not complete the orchestration work: the caller still needs durable assignment/switch-event storage, a production adapter for real validated cell evidence, and independent walk-forward replay using real quote/cost-adjusted outcomes. No execution routing is enabled.


#### M1 priority queue behaviour

The draft implementation now checks M1 queued/running requests and active market-data leases before the research worker claims a job, as well as before initial and checkpoint lease acquisition. If M1 has priority, research yields at its safe checkpoint and returns to the durable queue; it does not wait for a long blocking lease timeout or repeatedly claim/requeue while M1 is active. Research resumes when the M1 queue and lease clear. This remains undeployed until PR review and explicit approval.


### Scheduled research-session accounting — draft implementation

The draft branch now adds an additive `research_tournament_sessions` ledger keyed idempotently by GitHub workflow run ID and attempt. The scheduled workflow registers its cron identity and attempt metadata with the API before service-health and runtime-switch checks; manual dispatches do not consume the scheduled quota. A reachable API can therefore record zero-work opportunities when health validation fails or research is paused. The API records the EAT date/session number, linked research job, lifecycle status and measured worker seconds. It distinguishes accepted work, running work, budget pauses, M1-yield/resume handoffs, monitor-only starts, interruptions and failures.

The protected `GET /research/sessions/daily` report exposes the ten-session quota and per-session records. Only sessions with measured worker seconds count toward the quota; monitor-only starts and queued handoffs with no worker time do not. Worker finalization accumulates actual elapsed time, and stale-worker recovery closes orphaned intervals before a resumable session is claimed again. Tests cover monitor-only classification, quota counting and interruption recovery.

This is still draft code. It has not been deployed, migrated in production, or verified against a live scheduled workflow. CI must pass before the session-accounting implementation can be considered validated. The existing 10 daily cron schedule and 05:00–19:00 EAT window are unchanged.


### Durable shadow assignment audit

The exact-cell strategy-switch controller now has a draft persistence path. It stores the current shadow assignment and pending challenger/confirmation state for each symbol × direction × regime × session × exit-profile cell, appends every evaluation to a switch-event history, and exposes a protected read-only query for the assignment and recent events. This state is diagnostic only: it does not route M1 signals, authorize orders, change position management, or connect to broker execution. It remains subject to independent walk-forward replay and CI validation.


### Authoritative specialist-evidence source

Shadow strategy evaluation must use a completed, read-only research tournament job as its evidence source. The API loads the persisted specialist holdout report server-side; caller-supplied candidate rows and validation hashes are not trusted. Candidate identity is exact to strategy version, pair, BUY/SELL, regime, session and exit profile. Holdout profit factor and chronological drawdown must be present and are joined to the same complete result-artifact hash. Missing timestamps, incomplete risk metrics, unverified cells or unfinished jobs cannot qualify. The current assignment and pending switching state are persisted separately from append-only decision events.

This remains a shadow-only research mechanism. It does not route M1 signals or place/manage trades. Independent chronological switching replay and evidence sufficiency remain required before any integration or promotion.


### Multi-specialist conditional switching and independent replay

Do not collapse a context cell to one winning specialist during discovery. Retain every evidence-qualified strategy/version in the research lab for that exact cell so the conditional orchestration layer can compare challengers. The orchestrator alone determines assignment and switching under the context-specific regime, session, direction and exit profile.

The evaluation sequence is three-way and chronological within each contiguous market-data segment: 60% training, 20% untouched specialist validation, then a later 20% independent switching-policy replay holdout. Purge shared overlapping-market clusters across all three partitions and exclude trades whose outcome horizon crosses a split. Only specialists validated on the middle partition may be considered by the final replay. Compare conditional switching with fixed-specialist and first-assignment/no-switch baselines; preserve missing outcomes as missing. Keep replay research-only until it has sufficient independent, cost-complete evidence.


### Broker-side position protection and daily loss stop

Every engine-owned open position must retain a broker-confirmed stop-loss. If a fresh account snapshot shows one position without a valid stop-loss, the manager must close that position rather than wait for a profit target or momentum exit; a second position may remain only when its stop-loss and take-profit are both verified. If multiple engine-owned positions lack stop-loss protection, block new entries and surface an intervention-required state rather than silently rotate or add exposure. A close must be rechecked against a fresh broker snapshot, reserved as a durable one-shot intent, and reconciled; ambiguous outcomes are never automatically resent.

The daily loss cap remains 1.50% of the Nairobi calendar-day starting balance. The risk calculation must use broker-reconciled realized PnL, current unrealized PnL and supported cashflows, and must fail closed if history or balance reconciliation is incomplete. Reaching the cap blocks new entries for the rest of that Nairobi day; the day window resets at Nairobi midnight. The daily-loss gate does not silently change position size or trade frequency and does not replace broker-side stop-loss protection for positions already open.

This remains DEMO-only. No production deployment, database migration, strategy promotion or LIVE trading authorization is implied by this programme.

### Exact broker protection validation

Stop-loss and take-profit prices must be broker-confirmed, finite numeric values strictly greater than zero. Null, zero, negative, malformed, NaN and infinity are invalid. Apply the same rule to the position retained after a protective close and repeat the check on a fresh broker snapshot immediately before submitting a close. A position with missing or invalid stop-loss is not considered protected merely because another field is populated.

### Directional disagreement accounting

Daily strategy performance must include the executed BUY/SELL side alongside the independent directional assessment's preferred side. Count agreement, disagreement and unavailable/neutral assessment separately, and report an agreement rate by strategy version, pair, executed side and regime. Keep this as diagnostic evidence only: a disagreement does not prove the alternate side would have won, and a raw score or research-only preference must not reverse or veto live execution. Validate any future direction-selection change on paired same-opportunity outcomes, by pair and regime, with costs and independent holdout evidence. Preserve the full opportunity/strategy research universe and do not reduce overall trade frequency as a shortcut.

### Per-session checkpoint delta accounting

Each scheduled session must persist a starting checkpoint snapshot when a worker actually claims it and an ending snapshot when the work slice ends. Store actual worker seconds separately from queue wait and monitoring time. Record terminal status (completed, budget-paused, interrupted, resume-queued, or failed), job/run identifiers and checkpoint deltas for history candles, bid ticks and ask ticks. A workflow trigger, API acceptance, monitor-only poll, or queued handoff is not completed work. The daily report must expose per-session start/end snapshots and deltas, plus the total number of sessions that accrued actual worker time. Repeated workflow attempts must remain idempotent and must not double-count worker seconds.