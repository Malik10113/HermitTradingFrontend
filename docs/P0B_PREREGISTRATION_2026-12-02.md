# P0-b pre-registration — 2026-12-02

This document is frozen **before** the pre-registered walk-forward run is
executed. The machine contract it describes is
[`docs/p0b_preregistration.json`](p0b_preregistration.json); where this prose and
that file disagree, the file is the contract and this prose is corrected.

## Pre-run amendment — 2026-12-02

Before the pre-registered run was executed and before any verdict was computed,
two things were added to this registration: the **reference distribution** the
verdict's p-values are read from (§ *Reference distribution*), and the
**not-evaluable placeholder** rule that keeps an unevaluable hypothesis in the
registered family. No run output existed, no statistical result had been seen,
and nothing about the hypotheses, the baseline, the holdout months, α, the
horizon, the decision delay or the overlap correction changed. The amendment
therefore precedes the evidence it constrains; it is a pre-run tightening, not a
post-hoc adjustment. The machine document's schema version is
`walkforward_preregistration_v2` to carry the new block, so the canonical hash
below is the amended one.

## Registered hypotheses

Both hypotheses are **two-sided** and share one baseline, one metric and one
horizon:

| Id | Cohort | Baseline | Metric |
|---|---|---|---|
| `p0b-a2` | `a2_scalable_sharp` | `active_10k` | `paired_month_mean_roi_diff` |
| `p0b-a3` | `a3_whale_sharp` | `active_10k` | `paired_month_mean_roi_diff` |

Registered parameters, identical for both:

- horizon: **2 months** forward return per observation;
- decision delay: **7 days** between the signal month end and the position;
- family: `primary`.

Document-level (not per hypothesis), also registered:

- reference distribution: **two-sided Student-t**, `df = n_months − 1`
  (see § *Reference distribution*).

`paired_month_mean_roi_diff` is the mean, across shared months, of the
within-month difference in mean forward ROI between the cohort and the
baseline. The month is the observation, not the row.

## Evaluation window

Holdout month ends, in order:

`2026-01, 2026-02, 2026-03, 2026-04, 2026-05, 2026-06, 2026-07, 2026-08,
2026-09, 2026-10`

## Multiplicity and overlap

- Multiplicity: **Holm–Bonferroni**, family `primary`, **α = 0.05**. The family
  contains exactly the two hypotheses above.
- Overlap: **Newey–West HAC**, **lag 1**, because consecutive 2-month forward
  windows share a month.

## Reference distribution

The verdict reads its p-values from a **two-sided Student-t tail** with
`df = n_months − 1`, where `n_months` is the number of shared holdout months that
enter that hypothesis' paired sample. This is registered, not chosen at reporting
time:

```json
"reference": { "distribution": "student_t", "df": "n_minus_1" }
```

These are **not** normal tails. A normal approximation with ten observations per
hypothesis and an estimated variance is the wrong reference: it understates the
tail, and switching to it (or to `df = n`) after seeing a t-statistic would be a
different test with a different error rate. `t_stat` itself is the Newey–West
paired statistic described above; only the tail that converts it to a p-value is
registered here.

## Decision rule

For each hypothesis in the primary family:

- **Reject the null** only when its Holm-adjusted two-sided p-value is
  ≤ 0.05. The p-value is the two-sided Student-t tail of the paired t-statistic
  with `df = n_months − 1` (§ *Reference distribution*).
- Otherwise the outcome is **`fail_to_reject`**. This is not evidence that the
  cohorts are equivalent; it is the absence of evidence at this sample size.
- Fewer than the statistics module's `min_months` (6) shared holdout months
  makes the hypothesis **`not_evaluable`**. It is **never recorded as a zero**
  and **never dropped from the family**: an unevaluable hypothesis keeps its
  place in the correction with a placeholder value of **`p = 1.0`**, so the
  corrected family size is always the two registered hypotheses and the other
  hypothesis' adjusted p-value is never computed against a shrunken family. The
  placeholder is a correction device only: the hypothesis is reported as
  `not_evaluable` with its reason, and its own `p_raw`, `p_adjusted` and
  `reject` stay `null`. It is not a measured p-value and must not be read as
  one.

A registered holdout month that has **no forward row** is not a refusal and not a
number: it is named in `verdict.missing_forward_month_ends`, stays in
`verdict.holdout_month_ends`, is excluded from `evaluated_month_ends` and from
every hypothesis' `paired_month_ends`, and is **never imputed** with a zero, a
mean or a fill. `n_months` counts only the observed shared months, so an empty
month-end can only push a hypothesis toward `not_evaluable`; it can never enter a
statistic.

No other rule may be substituted after the fact. Adding a cohort, dropping a
month, widening α or shortening the horizon would be a different registration
with a different hash.

## Evaluability and honesty limits

- The holdout is a **pre-committed evaluation window**, not data the cohort
  thresholds never saw. Those thresholds were developed on the same tape, so a
  positive result here is compatible with the selection rule having overfit the
  development months.
- A genuine out-of-sample test needs months **after 2026-10**, which do not
  exist in this dataset at registration time.
- The ten months above are the only evidence admitted to the decision. Any
  visualisation over other months is descriptive.

## What is not in the family

No ablation (horizon, delay or threshold variants), no secondary cohort and no
component/feature test enters the pre-registered family. They may be reported,
but they stay **descriptive** and cannot reject a hypothesis or change the
registered verdict.

## Canonical hash

The registration hash covers the canonical JSON form (sorted keys, no
whitespace, UTF-8, `NaN`/`Infinity` forbidden), so key order and file
formatting do not change it while any semantic edit does.

```
sha256:0262a30190704bbbdc1f158df0fd9de22a6d4e7e361125f5a3b45e4286f9c5c0
```

Recompute it from the repository root:

```bash
uv run python -c "
from backend.data.factors.preregistration import load_preregistration, preregistration_hash
spec = load_preregistration('docs/p0b_preregistration.json')
print('sha256:' + preregistration_hash(spec))
"
```

`load_preregistration` shape-checks the document; the runner supplies the cohort
vocabulary to `validate_preregistration(spec, allowed_cohorts=...)`.

## Not a claim

Nothing in this document or in the resulting run says that either cohort
"works", is skill-based, or is tradeable. It reports a historical paired
difference and how confidently the pre-registered procedure can rule out
chance, over a window that is fixed in advance.
