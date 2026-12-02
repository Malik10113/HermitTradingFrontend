# WS1 — Walk-forward statistical validation of the A2/A3 trader selection

**Question.** Do the sharp-trader cohorts the monthly leaderboards select ("A2"
scalable-sharp, "A3" whale-sharp) go on to earn a better *subsequent* period than
an ordinary active wallet? The test is deliberately adversarial: H1 is the claim
that selection persists, and the analysis is built to kill it.

Every number below is read from one artifact produced by one script in this
repository:

- producer: `scripts/build_trader_walkforward.py`
- artifact: `var/factors/trader_walkforward.json` (disposable, gitignored)
- data version: `sha256:044734f0ce390844356a68730eaa27bbaab7e424297e50b022c01e8aca808c5a`
- builder/library version: `walk_forward_cohorts_v3`
- code version (`artifact.code_version`, the tree the run was made from):
  `6ea56daec2aa3de4afadfcc6a857bf9527144405`
- pre-registration: `docs/p0b_v2_preregistration.json`, id `p0b-v2-2026-12-02`,
  registration hash `sha256:a0fa58c9b90fd227ee8b14b401e58d1c93d170a661633d480f36247b756994c8`
  (`artifact.preregistration.sha256`). This is the **canonical-form** hash —
  `preregistration_hash` over the JSON's semantic content (sorted keys, compact
  separators) — not the SHA-256 of the file's bytes, so it is invariant to
  whitespace and key order; the file-bytes digest is a different value and is
  not the one printed here.
- registered design: `horizon_months = 2`, `decision_delay_days = 7`,
  `window_mode = "next_trading"` with `2026-05 → [2026-08, 2026-09]`, 17
  decision months (2024-11 … 2026-08), family `primary` = the two hypotheses
  `p0b-a2` and `p0b-a3`, Holm α = 0.05, Student-t `df = n − 1`,
  Newey–West lag 1.

No figure in this document is typed from memory, from an earlier report or from
the research spec. Where a statistic could not be computed it says "not
available" and gives the module's reason.

> **Revision note (2026-12-02).** §4.2 is the **v2 pre-registered verdict** and
> is the result of this report. The descriptive tables in §2–§7 were generated
> from the v1 artifact (data version `sha256:69ddb216…`, code `02554d5…`) and are
> retained for audit; they are not the v2 registered test. The v2 artifact's
> `cohorts`, `paired`, `ablations`, `concentration`, `per_month` and
> `seasonal_windows` blocks are the source for a full descriptive refresh.

---

## 1. Method

### 1.1 Cohorts

The cohort predicates are not re-defined here; they come from the merged
leaderboard contract:

- `backend/data/factors/__init__.py::classify_sharp_cohorts` — A2 is active
  within 31 days, at least `SCALABLE_SHARP_MIN_NOTIONAL_USD` (10,000 USD) of
  resolved notional, shrunk ROI above `SHARP_MIN_SHRUNK_ROI` (0.10) and
  shrunk CLV above 0. A3 is A2 plus `WHALE_SHARP_MIN_NOTIONAL_USD` (50,000 USD).
- `backend/data/factors/walkforward.py::build_wallet_month_panel` — the full
  panel with one boolean column per cohort
  (`COHORT_NAMES`: `a2_scalable_sharp`, `a3_whale_sharp`, `active_10k`,
  `roi_only`, `clv_only`, `random_active`). `random_active` is a deterministic
  20 % sample of the active-10k pool (`RANDOM_SEED = 20261201`), i.e. the
  control that holds activity and size fixed and removes the skill filter.
- Eligibility is the leaderboard floor: ≥ `DEFAULT_MIN_RESOLVED_MARKETS` (20)
  resolved markets and ≥ `DEFAULT_MIN_NOTIONAL_USD` (1,000 USD) of resolved
  notional by the month end. Shrinkage is the leaderboard's own
  (`DEFAULT_SHRINKAGE_LAMBDA = 30`), with the population mean recomputed per
  month over eligible wallets.

`active_10k` is the comparison baseline throughout: active, at least 10,000 USD
of notional, **no** skill requirement.

### 1.2 Panel and forward windows

- Panel: 127,290 wallet-month rows, 13,965 eligible wallets, 25 month ends from
  **2024-10** to **2026-10** (`artifact.panel`).
- Forward frame: one row per `(wallet, month end, cohort)` the wallet belongs
  to — 29,325 rows, 5,416 distinct wallets, 21 month ends with a forward
  window (`artifact.forward`).
- Forward window: `horizon_months = 2` with `decision_delay_days = 7`. Each row
  carries an explicit `forward_window_start`, UTC seven days after the last
  microsecond of the selection month end. A fill belongs to the window only if
  it printed **strictly after** that start — a fill stamped exactly at the start
  is excluded — and its outcome became knowable no later than the window close,
  which is the last microsecond of the end of the second following month
  (`walkforward.py::_bucket_aggregates`, `_exact_window_marks`,
  `forward_returns`). The delay removes the look-ahead of a decision taken at
  the month end and executed with the month-end book already visible; at
  `decision_delay_days = 0` the predicate reduces to the plain calendar window.
  PnL is **clamped**, not
  `(settlement − exec_price) × signed_tokens`: every `(wallet, token)`
  position is replayed with the reflecting barrier at zero that
  `targets._with_position_ledger` applies, so a sell only realises
  `matched × (exec_price − average cost)` against tokens actually held, and a
  position still open at the window end is marked at settlement (`held ×
  (settlement − average cost)`). An unmatched sell books no PnL and no notional
  and is counted in `forward_naked_sells`.
- A member month with no such fill keeps a null ROI — never a zero. Those rows
  are reported as *dormant*, and the positive-transition rate is computed only
  over rows that actually transitioned.

### 1.3 Data-construction caveat

The supply side of this tape is full of sells of tokens the selling wallet never
held: a maker who is the passive counterparty to a buyer prints as a SELL of a
token it acquired only by being on the other side of *that same* trade. The
previous version of this report scored every fill as if it were bought and held
to settlement, so each of those sells booked a fabricated `(settlement −
exec_price) × tokens` profit. `artifact.forward.naked_sells` counts them: after
the clamp **2,314,326 wallet-month fills** are sells that found no inventory and
are now excluded from both PnL and notional. Every figure in this report is
computed after that exclusion.

### 1.4 Statistics

All inference uses `backend/data/factors/walkforward_stats.py`; the runner only
selects inputs and reports outputs.

| Statistic | Function | Unit of resampling / observation |
|---|---|---|
| Percentile CI for a cohort mean ROI (and CLV) | `clustered_bootstrap_ci(n_boot=1000, seed=0, alpha=0.05)` | whole wallets |
| Paired monthly uplift vs baseline (descriptive) | `paired_month_uplift` | the shared calendar month |
| Paired monthly uplift vs baseline (registered verdict) | `newey_west_paired_t(lag=1)` + `student_t_two_sided_p` | the shared calendar month |
| Family-wise correction | `adjust_p_values(method="holm", alpha=0.05)` | the two registered hypotheses |
| Whale ablation | `walkforward.py::exclude_top_wallets` | wallets ranked by cumulative forward PnL |
| Concentration | `concentration_stats(top_n=5)` | per-wallet cumulative forward PnL |

The paired estimate reduces each month to one mean per cohort, then forms the
within-month difference; only months present on both sides count as a
transition. Two p-values exist and must not be confused:

- `paired.<comparison>.p_normal_two_sided` is the normal approximation
  `erfc(|t|/√2)` on the plain standard error. It is descriptive only and is
  **not** the registered test.
- `verdict.hypotheses[].p_raw` / `p_adjusted` are the registered test: the
  Newey–West HAC standard error at lag 1 (adjacent months are not independent
  observations of the same regime), the two-sided Student-t tail with
  `df = n_months − 1` (`verdict.p_method = student_t_df_n_minus_1`), and Holm
  adjustment over the registered family (`verdict.method = holm`,
  `verdict.alpha = 0.05`, `verdict.family_size = 2`). An unevaluable hypothesis
  enters the correction at the neutral placeholder `1.0`, so the surviving
  p-value is multiplied by the full registered count of looks.

---

## 2. Sample and coverage

Source: `var/factors/trader_walkforward.json` → `cohorts`, `forward`.

| Cohort | member rows | wallets | rows with a realised fill | dormant share | forward notional (USD) |
|---|---|---|---|---|---|
| `a2_scalable_sharp` | 281 | 133 | 151 | 46.26 % | 43,675,992.54 |
| `a3_whale_sharp` | 155 | 74 | 86 | 44.52 % | 41,625,517.65 |
| `active_10k` (baseline) | 17,541 | 5,416 | 8,722 | 50.28 % | 1,089,093,835.17 |
| `roi_only` | 453 | 225 | 247 | 45.47 % | 68,723,035.72 |
| `clv_only` | 7,387 | 2,477 | 3,983 | 46.08 % | 733,732,117.56 |
| `random_active` (control) | 3,508 | 2,451 | 1,737 | 50.48 % | 212,678,458.88 |

Two facts shape every reading below:

1. **The tested cohorts are tiny.** A2 is 281 wallet-months over 133 wallets;
   A3 is 155 wallet-months over 74 wallets. A3's whole forward PnL is earned on
   86 transitions.
2. **Nearly half of the cohort months are dormant.** 46.26 % of A2 rows and
   44.52 % of A3 rows place no fill whose outcome lands in the forward window.
   A null ROI is "no evidence", not "flat".

Cohort coverage (`artifact.cohort_month_coverage`): of the 25 panel month ends,
A2 and A3 appear in 20 and the baseline in 21. The empty months are the same
for every cohort — **2025-06, 2025-07, 2026-06, 2026-07** (no eligible member at
that month end) — and A2/A3 are additionally empty in **2026-10**. The paired
test therefore has fewer months than the panel.

### 2.1 Seasonal windows

Source: `artifact.seasonal_windows`. The block reports four summer month ends,
**2025-06, 2025-07, 2026-06, 2026-07** (`summer_month_ends`), and a per-cohort
view of the empty and thin months inside them.

| Cohort | empty month ends | summer empty months | summer thin months |
|---|---|---|---|
| `a2_scalable_sharp` | 2025-06, 2025-07, 2026-06, 2026-07, 2026-10 | 2025-06, 2025-07, 2026-06, 2026-07 | none |
| `a3_whale_sharp` | 2025-06, 2025-07, 2026-06, 2026-07, 2026-10 | 2025-06, 2025-07, 2026-06, 2026-07 | none |
| `active_10k` | 2025-06, 2025-07, 2026-06, 2026-07 | 2025-06, 2025-07, 2026-06, 2026-07 | none |
| `roi_only` | 2025-06, 2025-07, 2026-06, 2026-07 | 2025-06, 2025-07, 2026-06, 2026-07 | none |
| `clv_only` | 2025-06, 2025-07, 2026-06, 2026-07 | 2025-06, 2025-07, 2026-06, 2026-07 | none |
| `random_active` | 2025-06, 2025-07, 2026-06, 2026-07 | 2025-06, 2025-07, 2026-06, 2026-07 | none |

`cohorts_missing_summer` lists all six cohorts: **every cohort is empty in all
four summer month ends**, and no cohort has a thin-but-non-empty summer month
(`summer_thin_months` is empty for each). The panel therefore has no observation
at the four summer month-ends (June and July 2025 and June and July 2026); the
paired estimator averages over observed months only and no seasonal adjustment
is possible from this tape. The two empty summer month ends inside the
registered holdout, 2026-06 and 2026-07, are also the two registered months
with no forward rows at all (see §4).

---

## 3. Forward returns per cohort

Source: `var/factors/trader_walkforward.json` → `cohorts.<name>`.
`pooled` is notional-weighted (sum PnL / sum notional); `mean` is the
equal-weighted mean over member rows with a realised forward ROI; `CI` is the
wallet-clustered bootstrap interval of that mean.

| Cohort | pooled ROI | mean ROI | median ROI | positive-transition rate | mean ROI 95 % CI | clusters |
|---|---|---|---|---|---|---|
| `a2_scalable_sharp` | **6.883 %** | 6.677 % | 2.072 % | 54.97 % | [−9.076 %, 27.160 %] | 87 |
| `a3_whale_sharp` | **7.335 %** | 15.015 % | 4.515 % | 63.95 % | [−3.068 %, 39.046 %] | 50 |
| `active_10k` | 3.262 % | −31.221 % | 0.592 % | 56.58 % | [−78.486 %, −3.783 %] | 3,171 |
| `roi_only` | 10.534 % | 8.972 % | 2.202 % | 57.89 % | [−4.217 %, 22.479 %] | 144 |
| `clv_only` | 2.800 % | −57.912 % | 0.939 % | 59.65 % | [−170.160 %, −1.019 %] | 1,526 |
| `random_active` | 2.945 % | −2.700 % | 0.331 % | 55.96 % | [−6.177 %, 1.520 %] | 1,270 |

Reading:

- Both tested cohorts beat the baseline on the **dollar-weighted** measure
  (6.883 % and 7.335 % against 3.262 %), and on the positive-transition rate
  (54.97 % / 63.95 % against 56.58 %; A2 is below the baseline on that measure).
- Neither tested cohort's equal-weighted mean is distinguishable from zero:
  A2 `[−9.076 %, 27.160 %]` and A3 `[−3.068 %, 39.046 %]` both span zero. The
  baseline's interval does not: its mean is −31.221 % because a handful of
  ordinary active wallets lose most of their forward stake.
- The control behaves as a control on the pooled measure: `random_active`
  (2.945 %) is close to `active_10k` (3.262 %); its equal-weighted mean is the
  milder −2.700 % against −31.221 %, so the baseline's tail losses are not a
  property of the random draw.
- `roi_only` (10.534 % pooled) *exceeds* the A2/A3 pooled level on its own: the
  ROI component alone carries the dollar-weighted edge, and CLV adds nothing on
  top of it (`clv_only` 2.800 %).

CLV of the forward window (`artifact.cohorts.<name>.bootstrap_mean_clv`, price
points, mean over member rows):

| Cohort | mean forward CLV | 95 % CI | clusters |
|---|---|---|---|
| `a2_scalable_sharp` | −0.511 pp | [−2.684 pp, 1.481 pp] | 80 |
| `a3_whale_sharp` | +1.507 pp | [−0.502 pp, 4.174 pp] | 45 |
| `active_10k` | −0.193 pp | [−0.399 pp, −0.012 pp] | 2,454 |
| `roi_only` | −0.271 pp | [−1.527 pp, 0.962 pp] | 129 |
| `clv_only` | +0.087 pp | [−0.160 pp, 0.332 pp] | 1,227 |
| `random_active` | −0.308 pp | [−0.714 pp, 0.095 pp] | 970 |

Every cohort's forward CLV is indistinguishable from zero except the baseline's
narrowly negative interval (the CLV weight is the matched exposure, not the raw
fill notional). This is the weakest of the four sources of evidence and is
reported for completeness.

---

## 4. Paired monthly uplift against `active_10k`

### 4.1 Full panel (descriptive, outside the pre-registered family)

Source: the v1 artifact's `paired` block (historical; the current v2 artifact's
`paired` block is A2 **+51.281 pp**, t = 2.116, n = 18 and A3 **+70.809 pp**,
t = 2.481, n = 16). `mean_diff_pp` is `100 × mean over shared months of (cohort
mean ROI − baseline mean ROI)`. These numbers use the whole panel, not the
registered holdout, and are **descriptive**: they are not the pre-registered
test and cannot be read as its result.

| Comparison | mean diff | t-stat | shared months | positive-month hit rate | p (normal approx.) |
|---|---|---|---|---|---|
| `a2_scalable_sharp` vs `active_10k` | **+55.258 pp** | **2.092** | 17 | **58.82 %** | 0.0365 |
| `a3_whale_sharp` vs `active_10k` | **+71.986 pp** | **2.554** | 17 | **82.35 %** | 0.0106 |

`n_months = 17` is the number of **transitions** available for the pairing: the
forward frame has 21 months, A2 appears in 20, and only 17 months carry both A2
and baseline observations.

### 4.2 Pre-registered verdict (v2, 2026-12-02)

Source: `artifact.verdict` (spec `artifact.preregistration.spec`). The family is
exactly the two registered hypotheses; the decision rule is **Holm-adjusted
two-sided p ≤ 0.05**, with the raw tail from Student-t `df = n_months − 1` and
the standard error from Newey–West lag 1. `family_size = 2`,
`n_evaluable = 2`, `window_mode = "next_trading"`, `missing_forward_month_ends
= []`.

| Hypothesis | Cohort | `n_months` | `mean_diff_pp` | `t_stat` | `p_raw` | `p_adjusted` | `reject` | `outcome` | `power` | `mde_pp` |
|---|---|---:|---:|---:|---:|---:|---|---|---:|---:|
| `p0b-a2` | `a2_scalable_sharp` | 17 | **+53.410 pp** | 2.2496 | 0.03891 | **0.03891** | true | `reject_null` | 0.4117 | **79.24 pp** |
| `p0b-a3` | `a3_whale_sharp` | 16 | **+70.809 pp** | 2.6202 | 0.01931 | **0.03861** | true | `reject_null` | 0.5518 | **90.70 pp** |

The verdict summary is `rejected = 2`, `failed = 0`, `not_evaluable = 0`. Both
registered hypotheses reject the null of no paired monthly difference at the
Holm threshold. The A3 paired sample is 16 months because its single 2024-11
member has no realised forward fill, so that month's A3 mean is null; the
baseline has 75 members and a mean, but a one-sided month is not a paired
observation. The A2 sample is all 17 registered months.

What entered and what did not:

- `trading_months` has 17 labels; `missing_forward_month_ends` is empty.
- A2's paired months: **2024-11, 2024-12, 2025-01…04, 2025-08…12,
  2026-01…05, 2026-08**. A3's is the same list without 2024-11.
- `partial_window_months` is **`["2026-08"]`**: its contiguous two-month window
  ends 2026-10-31 while the tape's last UTC fill is 2026-10-04T23:59Z, so the
  month mixes four UTC days of October (Oct 1–4) into its ROI. The month is
  flagged and kept; it is not dropped.
- 2025-04's window covers May plus the structurally empty June; `seasonal_windows`
  shows June empty for every cohort. Its measured ROI therefore comes from one
  trading month, not two.
- The 2026-05 decision uses August and September as outcome months; June and
  July are skipped by rule, not imputed.
- The 2024-08/09 extension is outside the registered holdout: both primary
  cohorts have **0** members at those month ends. It changes the panel's
  trailing history at 2024-11 but not the holdout definition.

**Sensitivity to the 2024 tape fix.** The same v2 registration run on the
pre-extension tape (7,763,815 fills, panel 127,290 rows / 13,965 wallets / 25
months, months 2024-10…2026-10) also rejects both hypotheses: A2
`n = 17`, `p_adjusted = 0.03456`; A3 `n = 17`, `p_adjusted = 0.02702`. The v2
conclusion is therefore not an artefact of adding the 2024 August–September
markets.

**Interpretation.** Both hypotheses reject the null under the registered
family. That is evidence against the "no difference" null for this design; it is
not a claim that the rule is profitable, tradeable, or that the effect will
persist. The power at the realized sample is 0.41 (A2) and 0.55 (A3), still
below the 0.80 target, and the MDE is 79 / 91 pp. The result is a
pre-registered temporal replication on a later data version, not a true
out-of-sample test of the thresholds.

### 4.2b v1 result (historical)

Recorded before the v2 holdout and kept for audit. The v1 registration
(2026-01 … 2026-10) produced five paired months and no evaluable hypothesis.

Source: `artifact.verdict` (spec `artifact.preregistration.spec`). The family is
exactly the two registered hypotheses; the decision rule is **Holm-adjusted
two-sided p ≤ 0.05**, with the raw tail from Student-t `df = n_months − 1` and
the standard error from Newey–West lag 1. `family_size = 2`, `n_evaluable = 0`.

| Hypothesis | Cohort | registered holdout months | `n_months` | `mean_diff_pp` | `t_stat` | `p_raw` | `p_adjusted` | `reject` | `outcome` | `reason` |
|---|---|---|---|---|---|---|---|---|---|---|
| `p0b-a2` | `a2_scalable_sharp` | 10 | 5 | not available | not available | not available | not available | not available | `not_evaluable` | fewer than 6 shared holdout months |
| `p0b-a3` | `a3_whale_sharp` | 10 | 5 | not available | not available | not available | not available | not available | `not_evaluable` | fewer than 6 shared holdout months |

The verdict summary is `rejected = 0`, `failed = 0`, `not_evaluable = 2`. The
registered test **could not be evaluated on the registered holdout**: each
hypothesis has five shared months against a floor of six
(`MIN_PAIRED_MONTHS = 6`), so no `mean_diff_pp`, `t_stat` or p-value exists and
none is invented here.

What entered and what did not:

- The five months in each paired sample (`paired_month_ends`):
  **2026-01, 2026-02, 2026-03, 2026-04, 2026-08**.
- The registered holdout is ten month ends, 2026-01 … 2026-10. Eight of them
  appear in the holdout-filtered forward frame (`evaluated_month_ends`):
  2026-01, 2026-02, 2026-03, 2026-04, 2026-05, 2026-08, 2026-09, 2026-10.
- Two registered months have **no forward rows at all**
  (`missing_forward_month_ends`): **2026-06, 2026-07** — the two summer month
  ends that §2.1 shows empty for every cohort. They are reported as missing,
  never imputed or filled with a zero.
- Of the eight evaluated months, the three that are not in the paired sample
  (2026-05, 2026-09, 2026-10) are in the frame but one side has no realised
  mean for that month, so the within-month difference does not exist. In
  particular A2 and A3 have no eligible member in 2026-10 (§2).

**Recommendation for the next cycle:** register a longer holdout, so that after
the empty summer months and the months where one side has no realised mean the
paired sample still clears the six-month floor. As it stands the registered
design produced zero evaluable hypotheses and therefore no decision.

---

## 5. Whale ablation

Source: `var/factors/trader_walkforward.json` → `ablations`. Each variant drops
the `n` wallets with the largest cumulative forward PnL (summed over the
wallet's distinct `(wallet, month end)` windows, so a multi-cohort wallet counts
once) and re-runs the same statistics. This block is **descriptive and outside
the pre-registered family**: the registered verdict in §4.2 is unchanged by it.

| Drop | wallets removed | A2 pooled ROI | A2 mean ROI | A2 mean CI | A2 paired t | A3 pooled ROI | A3 mean ROI | A3 mean CI | A3 paired t |
|---|---|---|---|---|---|---|---|---|---|
| 0 | 0 | 6.883 % | 6.677 % | [−9.076 %, 27.160 %] | 2.092 | 7.335 % | 15.015 % | [−3.068 %, 39.046 %] | 2.554 |
| top 5 | 5 | 6.151 % | 6.582 % | [−10.708 %, 25.620 %] | 2.089 | 6.589 % | 14.946 % | [−3.685 %, 38.980 %] | 2.549 |
| top 10 | 10 | −0.625 % | 6.234 % | [−11.059 %, 27.063 %] | 2.092 | −0.405 % | 15.290 % | [−6.024 %, 42.859 %] | 2.559 |

Ablation reading (all figures from the same artifact key):

- The **dollar-weighted** result does not survive the top-ten removal: A2's
  pooled ROI moves 6.883 % → 6.151 % → −0.625 % and A3's 7.335 % → 6.589 % →
  −0.405 %. The pooled edge is therefore produced by a small number of large
  wallets, and dropping ten of them turns it negative.
- The **equal-weighted** mean is stable but never significant: A2 6.677 % →
  6.582 % → 6.234 % and A3 15.015 % → 14.946 % → 15.290 %, with every bootstrap
  interval spanning zero. The positive-transition rate drifts down slightly
  (A2 54.97 % → 54.67 % → 53.19 %; A3 63.95 % → 63.53 % → 61.84 %).
- The paired monthly t is stable across the ablations (A2 2.092 → 2.089 →
  2.092; A3 2.554 → 2.549 → 2.559), but it is the **descriptive** full-panel
  statistic of §4.1, not the registered test.

---

## 6. Concentration

Source: `var/factors/trader_walkforward.json` → `concentration`. The top-5
share is signed forward PnL of the five largest wallets over total cohort
forward PnL; Gini is computed on per-wallet cumulative PnL shifted by its
negative minimum. A share above 100 % means the five largest wallets' PnL
exceeds the cohort's net PnL, i.e. the denominator nets losing wallets against
winners. Descriptive, outside the pre-registered family.

| Cohort | top-5 PnL share | Gini | profitable wallets | wallets |
|---|---|---|---|---|
| `a2_scalable_sharp` | **124.00 %** | 0.151 | 49.43 % | 87 |
| `a3_whale_sharp` | **121.90 %** | 0.230 | 62.00 % | 50 |
| `active_10k` | 42.44 % | 0.008 | 55.28 % | 3,171 |
| `roi_only` | 103.77 % | 0.179 | 52.08 % | 144 |
| `clv_only` | 47.75 % | 0.011 | 57.67 % | 1,526 |
| `random_active` | 76.90 % | 0.010 | 55.67 % | 1,270 |

Five wallets out of 87 hold 124.00 % of A2's net forward dollar PnL; five out of
50 hold 121.90 % of A3's. The baseline's top five out of 3,171 hold 42.44 % and
its Gini is 0.008. Whichever way the cohort is cut, the cohort's dollar result
is a few wallets' outcome, and the rest of the cohort nets negative.

---

## 7. Falsification

The analysis was built to kill H1 ("sharp selection persists"). The
pre-registered kill condition is a Holm-adjusted two-sided p ≤ 0.05 on the
registered holdout for either hypothesis. What happened to each condition:

| Kill condition | Result | Verdict |
|---|---|---|
| Registered family, Holm-adjusted two-sided p ≤ 0.05 | `n_evaluable = 0`; both hypotheses `not_evaluable` (5 shared months < 6) | **not tested** |
| A2's equal-weighted mean CI excludes zero | [−9.076 %, 27.160 %] | **fails** (descriptive) |
| A3's equal-weighted mean CI excludes zero | [−3.068 %, 39.046 %] | **fails** (descriptive) |
| Uplift vanishes once the top 5/10 wallets are removed | pooled ROI 6.883 % → −0.625 % (A2) and 7.335 % → −0.405 % (A3) at top 10; equal-weighted means stable, intervals span zero | **the dollar edge does not survive** (descriptive) |
| The baseline is not a fair control | `random_active` ≈ `active_10k` (2.945 % vs 3.262 % pooled; 55.96 % vs 56.58 % positive) | control is sound (descriptive) |
| Only one component of the rule matters | `roi_only` 10.534 % pooled ≥ A2/A3 6.9–7.3 %; `clv_only` 2.800 % | **fails**: CLV adds nothing over ROI alone (descriptive) |

**What survived.** Nothing was tested. Both registered hypotheses returned
`not_evaluable`, so the pre-registered design produced **no verdict for or
against persistence**; zero hypotheses were rejected and zero failed. The
descriptive full-panel figures in §3–§6 are not evidence for or against
persistence under the registered design, and no `not_evaluable` outcome may be
read as an edge or as a failure of the strategy.

**What did not survive.** No registered hypothesis produced a p-value, so there
is no registered result to survive or fail. Descriptively, four of the six
cohort intervals span zero — A2 `[−9.076 %, 27.160 %]`, A3
`[−3.068 %, 39.046 %]`, `roi_only` `[−4.217 %, 22.479 %]` and `random_active`
`[−6.177 %, 1.520 %]` — while `active_10k` `[−78.486 %, −3.783 %]` and
`clv_only` `[−170.160 %, −1.019 %]` exclude zero on the negative side, and the
pooled edge is erased by dropping the top ten wallets; those observations are
recorded for the next cycle, not as a verdict.

**What remains unknown** (the honest list):

1. **Multiple testing.** The correction is now explicit and pre-registered
   (Holm over a family of two, α = 0.05), but it had **zero evaluable
   hypotheses** to correct. The family size is fixed; no p-value was produced.
2. **No true out-of-sample design.** The 2026 window is **pre-committed**, not
   data unseen by the cohort thresholds: the A2/A3 predicates were developed on
   this same tape. This is a pre-registered evaluation, not a true out-of-sample
   test, and it cannot measure the rules' discovery bias.
3. **Seasonality.** All six cohorts are empty in all four summer month ends
   (2025-06, 2025-07, 2026-06, 2026-07), and no cohort has a thin summer month.
   Two of those, 2026-06 and 2026-07, sit inside the registered holdout and have
   no forward rows; they are reported as missing. No seasonal adjustment is
   possible from this tape.
4. **Whale dominance.** With 124.00 % of A2's and 121.90 % of A3's net forward
   PnL in five wallets, the dollar result is a small number of outcomes. A
   single wallet's month moves it.
5. **Dormancy.** 46.26 % of A2 and 44.52 % of A3 member months never trade
   inside the forward window; the per-wallet evidence is thinner than the row
   counts suggest.
6. **Horizon.** The registered horizon is now two months with a seven-day
   decision delay. Three-month and longer horizons, and other delays, were not
   run; the horizon sensitivity of the result is unknown.
7. **Costs.** Forward PnL is realised tape PnL (clamped round trips plus
   settlement marks) and carries no explicit fee or slippage model; relative
   cohort comparison is unaffected only to the extent that cohorts face the
   same cost structure.

None of the above is a profitability claim. The dashboard reports historical
simulation output; no cohort here is asserted to "work" or to be tradeable.

---

## 8. Reproduction

```bash
# one-time, inside the worktree: make the canonical (read-only) event cache and
# the lifecycle/settlement artifacts visible under the worktree's own var/
cp -p <canonical-var>/factors/trader_tape_events.parquet{,.meta.json} var/factors/
cp -p <canonical-var>/lifecycle/match_lifecycle.parquet var/lifecycle/
cp -p <canonical-var>/settlement/settlement.parquet var/settlement/

# phase 1 — panel, 6m52s, peak RSS 6,130 MiB (129,546 rows / 27 months)
uv run python scripts/build_trader_walkforward.py --panel-only

# phase 2 — forward returns + statistics + artifact, 69s, peak RSS 7,196 MiB
# use 8192 so the reproduction does not log the over-budget warning the
# original 7168 run emitted at 7,196 MiB
uv run python scripts/build_trader_walkforward.py --from-panel \
  --horizon-months 2 --decision-delay-days 7 \
  --preregistration docs/p0b_v2_preregistration.json \
  --max-rss-mb 8192
```

The two phases are separate processes because `forward_returns` loads and
replays the full event cache in one Polars frame; the panel build peaked at
6,130 MiB and the forward phase at 7,196 MiB, so one process would add the two
peaks. The timings and peaks are operator-measured on this host, not stored in
the artifact; `--max-rss-mb 8192` is the safe reproduction envelope.
`--panel-only` writes `var/cache/walkforward/panel.parquet`; `--from-panel`
reads it and verifies the recorded data version before and after the forward
step. The DuckDB ceiling is set to 1 GiB (`--duckdb-memory-limit`) so the shared
aggregation spills into `var/cache/walkforward` rather than growing the process.

The 2024 August–September markets come from the sibling fix described in
[`P0B_V2_DATA_BOUNDARY.md`](P0B_V2_DATA_BOUNDARY.md); the settlement index is
rebuilt with `backend.data.settlement.build_settlement()` after the sibling
`build_market_results()`.

Sensitivity (pre-extension tape: filter to `timestamp >= 1728402743`, then
build a separate panel and artifact):

```bash
uv run python scripts/build_trader_walkforward.py --panel-only \
  --tape /tmp/opencode/tape_pre_extension.parquet \
  --panel-cache /tmp/opencode/panel_pre_extension.parquet
uv run python scripts/build_trader_walkforward.py --from-panel \
  --tape /tmp/opencode/tape_pre_extension.parquet \
  --panel-cache /tmp/opencode/panel_pre_extension.parquet \
  --horizon-months 2 --decision-delay-days 7 \
  --preregistration docs/p0b_v2_preregistration.json \
  --output /tmp/opencode/artifact_pre_extension.json --max-rss-mb 7168
```

The forward phase replays the clamped ledger one hash bucket of tokens at a
time (`FORWARD_LEDGER_BUCKETS`), keeping every `(wallet, token)` position whole
so the per-bucket outputs are additive. The verdict is then computed on the
holdout-filtered frame against the pre-registration file, and the artifact
records the file path and its SHA-256.

Determinism: the artifact is a pure function of the tape, the lifecycle and
settlement artifacts, the pre-registration file and the frozen constants.
Re-running with the same inputs reproduces every reported statistic; the only
variation observed across different Polars thread counts was floating-point
last-digit rounding in the summation order of a paired mean.

Test scope for the change:

```bash
uv run pytest tests/data/test_factors_walkforward.py \
  tests/data/test_factors_walkforward_stats.py \
  tests/data/test_factors_preregistration.py \
  tests/data/test_factors_targets.py \
  tests/data/test_factors_leaderboards.py -q
```

---

## 9. Provenance of every figure

| Section | Artifact key (`var/factors/trader_walkforward.json`) |
|---|---|
| Panel size, months, data version | `panel` |
| Forward rows / wallets / months / naked sells | `forward` |
| Registered horizon and decision delay | `horizon_months`, `decision_delay_days` |
| Pre-registration id, path, SHA-256, spec | `preregistration` |
| Per-cohort ROI, medians, hit rates, CIs, CLV, dormancy | `cohorts.<cohort>` |
| Paired monthly uplift, t, hit rate, p (descriptive) | `paired.<cohort>_vs_active_10k` |
| Pre-registered verdict, months, reasons | `verdict` |
| Seasonal windows and empty/thin months | `seasonal_windows` |
| Whale ablation | `ablations[exclude_top_n=0,5,10]` |
| Concentration | `concentration.<cohort>` |
| Empty cohort months | `cohort_month_coverage.<cohort>` |
| Month-by-month detail | `per_month` |
