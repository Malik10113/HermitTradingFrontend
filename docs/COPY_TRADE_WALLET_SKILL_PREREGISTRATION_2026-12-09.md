# Wallet-level skill persistence — pre-registration (2026-12-09)

> Written before the run. The fill-level direction model failed; this asks a different question that
> does not depend on predicting a single fill: **does a wallet's trailing markout predict the markout
> of its next fills?** That is the persistence the Kalshi and Hyperliquid studies report
> (cross-window rank correlation ≈ 0.52), tested on this cohort.

## Design (frozen)

- Universe: cohort A **taker** fills from the event panel with a non-null `markout_bp_30s`.
- **Trailing score** for a fill at `t`: notional-weighted mean of the wallet's `markout_bp_30s` over
  its taker fills in `[t − 30 days, t)`, requiring **≥ 20** prior fills; otherwise the fill is
  unscoreable and excluded.
- Markouts are clipped to **±5,000 bp** before averaging. The distribution spans four orders of
  magnitude on 0.001–0.01 fills, and an unclipped mean is dominated by a handful of rows; the clip
  is fixed here, not tuned.
- The current fill's own markout is **never** used in its score (strictly causal: `[t − 30d, t)`).
- Buckets: deciles of the trailing score across all scoreable fills.
- Statistics per decile: `n`, median and winsorised mean of the current `markout_bp_30s`, hit rate
  (`> 0`).

## Acceptance (fixed before looking)

- **Persistent** if Spearman between decile index and decile **median** ≥ 0.8 **and** the
  top-minus-bottom difference in median markout is positive with a 5% stationary block-bootstrap
  interval (block 20 fills, 2,000 resamples, seed 20261209) excluding zero.
- **Not persistent** otherwise. Then wallet selection by trailing markout is not supported, and the
  copy line has no wallet-selection signal left on this data.

## Split and honesty

- Walk-forward by month is **not** needed for the primary statistic because the score is causal; but
  the per-month breakdown is reported, and the first 30 days of each wallet's history are
  unscoreable by construction.
- Cohort A was itself selected with hindsight; this measures persistence *within* that cohort, not
  the ability to pick the cohort in advance. That limitation is stated in the artifact.
- No threshold is chosen after the fact; the decile table is reported whole.
