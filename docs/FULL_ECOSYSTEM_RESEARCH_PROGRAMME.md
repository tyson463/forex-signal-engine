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

## Strategy inventory reconciliation

The current candidate generator emits 16 registered families in total:
13 non-SATAN families (including the London and New York session breakout
families) and three SATAN families:

- satan_displacement_retest
- satan_trend_acceleration
- satan_failed_break_reclaim

This does not satisfy a distinct inventory of 16 original strategies plus
additional SATAN families. The repository state inspected for this integration
does not contain three additional original strategy identities or their
implementations. The report records the discrepancy rather than inventing
strategy names or silently counting SATAN as originals. Reconcile those three
original identities against the historical strategy catalogue before claiming
the requested 16+SATAN inventory.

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

The report now includes explicit AND-intersection and OR-union policy proxies
on same observed events, with each constituent strategy and opportunity-flow
coverage shown beside them. These equal-weight constituent-outcome proxies are
descriptive only: a true cooperation experiment still needs risk/position
aggregation and independent chronological holdout replay with cost-complete
outcomes compared against each constituent and no-combination baseline.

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

## Remaining evidence and integration gates

1. Reconcile the missing three original strategy identities and implement/test
   them only from verified historical definitions.
2. Declare and test SATAN parent lineage for all three families.
3. Run explicit cooperation-policy experiments (AND/OR/context combinations)
   on untouched chronological holdouts; overlap diagnostics alone do not prove
   cooperation.
4. Build and calibrate a market-state confidence model with uncertainty and
   regime-shift handling; current candle features are descriptive only.
5. Validate the M1 shadow adapter separately. This branch does not connect the
   controller to M1 or broker execution.
6. Complete independent cost evidence: broker commission, actual deal slippage,
   financing/swap, conversion and quote-to-position lifecycle reconciliation.
7. Verify fresh, complete M15 data and spread provenance for every required pair,
   then run the integrated research programme only after the user authorizes it.
8. Review CI and the resulting per-pair/SATAN reports before any merge. No
   promotion, deployment or live trading is authorized by this work.

## Safety contract

- Research-only; execution disabled; orders submitted false.
- DEMO-only broker policy remains unchanged; live trading remains disabled.
- No original strategy is deleted.
- At most two candidates may ever be considered for later promotion, and only
  after separate cost-complete, independent pair/direction/regime evidence.
