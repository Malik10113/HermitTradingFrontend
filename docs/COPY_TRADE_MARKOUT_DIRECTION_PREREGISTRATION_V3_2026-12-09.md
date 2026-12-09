# Markout direction model v3 — pre-registration (2026-12-09)

> Supersedes v2. v2 ran and returned **not directional** (AUC 0.5646, decile Spearman −0.82), but two
> defects make that number uninterpretable as evidence: `m0_price` — the markout's own anchor — was
> in the feature set, and the registered decile statistic is a mean of a fat-tailed distribution
> (per-row markout from −215,000 bp to +990,000 bp). v3 removes both and re-asks the same question.

## Changes from v2 (only these)

1. **`m0_price` is removed** from the features. Every remaining feature is strictly pre-fill.
2. **Deciles use the median**, and the top-decile test uses a **winsorised mean** (1%/99% per-month
   clipping) so one 990,000 bp fill cannot set the sign. Both are reported.
3. Everything else is unchanged: label boundaries (±1 bp), L2 logistic (`C = 1.0`, 200 iterations,
   training-fold standardisation, zero start), walk-forward over the last six months with ≥2,000
   positives, pooled out-of-fold scores.

## Acceptance (fixed before fitting)

- **Directional** if pooled AUC ≥ 0.55 **and** Spearman between decile index and decile **median**
  ≥ 0.8 **and** the top-decile winsorised mean exceeds the overall winsorised mean with a 5%
  stationary block-bootstrap interval (block 20, 2,000 resamples, seed 20261209) excluding zero.
- **Not directional** otherwise. v2's result stands as the (leaky) upper bound; v3 is the clean
  estimate, and if v3 fails the direction question is closed for this feature set.

## Why this is not a re-roll

The change is a **defect repair declared before fitting**: removing an anchor that is part of the
label's definition can only lower the AUC, and switching mean to median addresses a statistical
pathology that inverted the deciles. No threshold, feature family or split is being searched. If a
future session wants a different feature set, that is a new registration with its own holdout.
