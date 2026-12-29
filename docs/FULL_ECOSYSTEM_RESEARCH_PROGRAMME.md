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
adds a separate risk- and position-aware portfolio cooperation replay. The
replay creates at most one synthetic position per agreed event, abstains when
the two strategies disagree on direction or regime, caps concurrent positions,
and allocates a fixed shared risk budget across available slots. It reports
standalone constituent baselines, a no-combination baseline, chronological
60/20/20 partitions with cross-partition independence-group purging, a later
holdout, and pair × direction × regime diagnostics. Cell-local diagnostics are
explicitly non-additive to the symbol-level portfolio.

This is still a completed-outcome counterfactual, not tick-level execution or
a broker fill simulation. Results inherit the spread-only proxy; commission,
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

## Remaining evidence and integration gates

1. Declare and test SATAN parent lineage for all three families.
2. Run explicit cooperation-policy experiments (AND/OR/context combinations)
   on untouched chronological holdouts; overlap diagnostics alone do not prove
   cooperation.
3. Build and calibrate a market-state confidence model with uncertainty and
   regime-shift handling; current candle features are descriptive only.
4. Validate the M1 shadow adapter separately. This branch does not connect the
   controller to M1 or broker execution.
5. Complete independent cost evidence: broker commission, actual deal slippage,
   financing/swap, conversion and quote-to-position lifecycle reconciliation.
6. Verify fresh, complete M15 data and spread provenance for every required pair,
   then run the integrated research programme only after the user authorizes it.
7. Review CI and the resulting per-pair/SATAN reports before any merge. No
   promotion, deployment or live trading is authorized by this work.

## Safety contract

- Research-only; execution disabled; orders submitted false.
- DEMO-only broker policy remains unchanged; live trading remains disabled.
- No original strategy is deleted.
- At most two candidates may ever be considered for later promotion, and only
  after separate cost-complete, independent pair/direction/regime evidence.
