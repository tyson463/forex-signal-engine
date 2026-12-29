# Full ecosystem research programme integration

This branch extends the independent M15 research path with pair-isolated reporting,
SATAN outcome persistence, descriptive market-context analysis, strategy
interaction diagnostics, and an independent switching-policy replay.

## Research identity and scope

The primary specialist identity is exactly:

- currency pair (symbol)
- direction (BUY or SELL)
- market regime

Session and exit profile remain separate secondary strata. No pooled result
confers eligibility on another pair, direction, or regime.

The report retains zero-trade and underpowered cells. It is descriptive and
research-only: it cannot enable execution, promote a strategy, or alter broker
routing or risk controls.

## Strategy inventory

The intended inventory is 16 strategy families overall, with SATAN included
within that total—not 16 original strategies plus additional SATAN families.
The current candidate generator's 16 registered families comprise 13
non-SATAN families and these three SATAN families:

- satan_displacement_retest
- satan_trend_acceleration
- satan_failed_break_reclaim

This reconciles the requested total count. All 16 remain in the research
universe; SATAN also receives a dedicated report so its family/version
performance is easy to inspect. No strategy is removed or silently excluded.


## Pair and SATAN reports

For every imported pair, the report emits strategy × BUY/SELL × regime cells
with samples, independent groups, wins/losses, expectancy, profit factor,
gross pips, spread-proxy net pips, drawdown, observed trade frequency and
uncertainty status. Pairs with no trades remain visible.

SATAN has a dedicated section with each family/version by pair, direction and
regime, alongside same-cell non-SATAN reference metrics. Exact-cell
fold-by-fold rolling purged OOS evidence is attached where available. Parent
lineage is still unavailable because the candidate schema does not declare
parent strategy IDs; no parent comparison is fabricated.

The independent M15 runner also persists SATAN outcomes to
research_satan_outcomes, keyed idempotently by research job and strategy
identity. Gross and spread-proxy outcomes are separate. Commission, actual
slippage, financing/swap and all-in net P&L remain NULL/UNKNOWN.

## Strategy interaction and market intelligence

The interaction report measures same-event co-emission, Jaccard overlap,
strategy-specific outcomes on shared opportunities, outcome correlation,
both-win/both-loss counts, unique-event coverage and opposite-direction
conflicts. It is not a counterfactual combination backtest. It creates no
synthetic trades or votes.

The market-intelligence report stratifies signal-time candle features by
pair, strategy, direction, regime and session. Tercile buckets are descriptive
in-sample diagnostics only. There is no calibrated probability classifier,
news feed, order-book feed, or authorized market-state routing threshold.

The report retains the original same-event AND/OR overlap diagnostics and
adds a separate risk- and position-aware portfolio cooperation replay. A new
account-wide layer also replays all currency pairs together under one shared
risk budget, one concurrent-position cap, and shared base/quote currency gross
exposure limits. Same-pair duplicate strategy emissions collapse into one
equal-weight event; conflicting same-pair signals abstain. Simultaneous entries
are assessed as a batch and accepted only if all global limits pass, avoiding
symbol-order-dependent allocation. Exit profiles are evaluated as separate,
non-additive policy alternatives. Each profile has chronological 60/20/20
partitions with cross-partition independence-group purging and an untouched
later holdout. The account-wide exposure measure is an abstract-R base/quote
proxy, not account-currency notional, delta, margin, or leverage.

This is still a completed-outcome counterfactual, not tick-level execution or
a broker fill simulation. The global risk layer uses abstract R units and
simplified base/quote currency exposure; it does not model notional conversion,
margin, leverage, or account-currency equity. Results inherit the spread-only proxy; commission,
actual slippage, financing/swap and account-currency conversion remain unknown.
The later holdout is evidence for review only and cannot authorize promotion
or execution.

## Switching replay

The independent research path now uses three disjoint chronological partitions:
70% specialist training, 15% specialist validation, and a later 15% switching
holdout. Shared UTC market-event groups appearing in more than one partition
are purged from all partitions.

The switching replay uses only specialists validated on the earlier holdout,
then compares switching against first-assignment/no-switch and fixed-strategy
baselines. Results are emitted per pair and exact pair × direction × regime
cell. Session and exit profile remain secondary replay strata. The historical
replay uses the deterministic regime label only; it does not claim a calibrated
regime probability. It is a spread-proxy diagnostic and never promotion
evidence or an execution adapter.

## Walk-forward confidence calibration and market-state diagnostics

Each scored outer walk-forward fold now reserves an inner, earlier
chronological calibration window. A base weighted logistic model is fit on
earlier training groups; a Platt scaler is fit on disjoint later calibration
groups; the calibrated probabilities are then evaluated on the untouched
outer validation fold. If the inner window lacks independent groups or both
classes, the calibrator is withheld and the fold remains explicitly
uncalibrated.

Held-out evaluation emits weighted reliability bins, expected calibration
error (ECE), maximum bin calibration gap, and a training-versus-validation
feature-shift screen. Numeric mean shifts are measured in training standard
deviations and categorical unseen rates are reported separately. The model
preprocessing remains fit on base-training rows only.

A shift flag is a reason to distrust or abstain from interpreting the fold,
not a learned correction. The marginal screen is supplemented by a robust
multivariate heuristic described below; neither establishes regime stability.
ECE and reliability bins are diagnostics,
not a calibration guarantee. No probability threshold, specialist switch, or
market-state rule is authorized for execution.

## M1 shadow boundary

The repository already contains independent M1 shadow components:
`m1_shadow_pipeline.py` for pure bid/ask tick-to-M1 shadow evaluation,
`m1_shadow_scanner.py` for completed-candle scanning and idempotent research
persistence, and `m1_intrabar_engine.py` for a separate developing-candle
shadow candidate. Their test suites verify stale/incomplete data handling,
duplicate protection, and default no-execution behavior. They remain separate
from this M15 research runner; no M1-to-broker execution handoff is enabled by
this programme.

## Remaining evidence and integration gates

1. Obtain verified original-parent identities for all three SATAN families and
   encode explicit lineage metadata/tests. Parent IDs are not present in the
   candidate schema and must not be inferred from names or logic.
2. Review the account-wide portfolio risk replay and every exit-profile
   alternative on their untouched later holdouts. Its shared risk budget and
   currency gross caps are global across symbols within each exit-profile
   policy; separate exit-profile reports must not be added together. The
   base/quote exposure proxy is not a broker margin or account-currency model.
3. Review held-out ECE/reliability and feature-shift diagnostics across fresh
   folds. The robust multivariate shift screen is implemented as a heuristic
   diagnostic; independent external calibration validation remains outstanding.
4. Keep the existing M1 shadow pipeline independently validated. It is not
   connected to the M15 specialist controller or broker execution.
5. Complete independent cost evidence: broker commission, actual deal slippage,
   financing/swap, conversion and quote-to-position lifecycle reconciliation.
6. Verify fresh, complete M15 data and spread provenance for every required pair,
   then run the integrated research programme only after explicit user
   authorization.
7. Review CI and actual per-pair/SATAN/cooperation results before merge. No
   promotion, deployment or live trading is authorized by this work.

## Safety contract

- Research-only; execution disabled; orders submitted false.
- DEMO-only broker policy remains unchanged; live trading remains disabled.
- No original strategy is deleted.
- At most two candidates may ever be considered for later promotion, and only
  after separate cost-complete, independent pair/direction/regime evidence.


### Robust multivariate market-state shift screen

The existing marginal shift screen is retained and now runs alongside a robust multivariate diagnostic. The joint screen scales features using training-only medians/MADs, clips extreme standardized values, uses a ridge-regularized covariance-aware distance for joint location movement, and compares covariance shape between training and validation. Thresholds are conservative engineering heuristics, not calibrated p-values. Validation rows are scored only; they do not fit the reference scaling or covariance. A flag is a review warning, not a regime label, strategy-failure verdict, or execution veto.
