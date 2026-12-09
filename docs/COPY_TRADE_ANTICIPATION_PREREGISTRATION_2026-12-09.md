# Anticipation model — pre-registration (2026-12-09)

> Written before the run. Question: **is a cohort taker fill predictable from public pre-fill
> state?** Predicting it is the only way to capture more than the ~36% of the 30 s move that
> survives a 5 s copy delay (see `docs/COPY_TRADE_ROLE_CAPTURE_RESULTS_2026-12-09.md`).

## Design (frozen)

- **Positives.** Cohort A taker fills (`role == "taker"`) from the event panel. The prediction
  instant is `fill_ts − 5 s`; features use only data strictly before that instant.
- **Negatives.** For each positive, four buckets sampled deterministically (seed `20261209`) on the
  same token, at least 60 s away from any cohort fill on that token. A negative bucket is dropped
  (not replaced) if a cohort fill occurs within its own 5 s prediction window.
- **Case-control ratio** 1:4. Because the ratio is not the population base rate, the reported
  Brier skill is computed on the sampled set and **is not** a calibrated probability; AUC and lift
  are the primary statistics.

## Features (all computable at the prediction instant, causal)

`trail_flow_60s`, `trail_flow_300s` (cohort signed notional on that token, USD),
`secs_since_cohort_fill`, `fills_60s`, `price` (last print), `price_delta_60s` (last print minus the
last print at least 60 s earlier, null if none), `phase_code` (stable mapping of `phase`),
`time_to_kickoff_s`, `spread_proxy` (absolute difference of the token's last two distinct print
prices divided by `price`, null with fewer than two distinct prices), `maker_share_token_30m`.

## Model and split (frozen)

- L2-regularised logistic regression in numpy (no new dependency), features standardised on the
  training fold only, `C = 1.0`, 200 iterations, deterministic initialisation.
- Walk-forward by month: for each of the last 6 months with ≥ 2,000 positives, train on all earlier
  months and test on that month. Pool the out-of-fold predictions.
- Report: pooled AUC, per-month AUC, Brier skill against the training base rate, calibration slope
  and intercept, and lift in the top decile.

## Acceptance (fixed before looking)

- **Predictable** if pooled out-of-fold AUC ≥ 0.60 **and** Brier skill > 0 **and** at least 4 of the
  6 test months have AUC ≥ 0.55.
- **Not predictable** otherwise. Then "act before the top trader" is not reachable from public
  pre-fill state, and the programme reports that and stops the anticipation line.
- No feature may be added after seeing the AUC. A second model is a new registration.

## Limits stated now

- Case-control sampling makes absolute probabilities meaningless; only ranking and skill are read.
- The tape is whole-second; "5 s before" is one to five seconds before, not sub-second.
- A positive result here says the fill is predictable, **not** that acting on it is profitable:
  the costed evaluation is a separate, later measurement with its own registration.
