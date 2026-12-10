# Anticipation model — pre-registration v2 (2026-12-10)

> Written before any v2 number is produced. Supersedes
> [`COPY_TRADE_ANTICIPATION_PREREGISTRATION_2026-12-09.md`](COPY_TRADE_ANTICIPATION_PREREGISTRATION_2026-12-09.md),
> which stays on disk unedited as history. Not a profitability, tradeability or significance claim.

## Why a v2 exists

The audit (`docs/COPY_TRADE_AUDIT_2026-12-10.md`, item A3) found label leakage in the v1 sampling.
v1 required every **negative** bucket to be at least 60 s from any cohort fill on its token, but
placed no such condition on **positives**. Three registered features measure exactly that window
before the prediction instant (`fills_60s`, `trail_flow_60s`, `secs_since_cohort_fill`): for every
negative they are 0, 0 and ≥ 55 s by construction, while a positive that follows another cohort
fill can show 1 s, so the classes are separable by the sampling rule rather than by market state.
Any v1 AUC is therefore not a measurement of predictability. No v1 result was published.

## The one change

- **Matched positives.** A cohort taker fill at second `t` on token `k` is a positive only if no
  *other* cohort fill (any role) on `k` has a timestamp in `[t − 60 s, t)`. Other fills in the
  same second `t` do not disqualify it (they are not visible before the prediction instant
  `t − 5 s`). The 60 s is the same `EXCLUSION_SECONDS` constant the negatives use.
- **Negatives** are unchanged in rule and ratio (1:4, seed `20261209`), but are drawn for the
  matched positives only, so the seeded draws differ from v1.
- The artifact records the number of taker fills before matching, the number kept and the number
  dropped by the matching rule. Schema `copy_trade_anticipation_v2`.

## Unchanged from v1

Prediction instant, feature list and definitions, model (L2 logistic, `C = 1.0`, 200 iterations),
walk-forward split (last 6 months with ≥ 2,000 positives, counted after matching), reported
statistics, and the acceptance rule (pooled AUC ≥ 0.60 **and** Brier skill > 0 **and** ≥ 4 of 6
test months with AUC ≥ 0.55). No feature is added or removed.

## What the v2 question now means

Matching narrows the population: v2 asks whether an **isolated** cohort taker fill (one not
preceded by another cohort fill within a minute) is predictable from public pre-fill state.
`fills_60s` and `trail_flow_60s` are constant (zero) for both classes and carry no information;
they stay in the design matrix because the feature list is frozen, and the standardisation must
tolerate a zero-variance column rather than drop it silently.

## Limits stated now

- Fills inside a burst are out of scope for v2; a burst-level question is a new registration.
- Case-control sampling makes absolute probabilities meaningless; only ranking and skill are read.
- The tape is whole-second; "5 s before" is one to five seconds before.
