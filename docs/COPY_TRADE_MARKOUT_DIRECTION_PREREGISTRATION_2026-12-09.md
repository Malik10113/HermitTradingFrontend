# Markout direction model — pre-registration (2026-12-09)

> Written before the run. The anticipation model showed a cohort taker fill is predictable in time
> (pooled out-of-fold AUC 0.93), but time is not enough: a copier must also know whether the move
> that follows the fill is worth taking. This registration tests whether it is.

## Question

Among cohort A taker fills, can the **sign of the 30 s markout** be predicted from pre-fill public
state? A model that only says "a fill is coming" tells you when to look; a model that also says
"this one continues" tells you when to act.

## Design (frozen)

- Universe: cohort A taker fills from the event panel with a non-null `markout_bp_30s`.
- Label: `1` when `markout_bp_30s > +1 bp`, `0` when `< −1 bp`; rows with `|markout| ≤ 1 bp` are
  **indeterminate and dropped** (they are noise around zero, not a side).
- Features: the ten pre-fill features from the anticipation registration
  (`trail_flow_60s`, `trail_flow_300s`, `secs_since_cohort_fill`, `fills_60s`, `price`,
  `price_delta_60s`, `phase_code`, `time_to_kickoff_s`, `spread_proxy`, `maker_share_token_30m`)
  plus `league` one-hot (top 8 leagues, rest `other`). No post-fill column may enter.
- Model and split: identical to the anticipation registration (L2 logistic regression, `C = 1.0`,
  200 iterations, standardisation on the training fold, walk-forward over the last 6 months, pooled
  out-of-fold predictions, deterministic start).

## Acceptance (fixed before looking)

- **Directional** if pooled out-of-fold AUC ≥ 0.55 **and** the mean `markout_bp_30s` is monotone in
  predicted decile (Spearman ≥ 0.8 between decile index and decile mean) **and** the top decile's
  mean markout exceeds the overall mean with a 5% stationary block-bootstrap interval (block 20,
  2,000 resamples, seed 20261209) that excludes zero.
- **Not directional** otherwise. Then copying is a coin flip on direction and the programme says so;
  no threshold search follows.

## What is deliberately not tested

- No side prediction: the panel holds BUY legs only, so "which way will the wallet trade" needs a
  rebuilt panel with both sides and its own registration.
- No costed PnL: the capture curve already prices the delay, and combining the two into a strategy
  test is a separate registration with a holdout.
- No threshold tuning: the decile analysis is descriptive, and reporting "the best decile" without
  the pre-registered monotonicity and interval checks would be the selection error this programme is
  trying to stop.
