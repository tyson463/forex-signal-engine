# Christmas Eve programme — implementation and live-state audit

**Audit date:** 2026-12-25 UTC  
**Repository:** `tyson463/forex-signal-engine`  
**Audit scope:** read-only inspection of GitHub main, active Neon project schema/data, and Render service logs. No production database writes, trading changes, or strategy promotions were made.

## 1. Existing work to build on

### Pair/context specialist discovery is already merged

PR [#148](https://github.com/tyson463/forex-signal-engine/pull/148) was merged on 2026-12-23. Its design covers:
- strategy family and preserved version × symbol × direction × regime × UTC session × exit profile;
- independent original/experimental versions;
- 1R, 1.5R, 2R exits on identical entry signals;
- overlapping-market-event independence clusters;
- Bonferroni-adjusted confidence bounds;
- purged, untouched final 30% holdout after fitting on the first 70%;
- cell-specific failure/exclusion, not global strategy deletion;
- explicit WAIT when evidence is insufficient;
- no broker integration, execution routing, lifecycle promotion, or live changes.

Do not rebuild this feature. Audit its implementation and connect it to the new reporting layer.

## 1A. SATAN experimental strategy families

The three research-only families `satan_displacement_retest`, `satan_trend_acceleration`, and `satan_failed_break_reclaim` are already present in `candidate_generator.py`, independently versioned as `candidate-generator-version:family:0.1`, and covered by tests asserting `research_only=true`, `execution_enabled=false`, and `orders_submitted=false`. No matching SATAN names were found in the inspected `strategy_observations` or `strategy_lifecycle_inventory` tables at audit time, so persisted evaluation outcomes and promotion records are not yet evidenced there. Preserve these families in the lab; no broker routing or promotion.

## 1B. Conditional Strategy Orchestration & Switching Layer — explicit gap

The consolidated programme now specifies a dedicated conditional strategy orchestrator. **This layer is not yet implemented in the runtime.** Existing specialist discovery, pair/direction/regime evaluation and promotion allowlists are building blocks, but they do not by themselves provide a live decision controller that switches strategy assignments as conditions change.

Required implementation stages:
1. Build timestamp-aligned regime/context snapshots and confidence, including an `UNCERTAIN` outcome.
2. Resolve eligibility strictly by strategy version × pair × BUY/SELL × regime (and session where evidence supports it).
3. Select among eligible specialists using independent net-of-cost evidence, sample sufficiency, drawdown and current context fit.
4. Add a hysteretic switch controller with walk-forward-calibrated confirmation, switching margin and minimum dwell/cooldown; do not hardcode arbitrary thresholds.
5. Record incumbent, candidates, reasons, trigger conditions, switch events, assignment lifecycle and downstream trade outcomes.
6. Replay the router against fixed-strategy and no-switch baselines before any DEMO routing.

Until these stages are implemented, tested and explicitly approved for DEMO rollout, the existing execution path remains unchanged. The orchestrator must never override risk gates, force a trade, reduce trade flow by arbitrary filtering, or route research-only/unverified/negative cells.

### 1C. Shadow controller implementation started on PR #177

A first pure-Python controller now exists in `conditional_strategy_orchestrator.py`, with focused tests in `tests/test_conditional_strategy_orchestrator.py`. It evaluates only exact symbol × BUY/SELL × regime × session × exit-profile cells and rejects candidates that are not independently validated, are tied to a different validation-data hash, have stale/future evidence, inadequate sample size, non-positive adjusted lower bound/expectancy, profit factor at or below 1, or excessive drawdown.

The controller requires an explicitly walk-forward-verified calibration configuration. It implements challenger margin, repeated confirmation, minimum incumbent dwell, uncertain-regime/data-quality refusal, and a strict shadow-only result contract (`execution_enabled=false`, `orders_submitted=false`, `live_trading_enabled=false`). It has no broker or order dependencies.

**This is a first isolated decision component, not a completed runtime feature.** It is not yet wired to the specialist-validation pipeline, does not persist assignment/switch state, has no production-calibrated thresholds or current validation-data hash, and is not called by the M1 execution path. The adapter, durable audit event store, chronological replay against fixed/no-switch baselines, and explicit DEMO approval remain mandatory before any execution integration. No strategy routing or trade-flow change has been made.

## 2. Active M15 research run

Job `7bd78cfdb238479cb4f44a99b9aab733` originally paused at its one-hour work-slice boundary, then was re-queued from its durable checkpoints. Latest check: **running**, progress `history_page:AUDUSD:11`, requested pages 12, attempts 1, interruptions 0, fresh heartbeat. It has yielded the shared lease to active M1 work and waits for M1 to finish before continuing. Durable candle checkpoints are present for all seven major pairs.

Saved candle counts:
| Pair | Candles saved |
|---|---:|
| AUDUSD | 5,499 |
| EURUSD | 4,499 |
| GBPUSD | 4,999 |
| NZDUSD | 4,999 |
| USDCAD | 4,999 |
| USDCHF | 4,499 |
| USDJPY | 4,499 |
| **Total** | **33,993** |

These are partial checkpoints. They do not constitute a completed M15 report or promotion evidence.

### Why it paused

The current source defines `RESEARCH_RUN_BUDGET_SECONDS = 60 * 60`. At a safe checkpoint the worker raises `research_run_budget_reached` after one hour and persists the job as `paused`. The `/research/tournament` endpoint is designed to requeue and reuse an existing paused job, preserving the checkpoint. The durable research runtime switch is currently enabled.

The job was re-queued from its existing durable checkpoints during this work. Latest DB check shows `starting`, attempt 1, fresh heartbeat, and no market-data lease yet because M1 request 1016 still owns the shared lease (with another M1 request queued). The job subsequently transitioned to `running` and acquired the shared lease. A newer M1 request was still queued at that point. Code inspection found that the existing 20-second grace period did not make research reacquisition conditional on queued/running M1 requests, so an M1 worker delayed by the profit-manager lock could miss the handoff window. PR #177 now makes both initial and checkpoint research lease acquisition yield whenever an M1 request is queued/running, and allows M1 to take the lease ahead of a starting research job. This is not deployed yet; monitor the current run's next checkpoint and do not interrupt it.

### Spread checkpoints are not usable yet

Only AUDUSD and EURUSD have saved spread checkpoints, both marked incomplete. The saved AUDUSD checkpoint contains many bid/ask values around `0.00001` while the M15 candle prices are around `0.69`. These are plainly implausible for AUDUSD and must not enter a spread estimate or strategy evaluation.

PR #176's historical-spread outlier filter has been merged and deployed, but the existing checkpoint must be reloaded through the deployed filtering logic and its resulting valid paired-quote counts inspected. Do not mark the run complete merely because candle checkpoints exist. Retain the 500-valid-paired-quote minimum and all quote-quality exclusions.

### Source/runtime contract mismatch to verify

The current GitHub main `app.py` source's `/research/tournament` endpoint declared `pages` in the range 1–8, while the scheduled GitHub Actions workflow requests `pages=12` and the persisted active job stores `pages=12`. This would cause the scheduled POST to fail validation before it could resume the paused job. PR #177 now raises the endpoint's validated maximum/default to 12 and adds an OpenAPI contract test. This fix is not deployed until the PR is reviewed, merged, and the service is deployed.

## 3. Daily strategy performance and rejection reporting gap

The active database contains:
- `strategy_observations`: 47 resolved research observations, across 3 strategy names and 4 symbols. These are research outcomes, not executed broker trades.
- `directional_outcome_observations`: 14,234 resolved directional observations across 3 strategy versions. These are forward outcome observations, not broker fills.
- `demo_order_intents`: 78 persisted intents: 54 CLOSED, 20 ABORTED, 4 REJECTED.

Across the 54 currently recorded CLOSED intents:
- 54 have a realized-PnL field;
- 11 have positive realized P&L;
- 41 have negative realized P&L;
- 2 are zero-P&L;
- recorded net realized P&L sums to -68.15 in account currency across this retained ledger sample.

This is a historical ledger-wide sample, not a current-day performance figure or a validated estimate of future results.

Gross/net reconciliation from those same 54 broker-confirmed closes:
- gross winning P&L: 21.50 account currency;
- gross losing P&L: 89.67 account currency;
- commission: 0.00; swap: +0.02; conversion fee: 0.00;
- broker net realized P&L: -68.15 account currency.

By strategy version, the ledger sample is also negative overall:
- `single-candle-impulse-0.1`: 25 closes, 6 wins, 18 losses, 1 breakeven, net -30.47;
- `single-candle-direction-consensus-0.2`: 23 closes, 4 wins, 18 losses, 1 breakeven, net -37.00;
- 6 closes have unknown strategy attribution, net -0.68.

A few pair/direction cells are slightly positive but have only one or two closes; that is not enough independent evidence for promotion. Do not remove strategies or promote based on this ledger sample. Continue cell-level research and independent validation.


The order-intent JSON contains some strategy version, pair, side, P&L, and rejection/abort details. It is not yet a normalized, complete strategy-performance ledger:
- 20 ABORTED intents include 10 with no `reason` value;
- 3 ABORTED intents record the error `cannot access local variable 'from_ms' where it is not associated with a value`;
- other abort reasons include stale executable quotes, conversion quote timeout, and price repricing limits;
- the 4 REJECTED intents need a reason-completeness audit;
- research outcome observations must never be counted as executed trades.

Initial implementation now exists on draft PR #177: a protected read-only `/strategy/performance/daily` endpoint and report module that separates entry-day confirmed executions from close-day broker-reconciled P&L, groups by strategy version × pair × side × regime, separates pre-cost gross profit/loss from commission, swap, conversion fees, and broker net realized P&L, and preserves REJECTED versus ABORTED reasons. Its tests, container build, and container health-startup smoke test have all passed in GitHub Actions. This is not deployed and does not yet add a normalized immutable rejection-event table.\n\nImplementation requirement: add explicit lifecycle/rejection events and a daily aggregate/report keyed by strategy version × pair × BUY/SELL × regime where attribution exists. Each rejected/aborted event must include a stage, stable reason code, human-readable reason, measured value/threshold where available, and whether an order was ever submitted. The daily report must count only broker-confirmed fills as executed trades and only broker-reconciled closed positions as realized wins/losses. Missing attribution must be reported as unknown, never guessed.

## 4. Stop-loss / take-profit protection incident evidence

The order ledger contains 14 records with `protection_failure_reason=missing_or_invalid_stop_loss_or_take_profit`. These records must be investigated individually against broker-confirmed order/position/deal history. They must not be treated as ordinary strategy losses or silently hidden in the aggregate. The current ledger marks them as closed, but the audit should verify the risk-exit confirmation and complete realized-PnL reconciliation for each one.

No execution gate or protection rule was weakened during this audit.

## 5. Profit-exit schema mismatch

The active `profit_exit_intents` table currently has:
- `account_id`;
- `position_id`;
- `keep_position_id`;
- `state`;
- `created_at`;
- `result`.

It does **not** have `target_volume`. However, current GitHub main code obtains the fresh broker position's `volume_protocol_units` and passes it directly as the `target_volume` argument to the broker close function; the SQL intent table currently stores position/keeper/state/result only and no current SQL statement reads or writes a `target_volume` column. Therefore, the missing column is not yet a proven runtime defect. Decide whether a durable target-volume snapshot is required for audit/reconciliation; only then prepare an additive, idempotent migration and tests on an isolated Neon branch. Do not apply a production schema mutation as part of this audit.

## 6. M1 and deployment health observed

Render reports the latest image deployment as live. Logs after that deployment show:
- application startup completed;
- cTrader DEMO application authentication accepted;
- one classified account returned with permission scope 1;
- repeated M1 shadow-scan requests accepted;
- autonomous tick endpoint returned HTTP 200.

This confirms service startup and DEMO connectivity/scan dispatch, not that every scan produced a signal or that a trade was profitable. Preserve M1 priority while research resumes.

## 7. Required implementation order

1. Verify deployed image revision and reconcile the research endpoint's page contract.
2. Requeue/resume the existing M15 job from its durable candle and spread checkpoints; verify the deployed spread filter actually cleans the old tick arrays before use.
3. Complete the M15 history and spread collection; produce per-pair quote quality and coverage reports. Keep the run ineligible where quote evidence is insufficient.
4. Trace the three 2026-12-21 `from_ms` aborts to their historical source revision; verify the current initialized code path with regression coverage rather than blindly changing the current implementation.
5. Investigate all 14 protection-failure records against broker evidence and test the profit manager's protection/reconciliation path.
6. Design and implement normalized rejection-event and executed-trade attribution, plus daily strategy P&L/rejection reporting.
7. Reconcile the `profit_exit_intents.target_volume` schema/code contract through an isolated migration and tests.
8. Connect the existing specialist-discovery output to daily and cell-level reporting; validate BUY/SELL, regime, session and exit candidates on independent holdouts with realistic costs.
9. Run full regression tests and prepare a single complete assessment/release package.

## 8. Release gates

- No live trading; `live_trading_enabled=false`.
- No strategy deletion; all originals and non-promoted candidates remain in the lab.
- At most two evidence-qualified candidates can be promoted, and only on positive validated pair/cells.
- No promotions or production strategy activation from this documentation/audit branch.
- No reduction in trade count or volume as a shortcut to improve reported performance.
- No weakening of broker/risk/protection controls.
- No production DB migration without a reviewed migration tested on an isolated branch and explicit approval.
- No research run marked complete until candle coverage, quote integrity, simulation, and validation artifacts are all present.



## 9. Follow-up: shadow switching controller work on PR #177

The standalone pure-Python controller and focused tests have now been added in conditional_strategy_orchestrator.py and tests/test_conditional_strategy_orchestrator.py. A normalize_validated_specialist adapter joins a VALIDATED_FOR_THIS_CELL holdout result with matching out-of-sample profit-factor and drawdown evidence, checking exact strategy/version/cell identity and validation-data hash. The controller requires walk-forward-verified calibration inputs, rejects stale/negative/insufficient evidence, applies challenger margin, confirmation and dwell rules, and emits shadow-only decisions.

This is not an execution integration. It is not called by M1 or the broker path; no durable assignment/switch state or immutable switch-event store exists; calibration values and validation-data hash are not yet produced by a verified replay; and the controller has not been compared with fixed-strategy/no-switch baselines. The latest CI result must be checked before this component is considered tested. No runtime routing, broker order, risk setting, production database, or deployment was changed.


## 10. Live-state refresh — 2026-12-25 01:36 UTC

Read-only checks against the active Neon project and Render logs show:

- Research runtime control remains enabled.
- M15 job 7bd78cfdb238479cb4f44a99b9aab733 is running, 12 pages requested per pair, attempt 1, interruptions 0, progress history_page:GBPUSD:11, heartbeat 01:35:44 UTC.
- Durable M15 candle checkpoints currently contain 35,993 candles across seven pairs and 72 fetched pages. Per-pair counts: AUDUSD 5,499; EURUSD 4,499; GBPUSD 5,499; NZDUSD 5,499; USDCAD 5,499; USDCHF 4,499; USDJPY 4,999. Saved OHLC quality counters are zero for invalid OHLC, incomplete candles, invalid timestamps, duplicates and timestamp-alignment violations. This remains partial history, not a completed 12-page dataset or final research assessment.
- Spread checkpoints exist only for AUDUSD and EURUSD and remain incomplete. A read-only summary of the saved tick arrays found 53,698 timestamp-matched AUDUSD pairs but only 5 in-range, non-crossed, positive-spread pairs; EURUSD had 40,306 timestamp-matched pairs but only 3 in-range, non-crossed, positive-spread pairs. The remaining arrays are dominated by out-of-range and zero/crossed observations. The apparent p90 of 1.1 pips from these tiny samples is invalid for cost estimation. Both pairs remain below the unchanged 500-valid-paired-quote minimum; no spread estimate or strategy promotion is allowed from these checkpoints.
- Main-branch quote-history code includes a broad candle-relative price guard and filters legacy saved checkpoint ticks before pairing. Existing tests explicitly verify legacy checkpoint sanitization and removal of impossible 0.00001 prices. When the M15 job resumes quote collection, verify that the cleaned checkpoint is persisted after the next page and that valid paired counts rise from the tiny counts above. Do not manually edit the active production checkpoint while the job is running.
- M1 requests 1061 and 1069 were running/queued respectively at the check. Recent DEMO scan records evaluated all seven symbols without recorded errors, but the latest ten run records contained zero signals. This confirms scan continuity, not successful trade flow or profitability. The market-data lease was held by the active M1 worker; research must continue yielding.
- GitHub Actions run 1846 (commit 12a77bd, containing the controller and its tests) completed successfully: unit tests, container build and container health-startup smoke test all passed. The subsequent commit 19e53ab only appended audit documentation. PR #177 remains draft and is not deployed.

No production data was changed by these checks. No strategy was promoted, no orders were submitted by this work, no risk controls were changed, and no deployment was triggered.


## 11. Switching replay harness and validation — 2026-12-25

The shadow switching module now also includes replay_conditional_strategy_switching(). It consumes unique, chronological opportunity records with candidate evidence and per-strategy realized net-R outcomes, replays assignment/confirmation/dwell state, and reports switching-policy outcomes, a first-assignment no-switch baseline, each fixed-strategy baseline, paired same-opportunity deltas, and underperforming switch events. Missing outcomes remain missing rather than being treated as zero. The harness is offline research only and explicitly reports execution_enabled=false, orders_submitted=false and live_trading_enabled=false.

CI run 1852 for commit 19f8bef completed successfully: full pytest suite, container build, and container health-startup smoke test all passed. An earlier failed run was caused by a malformed test import; the import was corrected, and the successful run includes the replay tests. The replay still needs a real, independent, walk-forward dataset and cost-complete outcomes before its metrics can support a promotion or DEMO routing decision. No real trading data was changed or synthetic broker execution created by this harness.


## 12. M1 queue / research lease contention follow-up — 2026-12-25 01:40 UTC

A later read-only check found M1 request 1061 still marked running (started 01:33:27 UTC) and request 1069 queued (requested 01:34:22 UTC). The latest completed M1 scan record remains 4332 at 01:33:13 UTC; no later completed scan record was present in this check. The broker-reconciliation schedule last_run_at advanced to 01:34:32 UTC, but the M1 request had not completed by 01:40 UTC. This indicates the M1 worker is still in its pre-scan profit-manager/reconciliation path or otherwise blocked before recording the next scan; the exact blocked network call is not established from the available logs.

The market_data_scan_leases row remained active while the M15 job heartbeat continued. The current deployed main branch does not check queued/running M1 requests before every research lease reacquisition. PR #177 adds that queue-aware check to both initial and checkpoint research lease acquisition, closing the observed grace-period race. This fix is not deployed. Until it is reviewed, merged and deployed with explicit approval, do not claim that M1 priority is fully enforced in production. The intended behaviour remains: research finishes its current safe page/checkpoint, releases the lease, and does not reacquire while any M1 request is queued/running; it resumes when the M1 queue clears. Do not terminate the active M15 job or edit its production checkpoint to force this handoff.


### 12A. Recovery after the delayed M1 request — 2026-12-25 01:42 UTC

Request 1061 completed at 01:41:14 UTC. Its corresponding M1 run 4336 scanned and evaluated all seven symbols in DEMO, with zero recorded errors and zero signals. Request 1069 began at 01:41:27 UTC and remained running in the latest check. The shared market-data lease was acquired at 01:41:27 and remained active with heartbeat 01:41:57; the owner ID is not directly attributable from the inspected tables. M15 remained running with a fresh heartbeat but its last persisted progress stage was still history_page:EURUSD:10 (updated 01:41:18). This is consistent with the unresolved pre-scan delay and lease-reacquisition race; it does not prove which worker owns the current lease. Keep PR #177's queue-aware lease fix as a required release gate.


## 13. Ten-session quota observability gap

The main-branch research-tournament workflow is configured with ten daily cron starts in the stated 05:00–19:00 EAT window. However, the workflow currently monitors the persisted research job for up to ten minutes and exits; the database stores job attempts/interruptions but does not persist one auditable record per scheduled session with workflow run ID, session number, actual worker work interval, elapsed work time, checkpoint delta and outcome. Therefore the configured ten starts cannot currently be reconciled to ten actual completed work sessions. A workflow trigger, API 202 response, monitor-only handoff or queued job must not be counted as a completed session.

Required next implementation: add an idempotent per-session ledger keyed by GitHub run ID plus run attempt, record EAT session number/date and linked job, distinguish actual work completion/budget pause/interruption/monitor-only/resume-queued/failure, and expose a daily EAT quota report. This is a newly identified implementation gap; no production schema change has been made.


### 12B. Latest live progress — 2026-12-25 01:44 UTC

M15 history checkpoint has advanced EURUSD from 9 to 10 pages (4,999 candles). Current seven-pair candle total is 36,493 across 73 fetched pages. The job remains running at history_page:EURUSD:10 with a fresh heartbeat; its last persisted progress update was 01:41:18 UTC. Spread collection has not yet reached a new checkpoint, so the invalid/incomplete AUDUSD/EURUSD spread arrays remain unqualified.

M1 request 1061 completed at 01:41:14. Request 1069 remained running from 01:41:27 and request 1077 was queued from 01:42:22. M1 run 4337 at 01:43:10 evaluated all seven symbols with no recorded errors and zero signals. The shared lease owner 260a48db1e5942e18165a9fbf4fb2053 was acquired at 01:41:27 and heartbeated at 01:43:58; this timestamp is consistent with the active M1 request, but the owner ID is not directly mapped to a worker in the inspected schema. M15's progress remained unchanged during this interval. Continue to treat lease ownership as unconfirmed until the worker identity is persisted.


## 14. M1 priority hardening added to PR #177 — pending CI

The queue-aware lease fix has been strengthened beyond the initial acquisition predicate. The research queue claimant now also refuses to claim a queued research job while any M1 request is queued/running or while any unexpired shared market-data lease exists. At both the initial research lease acquisition and checkpoint reacquisition, a failed immediate M1-priority lease attempt now raises the cooperative ResearchPaused path and returns the job to the durable queue instead of waiting up to 20 minutes and then marking it failed. The queue claimant waits for M1 requests and the active lease to clear, preventing repeated research claim/requeue spin. Tests were added for the claim predicate and both initial/checkpoint yield paths. This is in the draft branch only; CI run 1861 is pending at the time of this note. No production deployment or active job mutation was made.


### 14A. M1 priority hardening CI result

GitHub Actions run 1861 for commit 2bcfb1c completed successfully: full pytest suite, container build, and container health-startup smoke test all passed. This includes tests that the research queue claimant defers to queued/running M1 requests and active market-data leases, and that both initial and checkpoint research lease acquisition use the cooperative yield/requeue path. The subsequent documentation-only commits do not change the tested code. This remains a draft-only fix and has not been deployed.


### 12C. Live lease wait — 2026-12-25 01:48 UTC

M15 remains running with a fresh heartbeat (01:46:45 UTC), but its last persisted progress is still EURUSD page 10, updated 01:41:18 UTC; the same timestamp is recorded as market_data_released_at. The shared lease remains active under the owner acquired at 01:41:27 UTC, with heartbeat 01:47:28 UTC. M1 request 1069 is still running and request 1077 is queued. M1 run 4338 at 01:46:58 again evaluated all seven symbols with no recorded errors and zero signals. The evidence is consistent with M15 having yielded its lease and waiting for M1; owner-to-worker mapping is still absent. The job is not stale because its heartbeat is fresh, but candle progress is paused during the M1 lease. The draft queue fix makes this a durable queued handoff rather than a long blocking lease-acquisition loop.


### 13A. Session-ledger implementation added to draft PR — 2026-12-25

PR #177 now contains an additive `research_tournament_sessions` table, workflow run/attempt/cron headers, EAT session numbering, a protected daily quota endpoint, actual worker-time accumulation, and stale-worker interval recovery. Monitor-only and queued-without-work events are explicitly excluded from the quota until measurable worker time exists. Manual workflow dispatch is not counted as a scheduled quota session. Tests were added for the daily count, monitor-only classification, and interruption/recovery path.

This closes the design gap in the draft implementation, but not yet the production observability gap: the branch has not been deployed or exercised by a scheduled workflow against the production database. No production schema migration or research-job mutation was performed. The full quota remains ten sessions; the cron schedule is unchanged. CI status for the latest commits has not yet been confirmed.


### 13.1 Early scheduled-trigger registration correction (2026-12-25)

The draft implementation now exposes a dedicated protected `POST /research/sessions/register` endpoint. The scheduled GitHub workflow calls it before the service health check and research runtime-switch check. This makes a scheduled opportunity visible in the EAT ledger when the API can accept the registration even if the subsequent health verification fails or the runtime switch is ON. Such a registration has zero worker seconds and does not consume the ten-session actual-work quota. The endpoint is idempotent by workflow run ID and attempt; the subsequent research-start request attaches the job to the same session record. The worker claim path accepts a registered session when it begins actual work.

If Render/API connectivity is unavailable, or the start-key secret is unavailable, the workflow cannot write the event to the database; the GitHub Actions run remains the external evidence. Registration is best-effort only when the API transport itself fails. The route and workflow remain draft-only and have not been exercised against the production database.

A CI run exposed direct-call default handling and a recovery-test expectation mismatch. Those were corrected in subsequent commits. The latest CI run must be checked for full test, container-build and startup-smoke completion before this audit is considered validated.


## 14. Durable conditional strategy shadow assignments

The draft now persists conditional strategy decisions by exact symbol × direction × regime × session × exit-profile cell. The controller still enforces the validated-candidate evidence gates, challenger margin, confirmation cycles and minimum dwell. The API serializes updates per cell, carries the pending challenger/confirmation state between evaluations, records every decision in an append-only event table, and exposes a protected read-only endpoint for the current shadow assignment and recent event history.

This closes the missing persistence/audit layer for the isolated shadow controller only. It does not connect the selector to M1 signal generation, order routing, position management or broker execution. A proposed assignment is a research shadow assignment, not an execution authorization. DEMO-only configuration is required; live trading must remain disabled; every response and event explicitly records research-only / execution-disabled / orders-not-submitted / live-disabled.

The latest implementation requires fresh CI validation before this component is considered tested. No production deployment, database migration, strategy promotion or live-trading change was made.


**Evidence-source limitation:** The protected shadow endpoint currently receives candidate evidence and walk-forward configuration from its authenticated caller. The selector applies its exact-cell, freshness, sample, drawdown, positive-edge and data-hash checks, but the endpoint does not yet independently hydrate those records from the canonical specialist-validation store. Before any M1 integration or execution adapter is considered, candidate identity, validation status, holdout hash, and risk metrics must be loaded or cryptographically bound to authoritative persisted validation records server-side. The current endpoint is diagnostic only and cannot authorize orders.


## 15. Authoritative specialist evidence binding

The shadow decision API no longer needs caller-supplied candidate rows. It now requires a completed research job ID and loads the persisted `result_json` from `research_tournament_jobs`. It verifies the completed, read-only result contract, extracts the exact-cell `specialist_validation.validation_results`, and constructs candidates only from rows whose holdout status is `VALIDATED_FOR_THIS_CELL`.

The validation adapter additionally requires matching strategy/version and exact symbol × direction × regime × session × exit-profile identity, the same canonical evidence hash, and complete holdout risk metrics. The evidence hash covers the complete persisted result artifact and job ID; the calibration ID is derived server-side. Caller-supplied candidates, validation hashes and calibration IDs cannot override the stored research evidence. Unfinished jobs, failed/unverified cells and incomplete chronological risk metrics fail closed. Evidence source/job/hash and any candidate rejections are included in the decision audit.

The holdout validator now persists trade-level profit factor and maximum drawdown calculated chronologically from one equally weighted outcome per independent overlapping-market cluster. If chronological exit timestamps are missing, the drawdown is explicitly unavailable and the API will not admit that candidate.

Shadow decision events are protected by a database trigger that rejects UPDATE and DELETE. The mutable current assignment remains separate from the append-only event history.

This is still an isolated shadow research path. It is not connected to M1 signal selection, position management or order execution. It does not promote strategies. The complete changes require a fresh full CI run; no production schema migration or deployment has been performed.


## 16. Independent switching-policy replay partition

A further design review found that the prior specialist discovery step retained only the single highest-ranked candidate per exact cell. That would prevent the conditional orchestrator from comparing multiple qualified challengers in the same cell. Discovery now retains every training-qualified strategy/version for that exact cell; the orchestration layer is responsible for conditional assignment and switching. Weak or failed cells remain in the research universe and are not deleted.

The research pipeline now partitions each contiguous segment chronologically into 60% specialist training, 20% specialist validation, and a later 20% switching-policy holdout. Trades that cross a boundary are excluded, and any overlapping-market independence cluster shared by partitions is purged from all of them. Specialist validation is performed on the middle partition. Only candidates validated there, with complete holdout profit-factor and chronological drawdown evidence, are supplied to the replay of the later partition.

Replay opportunities are grouped by exact symbol × direction × regime × session × exit-profile cell and entry timestamp. Candidate outcomes are paired only when they exist for that same opportunity; missing outcomes are not imputed as zero. Replay compares switching against the first-assignment no-switch baseline and fixed-specialist baselines. Assignment and dwell state are now regime-scoped, so a regime transition cannot inherit a pending challenger or incumbent from a different regime.

The replay is still research-only and uses the current spread-only proxy; commission, slippage and swap are excluded. It is diagnostic evidence, not production proof. The latest code changes are awaiting a fresh CI run; no production deployment or database migration has been made.


### 15.1 Three-way evidence gate on shadow API

The protected shadow decision endpoint now also requires nonzero training, specialist-validation and independent switching-holdout counts from the completed job's persisted `specialist_partition_counts`. It sets the walk-forward-verified flag itself only after this server-side check; the caller cannot assert that property. Legacy completed jobs without the three-way partition evidence are rejected. The evidence hash binds the job ID, code revision, timeframe, history coverage, historical spread-cost report, specialist-validation report, partition counts and cost-model metadata.

CI run 1921 passed 833 tests and container/startup checks for the three-way partition/replay implementation. Run 1924 passed all 833 tests, container build and startup/health smoke test, including the additional API partition gate and candidate filtering changes. Subsequent changes are documentation-only.


### 16.1 Replay evidence sufficiency gate

The independent replay report now distinguishes a replay that merely executed from evidence sufficient for research review. It requires at least 30 independent holdout clusters, 30 paired switching-versus-no-switch opportunities, and 5 actual switch events. Otherwise it records the specific insufficiency reason. Even when those thresholds pass, `promotion_eligible` remains false; the report is research-review evidence only. Spread-only proxy costs remain explicitly incomplete for production.


CI run 1928 passed all 833 tests, container build and startup/health smoke test, including the replay evidence-sufficiency gate. No production deployment or database migration was performed.


## 17. Open-position protection and daily-loss enforcement follow-up

The profit manager audit found that account reconciliation exposes each engine-owned position stop-loss, but the ongoing manager previously did not treat a missing broker stop-loss as an independent protection failure. A new fail-safe now selects a single unprotected engine-owned position for a protected close, including when its PnL is negative. With two engine positions, it may close the unprotected one only when the retained position has verified stop-loss and take-profit protection. If both positions lack stop-loss protection, the tick returns `PROTECTION_INTERVENTION_REQUIRED`, reports the affected position IDs, and does not continue to a new-entry scan.

Before sending a missing-stop-loss close, the manager fetches a fresh broker snapshot and verifies the stop-loss is still absent/zero. If protection has been restored, the close is cancelled. The close remains subject to the existing DEMO-only authorization, position ownership, volume, one-shot intent and broker reconciliation rules. Unknown close outcomes are not retried automatically.

The daily-loss path was reviewed separately. The configured hard daily loss limit remains 1.50% of reconstructed Nairobi-calendar-day start balance. `nairobi_daily_history_window` resets the window at Nairobi midnight; `summarise_daily_loss` reconstructs realized PnL, open-position unrealized PnL and supported cashflows from broker history and fails closed on truncated/unsupported history or unreconciled balances. The M1 execution path logs the verified daily-risk components and refuses entry when history is not VERIFIED or the limit is reached. This gate blocks new entries; it is not itself an automatic liquidation command for every already-open position. Existing positions remain subject to broker SL/TP and the independent profit/risk exit manager. The previously reported GBP incident cannot be causally attributed from this code review alone; broker order/position history for that exact trade is still required.

The shadow assignment path now locks the completed research job row with `SELECT ... FOR SHARE` inside the same transaction that writes the current assignment and append-only decision event. It compares the locked status, result JSON and completion timestamp with the earlier validated evidence before persisting. This closes the read-then-write gap where evidence could otherwise change between validation and assignment.

New unit coverage was added for missing-stop-loss closes, protected retained-position requirements, multiple unprotected positions blocking the next entry scan, fresh broker recheck validity, and the shadow evidence row lock. CI runs 1932–1937 exposed a syntax error in the first protection patch; it was corrected in commit `38a41451dec996928daff62a68f56bd4b3b4c639`. CI run 1938 passed 837 tests, container build and startup/health smoke test. CI run 1939 also completed successfully after the audit documentation update. No production deployment, production database migration, strategy promotion, or live-trading enablement has occurred.


## 18. Finite protection-price validation and live research-state audit

Broker protection validation now requires stop-loss and take-profit prices to be finite and strictly positive. The earlier helper accepted positive infinity because it checked only `value > 0`; this has been corrected with explicit finite-number validation. The retained-position pre-close check and the fresh broker recheck use the same validation rules. Regression tests cover null, zero, negative, invalid text, NaN and infinity. CI run 1943 passed, including the container build and startup/health smoke test.

### Live-state snapshot (2026-12-25 05:48 UTC; read-only)

The live Neon project `Forex Signal Engine Fresh` currently exposes its `main` branch as `br-small-pine-bitvig0o`; the earlier branch identifier in prior notes no longer exists. The active M15 job `7bd78cfdb238479cb4f44a99b9aab733` is **paused**, not running: `budget_paused`, `research_run_budget_reached`, last updated 02:00:12 UTC. Its history checkpoint contains 37,993 M15 candles across seven symbols (AUDUSD 5,999; EURUSD 4,999; GBPUSD 5,499; NZDUSD 5,499; USDCAD 5,999; USDCHF 4,999; USDJPY 4,999). Spread-history checkpoints have started for only AUDUSD and EURUSD; both are incomplete. AUDUSD checkpoint holds 54,537 ask ticks and 54,287 bid ticks; EURUSD holds 40,834 ask ticks and 56,060 bid ticks. These raw tick counts are not matched, valid, paired spread observations and must not be represented as sufficient cost evidence.

Recent M1 request 1307 completed successfully with seven symbols evaluated, zero scanner errors, zero signals and no orders submitted. Its result explicitly reports `WAIT_M15_STALE`; the profit manager reported zero managed positions. At the snapshot, request 1315 was running. Recent M1 runs 4453–4457 each evaluated seven symbols, with zero signals and zero errors. This is not evidence of directional model failure: the M15 freshness gate is preventing candidates while the completed M15 candles remain stale.

The live `main` branch does not yet contain the research-session registration/daily-report routes or `research_tournament_sessions` table. The draft PR branch does contain the schema, registration route, worker attachment/finalization and daily quota report, but none of that is live until an explicitly approved merge/deployment. Consequently, the live ten-session schedule cannot yet be audited from a durable session ledger. No production migration or deployment was performed during this audit.

These observations are a timestamped diagnostic snapshot, not a claim that the same live states remain unchanged. Continue to leave the M15 checkpoint untouched; resume only through the normal scheduled workflow after M1 and the shared market-data lease are clear. Do not fabricate spread sufficiency or count monitor-only sessions as completed research.

## 19. Broker-history reconstruction of the GBPUSD missing-protection incident

The user's reported GBPUSD incident was matched to DEMO ledger intent 44: order `55554221`, position `47946090`, opened 2026-12-21 23:03:17 UTC. It was a GBPUSD SELL from `single-candle-impulse-0.1`. The contemporaneous direction assessment was BUY-preferred with score +73.96 and BULLISH structure in RANGE regime. The broker reconciliation marked `protection_verified=false` and `protection_failure_reason=missing_or_invalid_stop_loss_or_take_profit`. The emergency-close attempt began at 23:04:32 UTC but returned `NOT_SENT` with `orders_submitted=false`; the ledger explicitly required manual intervention. Broker deal history later confirmed the position closed and recorded realized PnL of -2.17 in account currency. The available ledger does not identify who submitted the closing action, so it cannot independently prove the manual actor.

Render logs at 23:05:02 UTC show a cTrader DEMO account-state request rejected with `ALREADY_LOGGED_IN` (`Trading account is already authorized in this channel`) and, in the same second, the reconciliation log reports the unprotected close as `NOT_SENT`. The close function was opening a cTrader connection without the shared `serialize_ctrader_connection` lock, while account-state and other broker workflows used that lock. This is strong evidence of a concurrent-session collision contributing to the failed close, but the original close handler discarded its own broker error payload, so the precise error returned to the close request was not retained.

A broader Render-log and ledger search found five unprotected filled positions whose emergency-close attempts returned `NOT_SENT`: GBPUSD position 47946090 (-2.17), NZDUSD 48360468 (+4.56), NZDUSD 48480616 (+3.84), USDCAD 48641054 (+1.17), and NZDUSD 48656824 (-15.86). All five were later recorded as broker-closed. The combined realized result for those five is -8.46 account-currency units. The ledger's outer `requires_manual_intervention` flag was true, but the nested `unprotected_position_close_result` omitted or contradicted that requirement; the persistence path now normalizes every non-confirmed close to `requires_manual_intervention=true`, and marks `position_remains_open=true` when the result is explicitly `NOT_SENT` with no order submitted.

Two additional reliability issues were visible in the same historical logs. On 2026-12-23 02:01:55 UTC, reconciliation failed with PostgreSQL `IdleInTransactionSessionTimeout`; the function held a session-level advisory-lock connection in an open implicit transaction while performing broker network calls. On 2026-12-24 01:42 UTC, a DEMO contract metadata request timed out near another failed protective close. These are separate observations; the timeout alone does not prove the cause of that close failure.

Draft code changes now serialize `close_demo_position_for_profit` through the shared cTrader connection lock; retain the broker error code and failing stage for close `ProtoOAErrorRes` responses; include close broker/transport error details in the reconciliation log; explicitly mark a non-confirmed unprotected close as requiring manual intervention; and set the reconciliation advisory-lock connection to autocommit so its session-level lock persists without leaving an idle transaction open during broker I/O. The Render service was confirmed to have one instance at the time of inspection, so the process-level cTrader lock covers its current instance topology. The changes are draft-only and await CI; no production deployment or database changes have been made.
The GBPUSD SELL also exposes a distinct direction-evidence gap. `candidate_engine.py` calls `evaluate_directional_intelligence` but explicitly labels it diagnostic-only: it must not filter, size, reverse or submit an order until forward outcomes prove an edge. Thus the +73.96 BUY preference was recorded but was not execution authority; the legacy MTF candidate side remained the side used for sizing and submission. This explains the disagreement without proving that an automatic BUY would have been profitable. Do not promote this unvalidated diagnostic score into a live direction override. The next validation work must pair each executed side with the independent BUY/SELL assessment, regime, strategy, pair and later broker-reconciled outcome, then compare candidate-side versus alternate-side results on the same opportunities. Preserve the full research strategy universe and do not use a blanket trade-frequency reduction as a substitute for this evidence.
A read-only comparison of the 54 broker-reconciled closed trades recorded over the seven-day window ending 2026-12-25 found: executed side agreed with the independent directional preference on 15 trades (2 wins, 12 losses, 1 breakeven; net -34.41); disagreed on 6 (1 win, 5 losses; net -2.92); and had neutral/unavailable assessment on 33 (8 wins, 24 losses, 1 breakeven; net -30.82). These cohorts are small, historically mixed across strategies and pairs, and the directional assessment was explicitly research-only. They do not establish that reversing the six disagreements would have improved results; the agreement cohort itself was materially negative. No automatic direction reversal or strategy promotion is justified by these counts.

The daily strategy-performance report now also records executed-side versus directional-preference agreements, disagreements, unavailable assessments and the agreement rate by strategy/pair/side/regime cohort. This is an audit metric only: it does not change eligibility, execution, trade frequency, order size or broker safeguards.

## 18. Live research-state verification and session-accounting completion

Read-only production database inspection on 2026-12-25 (approximately 06:10 UTC) found M15 job `7bd78cfdb238479cb4f44a99b9aab733` in `paused` state with `progress_stage=budget_paused`, last updated at 02:00:12 UTC. Its candle history checkpoint contains 4,999–5,999 candles for each of the seven major pairs. Spread collection is not complete: only AUDUSD and EURUSD have quote checkpoints, both report `complete=false`; AUDUSD has 54,287 bid ticks and 54,537 ask ticks, EURUSD has 56,060 bid ticks and 40,834 ask ticks. The other five pairs have no spread checkpoint. The quote cursors were still on earlier historical windows. This job must not be represented as a completed M15 validation run.

The latest persisted M1 run at the snapshot was run 4461 at 05:55:15 UTC: 7 symbols scanned, 7 evaluated, zero signals, no errors. The preceding completed M1 requests recorded repeated `Decision already recorded` WAIT results and candle ages of roughly 26,000–28,000 seconds. This is consistent with stale market data during the Christmas market closure; it is not fresh directional validation and must not be counted as new strategy evidence. M1 requests continued to queue and process, but the repeated old candle timestamps mean that scan activity alone is not proof of fresh market opportunities.

Production schema inspection found no `research_tournament_sessions` table at that moment, while the draft PR's startup schema initializer creates it. Therefore scheduled-session accounting is implemented in the draft application code but is not yet present in the currently deployed production database. The draft now captures per-session starting and ending checkpoint snapshots, cumulative worker seconds, terminal status, and deltas in history-candle, bid-tick and ask-tick counts. It exposes these in the protected daily session report. Monitor-only, runtime-paused and queue-only triggers do not count as work.

No live job was manually resumed, no checkpoint was edited, and no production schema was changed during this inspection. The next valid M15 continuation requires the ordinary scheduled/authorized worker path after the research runtime switch is enabled and M1 has released the shared market-data lease. The next directional evaluation must use fresh post-holiday candles/quotes rather than treating the stale Christmas snapshot as current evidence.

## 19. Production scheduled-session failure root cause (confirmed)

GitHub Actions main-branch research runs 123, 124 and 125 (2026-12-25) all failed before resuming the persisted M15 job. Their logs show the same explicit API validation response: HTTP 422, `pages` must be less than or equal to 8, while `.github/workflows/research-tournament.yml` submits `pages=12`. The deployed `main` branch `app.py` still declares `pages: int = Query(default=8, ge=1, le=8)`. The draft PR branch has already aligned the API limit with the scheduled 12-page request and its test coverage. This is the direct reason the three scheduled sessions did not resume M15 research; it is not evidence that the M15 research worker itself failed.

The main-branch workflow is therefore currently unable to resume the paused job until the API/workflow contract is brought into alignment. The correct planned fix is the already-tested 12-page API validation change in PR #177, preserving the intended 12-page research slice rather than silently reducing the research request. PR #177 remains draft and unmerged, and no production deployment has been performed. Until the user authorizes merge/deployment, the production scheduler remains blocked by this known 422 mismatch.

## 20. Latest PR verification

After adding fresh retained-position protection validation, scan-gate tests for `PROTECTION_INTERVENTION_REQUIRED`, and per-session starting/ending checkpoint snapshots with history-candle/bid-tick/ask-tick deltas, CI runs 1967 and 1969 passed. The test job reports 844 passing tests, 5 warnings, successful container build, and successful startup/health smoke test. The smoke-test environment explicitly reports `live_trading_enabled=false`; execution feature flags are disabled in that isolated smoke-test container. This verifies the draft branch only, not the production deployment.


## 20. Entry-gate correction for unresolved unprotected-position closes

A further control-flow review found that the durable one-shot close-intent behavior had an unsafe distinction missing. For ordinary profit exits, an already-attempted close intentionally does not block unrelated entry opportunities. But when the exit trigger is `MISSING_BROKER_STOP_LOSS`, the same fall-through could allow the unified autonomous tick to continue its entry scan while the still-open position remained unprotected. This is not an acceptable use of the ordinary profit-exit policy.

Draft code now treats these cases separately:
- On the first unprotected-position close attempt, any result other than broker-confirmed `RISK_EXIT_CONFIRMED` returns `PROTECTION_INTERVENTION_REQUIRED`, sets `new_entries_allowed=false`, marks manual intervention required, and does not retry.
- On a later tick, if the same unprotected position is still present but its durable one-shot intent already exists, the manager returns the same entry-blocking intervention status rather than falling through to the entry scanner.
- Normal profit-exit duplicate intents retain their existing no-duplicate-close behavior and may continue independent entry opportunities; this correction does not globally reduce trade frequency.
- Ambiguous/possibly submitted closes are never automatically resubmitted. A human/broker reconciliation must establish the position state before any recovery action.

Regression coverage now asserts that the manager contains the unprotected-trigger-specific intervention return and explicit entry-block fields, while preserving the existing ordinary profit-exit behavior. GitHub Actions run 1973 passed **844 tests, 5 warnings**, built the container, and passed the startup `/health` smoke test. The smoke-test environment reported DEMO mode and `live_trading_enabled=false`. These are branch tests only; no production deployment, migration, broker order, or live-trading change has occurred.



## 21. Fresh live-state recheck after the branch safety correction (2026-12-25 06:08 UTC)

A read-only query of the production Neon main branch confirms the production database still has 19 public tables and does not have `research_tournament_sessions`. The latest persisted M15 job remains `7bd78cfdb238479cb4f44a99b9aab733`, `paused`, `progress_stage=budget_paused`, `error_code=research_run_budget_reached`, with zero worker attempts. The live research runtime switch is enabled.

The latest M1 run at the time of this query is run 4467 (2026-12-25 06:07:43 UTC): seven symbols evaluated, zero signals. M1 request 1331 remains running. The production M15 job has not resumed. This recheck does not establish that current candle data are fresh or that a zero-signal scan reflects model quality; the earlier stale-M15 and holiday-market caveats remain.

The branch correction for the unresolved unprotected-close entry gate passed CI run 1973: 844 tests passed, five warnings, container build succeeded, and container startup plus `/health` smoke test succeeded. The test container reported `mode=DEMO` and `live_trading_enabled=false`. No production change was made.


## 21. GBP position-history traceability gap and remediation

Read-only inspection of the production `demo_order_intents` ledger found multiple broker-reconciled GBPUSD closes with realized PnL recorded, including recent negative outcomes. However, the historical result JSON for those intents does not retain the intended entry/stop-loss/take-profit prices or the broker-confirmed protection prices. The ledger can establish the symbol, side, broker position/order IDs, close reconciliation and realized PnL, but it cannot prove whether the particular manually closed GBP position had a valid broker stop-loss immediately before the manual close. Therefore the specific reported GBP incident remains un-attributed; no stop-loss failure should be inferred from the realized PnL alone.

The draft now persists planned entry, stop-loss and take-profit prices and volume in the signal audit metadata before sending the order, plus the relative protection distances. The existing broker execution verification already returns actual broker-confirmed entry/SL/TP prices when a fill is reconciled; those are retained in the final intent details. This will make future missing-stop-loss and manual-close investigations auditable without weakening preflight or broker verification. Historical records cannot be retroactively reconstructed from the intent table alone.


## 22. Programme-wide completion register (evidence as of 2026-12-25 06:10 UTC)

This register distinguishes code present in the draft branch from evidence and production operation. A passing CI run does not mean a live research run, independent profitability validation, merge, or deployment has happened.

| Programme requirement | Status | Evidence / remaining work |
|---|---|---|
| DEMO-only execution; live disabled; broker safeguards retained | Implemented and verified | Branch tests and startup smoke tests pass; live configuration remains DEMO. No LIVE authorization. |
| Broker-confirmed finite positive SL/TP; protective close serialization and failure diagnostics | Implemented in draft; not deployed | Regression tests pass. Broker-side orientation/price-distance checks and live post-deploy verification remain separate validation work. |
| Unprotected position must block new entries until resolved | Implemented in draft; CI passed | New first-failure and already-attempted paths return intervention-required and block entries; CI 1973: 844 passed, container build and health smoke test passed. Not live. |
| Profit manager targets, adverse movement, stagnation, loss protection and giveback logic | Implemented in draft; not independently validated | Existing decision rules and unit tests exist. Need forward DEMO evidence by pair/strategy/regime and exit profile; thresholds must not be tuned by guesswork. |
| Daily loss cap and Nairobi-midnight accounting | Implemented; live risk gate exists | Broker history/balance reconciliation fails closed. The daily cap blocks new entries, not an automatic liquidation of every open position. Verify current live risk status before any entry. |
| All original strategies retained; specialist discovery keeps qualified variants | Implemented in draft | Discovery and lineage code/tests exist. Weak strategies stay in the lab; no blanket deletion. |
| Conditional strategy switching by pair, BUY/SELL, regime, session and exit profile | Partial | Shadow controller, exact-cell state and switch event history exist. Real independent walk-forward switching-policy replay and M1 shadow adapter remain missing; no execution routing. |
| At most two promoted strategies, positive pair-specific cells only | Policy defined; no promotion | Promotion remains blocked until independent cost-complete evidence; negative pair/cells excluded. |
| SATAN strategy families remain isolated research-only | Implemented as research-only candidates; outcomes incomplete | Three families and tests exist; persisted evaluation/outcome evidence and promotion records are not established. |
| Ten daily research sessions, EAT 05:00–19:00, actual work-time accounting | Draft implementation; timer correction under CI | Workflow and session ledger/report are in branch. The timer now starts only after market-data lease acquisition and pauses before yielding to M1; production DB still lacks `research_tournament_sessions`, and the scheduler contract fix is not live until approved deployment. |
| M1 priority and safe M15 yield/resume | Draft implementation; live state partial | Branch lease logic yields to M1. Live M1 request 1331 was running at 06:08 UTC; M15 job remains paused. No manual checkpoint mutation. |
| M15 history and quote integrity across seven pairs | Blocked by incomplete data | Historical candles exist, but spread checkpoints cover only two pairs and remain incomplete; no seven-pair cost-complete validation. Holiday/closed-market stale data cannot support current direction conclusions. |
| BUY/SELL directional accuracy and same-opportunity alternate-side comparison | Diagnostic only; validation blocked | Daily report tracks agreement/disagreement/unavailable. Seven-day historical cohorts are small and negative; do not reverse trades from the diagnostic score. Need paired, cost-adjusted, independent holdout outcomes. |
| 1R / 1.5R / 2R exit-profile comparison | Implemented as research simulation; cost validation partial | Replay simulates all three fixed-R targets. Current cost model is a spread-only proxy with 1.5x/2x spread stress; commission, swap, slippage and broker-realistic fill modelling are not fully established. |
| Daily strategy report: wins/losses/P&L/costs/rejections by strategy/pair/side/regime | Partial; core event path tested | Read-only daily report aggregates broker-reconciled outcomes, intent rejection/abort reasons, and a separately counted set of append-only pre-intent blocks. The pre-intent route coverage is not yet exhaustive across every operational failure site; metadata remains explicitly unknown when unavailable. |
| Rejection accounting distinguishes executed trades from rejected/blocked intents | Partial; implemented for identified DEMO MTF gates | Append-only intent transitions and idempotent pre-intent events are persisted separately; daily report counts pre-intent blocks without treating them as executions. Remaining work is to cover additional decision/operational failure paths and verify deployed schema after approval. |
| Profit-exit intent persistence and reconciliation | Partial | Durable one-shot intent prevents duplicate closes. Additive target-volume snapshot design remains an audit item; live ambiguous-close recovery remains manual by design. |
| Production rollout and end-to-end operational verification | Blocked pending explicit approval | PR #177 remains draft/unmerged; production DB migration and deployment have not occurred. Do not bypass the user's approval boundary. |

### Exact blockers to programme completion

1. The user must explicitly authorize merge/deployment before the tested draft changes can reach Render or production Neon. This is an authorization dependency, not a coding task.
2. The live main-branch M15 scheduler contract remains incompatible (workflow requests 12 pages; deployed API accepts at most 8). The draft fixes the contract, but it is not live.
3. The live M15 research job is paused at its budget checkpoint; M1 request processing has priority. No complete M15 quote-quality evidence exists across seven pairs.
4. Christmas market closure and stale candles prevent fresh directional/exit validation now. Resume when market data are genuinely fresh; do not count old candles or monitor-only cron runs as research.
5. Switching policy, directional selection, and 1R/1.5R/2R exits need independent, chronological, cost-complete outcomes before any promotion or execution integration.
6. Rejection-event coverage must include pre-intent blocks and remain immutable/idempotent, not only terminal intent states.

These are the remaining items; they are not silently marked complete. The safe code work can continue in the draft branch, but production operation and market-dependent evidence cannot be truthfully completed without the required authorization and fresh market conditions.



## 23. Append-only order decision-event ledger (draft implementation)

The order ledger now provisions `demo_order_decision_events` alongside the intent table. Every successful state transition writes a same-transaction event containing the account, intent ID, client order ID, prior state, target state, stable reason code/stage when applicable, full transition details, and event timestamp. A database trigger rejects UPDATE and DELETE operations on the event table. This preserves an audit trail even as the current intent row advances through its state machine.

The event write occurs in the same caller transaction as the intent-state update, so a failed event insert also rolls back the state transition. The event table is provisioned by the existing order-ledger setup path.

Scope limitation: this first increment records order-intent lifecycle transitions. It does not yet capture every decision rejected before an intent is created. Pre-intent rejection call sites still need to be routed through an idempotent event writer, and the daily report still needs to consume those event rows without double-counting terminal intent states. Do not describe the full immutable rejection-event lifecycle as complete until that wiring and report integration are tested.

CI run 1979 was triggered for this code increment and is pending at the time this note was written. No production migration or deployment has occurred.


## 24. Pre-intent rejection lifecycle and daily-report integration

The append-only event ledger has been extended beyond intent-state transitions. A new idempotent writer records blocked decisions made before an order intent exists. Events carry account, symbol, strategy/version when available, side, regime, status, stable reason code, pipeline stage, a deterministic deduplication key, and an explicit `orders_submitted=false` / `live_trading_enabled=false` assertion. The writer does not run schema DDL on every scan; startup provisions the table and indexes once.

The DEMO MTF execution route now records:
- Candidate-evaluation no-trade and stale-M15 decisions.
- Symbol-scoped unresolved-intent blocks.
- Risk-preflight rejections at both preflight checkpoints.
- Pending-order margin uncertainty.
- Unverified broker contract/free-margin responses.
- Invalid expected-margin responses.
- Insufficient free-margin decisions.

The daily strategy report now queries these events separately and exposes `preintent_blocked_decisions`; these are never counted as executed trades and remain distinct from terminal REJECTED/ABORTED order intents. Reason/stage counts include the pre-intent events. Where strategy metadata is available, events retain the strategy/pair/side/regime cohort; otherwise the report explicitly uses unknown metadata rather than inventing attribution. Deterministic keys use the signal or candle identity where available to avoid repeated scan duplication.

Tests added for idempotent pre-intent writes, separate report counts, database event query, and dollar-quoted append-only schema guard. The earlier CI run 1979 validated the initial transition-event increment (844 passed, 5 warnings, container build and /health smoke test passed), but it predates the later pre-intent writer/report integration and DDL quoting correction. Those latest changes have not yet received a fresh CI run in this record and must not be represented as CI-verified.

No production database migration or deployment has occurred. Startup schema creation will provision the new table/index/trigger only after the approved deployment; the production main branch does not yet have this event schema.


## 25. CI correction for pre-intent route persistence

The first CI attempt on the pre-intent integration (run 1992) reported 847 passed and one failed test. The failure was a test-isolation issue: the stale-M15 route test had no DATABASE_URL and the new production behavior correctly attempted to persist the blocked decision. The test now mocks only the persistence boundary and explicitly asserts that the stale-M15 decision is recorded with reason code `CANDIDATE_NOT_ELIGIBLE` and stage `candidate_evaluation`. CI run 1994 on the corrected code head passed **848 tests, 5 warnings**, container build, and startup plus `/health` smoke test (HTTP 200). The smoke-test environment reported DEMO and `live_trading_enabled=false`. This validates the branch code and container startup, not the production database migration or live broker workflow.


## 26. Lease-bound research session work-time accounting

A further audit found that session work time previously began when a job was attached to a workflow session, before the worker acquired the shared market-data lease. This could incorrectly count M1 wait time as research work. The draft now attaches sessions in a non-working `starting` state with no active timer, starts the interval only after the worker acquires the market-data lease, closes and accumulates the interval immediately before yielding that lease to M1, and starts a new interval after successful reacquisition. Finalization handles sessions with zero active work without producing a NULL total. The session's original progress baseline remains intact across yield/resume slices so checkpoint deltas still describe the whole workflow session.

Regression tests cover timer start/pause SQL, assignment without starting the clock, and ordering around initial acquisition, M1 yield, and reacquisition. CI run 1998 is pending for this increment at the time of this note. This corrects the code-level accounting model; live quota accuracy remains unverified until the schema is deployed and observed in production. Crash recovery now caps any final accrued interval at the last job heartbeat, clears the active start marker, and closes starting/running/resume-queued session rows without inventing work for sessions that never acquired the lease. The heartbeat is refreshed at each timer start/pause boundary. This deliberately avoids counting service downtime after the last heartbeat; it may conservatively undercount at most the heartbeat interval during an abrupt crash.


The earlier CI run 1998 validated the pre-timer-fix branch head only. CI run 2006 passed **852 tests, 5 warnings**, container build, and startup plus `/health` HTTP 200 smoke test. The smoke-test environment reported DEMO and `live_trading_enabled=false`.


## 27. Production read-only checkpoint after the timer correction

Read-only Neon inspection at 2026-12-25 06:30 UTC confirmed that neither `research_tournament_sessions` nor `demo_order_decision_events` exists in the production public schema. Therefore the new event ledger and session accounting remain branch-only until the user explicitly authorizes merge/deployment and startup migration.

The latest production research job remains M15 job `7bd78cfdb238479cb4f44a99b9aab733`, `paused / budget_paused`, `research_run_budget_reached`; no new M15 run has been started by this work. M1 request `1355` was running and request `1365` queued at the read time; the previous M1 request `1347` completed. The queue is still respecting M1 priority. No production rows were changed.


## 28. Additional pre-intent operational rejection coverage

The DEMO MTF route now also records credential and broker preflight failures that occur before order-intent reservation: missing cTrader credentials, expired access token, invalid/decryption/configuration credentials, broker contract lookup failures, and expected-margin lookup failures. These are classified by stable reason code and pipeline stage; exception text is reduced to the exception type so tokens or other credential material are not copied into the event. They are still not broker submissions and do not create order intents. A regression test checks that each classification is wired before `reserve_order_intent` and that the event helper does not persist access-token material.

CI run 2012 passed **853 tests, 5 warnings**, container build, and startup plus `/health` HTTP 200 smoke test. The smoke-test environment reported DEMO and `live_trading_enabled=false`.


## 29. Non-finite broker margin input hardening

The MTF preflight now rejects non-finite free-margin values (including NaN and infinity) before margin sizing. Previously a NaN value could evade a simple `<= 0` check. The failure is recorded as a broker-margin pre-intent block; it does not lower volume or bypass a safeguard. A regression test verifies the finite-value gate precedes margin selection. CI run 2014 passed **854 tests, 5 warnings**, container build, and startup plus `/health` HTTP 200 smoke test. The smoke-test environment reported DEMO and `live_trading_enabled=false`.


## 30. Shadow switching calibration trust boundary

A review of the shadow-assignment endpoint found that it was marking caller-supplied policy thresholds as walk-forward verified. That did not satisfy the intended evidence contract. The endpoint now refuses to persist an assignment unless the completed research job contains a switching replay marked `REPLAY_COMPLETED` and `ELIGIBLE_FOR_RESEARCH_REVIEW_ONLY`, with the minimum independent replay gates met and a policy configuration tied to the replay's own validation-data hash. The active switch margin, dwell, confirmation and sample thresholds are now taken from that completed replay artifact; caller-supplied threshold values are ignored. The replay report is included in the canonical evidence hash. Insufficient replay evidence returns HTTP 409 before assignment writes. This remains shadow-only and never authorizes broker execution or promotion.

Tests update the authoritative completed-job fixture and assert that caller-supplied low thresholds cannot override replay policy, and that an insufficient paired-opportunity replay cannot create a shadow assignment. CI run 2019 passed **855 tests, 5 warnings**, container build, and startup plus `/health` HTTP 200 smoke test. The test container reported DEMO and `live_trading_enabled=false`.


## 31. Server-side verification of switching replay counts

The shadow-assignment boundary now rechecks the raw independent replay counts (independent clusters, paired opportunities, and actual switch events) against fixed engine minimums of 30/30/5, rather than trusting report-declared minimums or its `evidence_status` string. It also verifies that the replay calibration ID is derived from the replay validation-data hash. Regression coverage includes a forged report that claims eligibility while declaring weaker 1/1/1 minimums and containing too few paired opportunities; the endpoint must reject it before any assignment write.


CI run 2026 passed **856 tests, 5 warnings**, container build, and startup plus `/health` HTTP 200 smoke test for the fixed 30/30/5 replay-count gate and spoofed-minimum regression test. The smoke-test environment reported DEMO and `live_trading_enabled=false`.
