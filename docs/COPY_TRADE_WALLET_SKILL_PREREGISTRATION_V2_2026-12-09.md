# Wallet-level skill persistence v2 — pre-registration (2026-12-09)

> Supersedes v1, which ran and returned `not_persistent` **mechanically**: 64.8% of 30 s markouts are
> exactly 0 bp (81.4% at 5 s, 41.4% at 300 s), so every decile median was 0 and the Spearman was
> undefined. v1 tested the metric, not the hypothesis. v2 changes the horizon and the statistic and
> re-asks the same question.

## Changes from v1 (only these)

1. **Horizon 300 s** instead of 30 s, because it has the lowest zero share (41.4%).
2. **Statistic: winsorised mean** (1%/99% within each decile) as the headline, with the **hit rate
   among non-zero movers** as a second, zero-inflated-robust check. Medians are reported for
   reference only and are not used in the verdict.
3. Everything else is unchanged: trailing score = notional-weighted mean of `markout_bp_300s` over
   the wallet's taker fills in `[t − 30 d, t)`, clipped to ±5,000 bp, requiring ≥ 20 prior fills;
   deciles by score; cohort A taker fills; strictly causal.

## Acceptance (fixed before fitting)

- **Persistent** if Spearman(decile index, winsorised mean) ≥ 0.8 **and** the top-minus-bottom
  difference in winsorised mean is positive with a 5% stationary block-bootstrap interval (block 20,
  2,000 resamples, seed 20261209) excluding zero **and** the hit rate among movers is non-decreasing
  from the bottom to the top decile.
- **Not persistent** otherwise.
- **Metric unusable** if more than 60% of the scoreable 300 s markouts are zero; then no verdict is
  recorded and the metric itself is the finding.

## Why this is a defect repair, not a re-roll

The change is declared before fitting, addresses a pathology (median of a zero-inflated series), and
can only make the test *harder* to pass in one direction: a winsorised mean is noisier than a median
but not sign-flippable, and the hit-rate condition is an additional constraint. No threshold, window
or feature family is searched.
