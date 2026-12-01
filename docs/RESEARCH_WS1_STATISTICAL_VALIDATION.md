# WS1 — Walk-forward statistical validation of the A2/A3 trader selection

**Question.** Do the sharp-trader cohorts the monthly leaderboards select ("A2"
scalable-sharp, "A3" whale-sharp) go on to earn a better *subsequent* month than
an ordinary active wallet? The test is deliberately adversarial: H1 is the claim
that selection persists, and the analysis is built to kill it.

Every number below is read from one artifact produced by one script in this
repository:

- producer: `scripts/build_trader_walkforward.py`
- artifact: `var/factors/trader_walkforward.json` (disposable, gitignored)
- data version: `sha256:a5cf230cb279527a9693d74065337f973fb80accda05cc8c1af1331312eb5411`
- builder/library version: `walk_forward_cohorts_v1`
- code version (git SHA): `fac772ccdc7a932888ad69ed2b3e1e1c4e1797dd`

No figure in this document is typed from memory, from an earlier report or from
the research spec. Where a statistic could not be computed it says "not
available" and gives the module's reason.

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

- Panel: 127,748 wallet-month rows, 13,965 eligible wallets, 25 month ends from
  **2024-10** to **2026-10** (`artifact.panel`).
- Forward frame: one row per `(wallet, month end, cohort)` the wallet belongs
  to — 29,627 rows, 5,418 distinct wallets, 21 month ends with a forward
  window (`artifact.forward`).
- Forward window: `horizon_months = 1`, i.e. the calendar month after the
  month end. A fill counts only when it was placed *after* the cutoff and its
  outcome became knowable *inside* the window
  (`walkforward.py::forward_returns`, `_forward_aggregates`). Realised PnL per
  fill is `(settlement − exec_price) × signed_tokens`.
- A member month with no such fill keeps a null ROI — never a zero. Those rows
  are reported as *dormant*, and the positive-transition rate is computed only
  over rows that actually transitioned.

### 1.3 Statistics

All inference uses `backend/data/factors/walkforward_stats.py`; the runner only
selects inputs and reports outputs.

| Statistic | Function | Unit of resampling / observation |
|---|---|---|
| Percentile CI for a cohort mean ROI (and CLV) | `clustered_bootstrap_ci(n_boot=1000, seed=0, alpha=0.05)` | whole wallets |
| Paired monthly uplift vs baseline | `paired_month_uplift` | the shared calendar month |
| Whale ablation | `walkforward.py::exclude_top_wallets` | wallets ranked by cumulative forward PnL |
| Concentration | `concentration_stats(top_n=5)` | per-wallet cumulative forward PnL |

The paired estimate reduces each month to one mean per cohort, then forms the
within-month difference; only months present on both sides count as a
transition. `p_normal_two_sided` is the normal approximation
`erfc(|t|/√2)` of that t-statistic and is reported as a rough scale, not as an
exact Student-t tail.

---

## 2. Sample and coverage

Source: `var/factors/trader_walkforward.json` → `cohorts`, `forward`.

| Cohort | member rows | wallets | rows with a realised fill | dormant share | forward notional (USD) |
|---|---|---|---|---|---|
| `a2_scalable_sharp` | 290 | 139 | 174 | 40.00 % | 37,519,187.56 |
| `a3_whale_sharp` | 158 | 76 | 93 | 41.14 % | 36,156,232.84 |
| `active_10k` (baseline) | 17,716 | 5,418 | 9,863 | 44.33 % | 1,090,571,938.93 |
| `roi_only` | 453 | 229 | 268 | 40.84 % | 54,455,266.70 |
| `clv_only` | 7,465 | 2,495 | 4,418 | 40.82 % | 675,645,786.21 |
| `random_active` (control) | 3,545 | 2,469 | 1,977 | 44.23 % | 197,919,328.36 |

Two facts shape every reading below:

1. **The tested cohorts are tiny.** A2 is 290 wallet-months over 139 wallets;
   A3 is 158 wallet-months over 76 wallets. A3's whole forward PnL is earned on
   93 transitions.
2. **Four in ten cohort months are dormant.** 40 % of A2 rows and 41 % of A3
   rows place no fill whose outcome lands in the forward month. A null ROI is
   "no evidence", not "flat".

Cohort coverage (`artifact.cohort_month_coverage`): of the 25 panel month ends,
A2 and A3 appear in 20 and the baseline in 21. The empty months are the same
for every cohort — **2025-06, 2025-07, 2026-06, 2026-07** (no eligible member at
that month end) — and A2/A3 are additionally empty in **2026-10**. The paired
test therefore has fewer months than the panel.

---

## 3. Forward returns per cohort

Source: `var/factors/trader_walkforward.json` → `cohorts.<name>`.
`pooled` is notional-weighted (sum PnL / sum notional); `mean` is the
equal-weighted mean over member rows with a realised forward ROI; `CI` is the
wallet-clustered bootstrap interval of that mean.

| Cohort | pooled ROI | mean ROI | median ROI | positive-transition rate | mean ROI 95 % CI | clusters |
|---|---|---|---|---|---|---|
| `a2_scalable_sharp` | **9.086 %** | 1.216 % | 3.637 % | 59.20 % | [−7.553 %, 9.628 %] | 97 |
| `a3_whale_sharp` | **9.420 %** | 10.449 % | 8.537 % | 66.67 % | [1.155 %, 19.066 %] | 51 |
| `active_10k` | 2.643 % | −5.225 % | 0.100 % | 51.05 % | [−6.343 %, −4.261 %] | 3,623 |
| `roi_only` | 5.695 % | 0.644 % | 3.097 % | 57.09 % | [−5.784 %, 6.777 %] | 152 |
| `clv_only` | 3.851 % | −3.552 % | 0.292 % | 55.57 % | [−5.010 %, −2.124 %] | 1,733 |
| `random_active` | 2.493 % | −5.185 % | 0.100 % | 51.29 % | [−7.123 %, −3.492 %] | 1,455 |

Reading:

- Both tested cohorts beat the baseline on the **dollar-weighted** measure
  (9.09 % and 9.42 % against 2.64 %), and on the positive-transition rate
  (59.2 % / 66.7 % against 51.0 %).
- A2's equal-weighted mean is indistinguishable from zero: its bootstrap
  interval spans zero by a wide margin. A3's interval excludes zero, but its
  lower bound is 1.16 pp on 51 clusters.
- The control behaves as a control: `random_active` (2.49 % pooled, 51.3 %
  positive) is a near-copy of `active_10k` (2.64 %, 51.0 %). The baseline is
  not an artefact of how the random subset was drawn.
- `roi_only` (5.70 %) and `clv_only` (3.85 %) do not reach the A2/A3 pooled
  level: the *conjunction* of ROI and CLV describes the forward outcome better
  than either component alone.

CLV of the forward window (`artifact.cohorts.<name>.bootstrap_mean_clv`, price
points, mean over member rows):

| Cohort | mean forward CLV | 95 % CI | clusters |
|---|---|---|---|
| `a2_scalable_sharp` | +0.463 pp | [−0.655 pp, 1.599 pp] | 89 |
| `a3_whale_sharp` | +0.429 pp | [−0.661 pp, 1.448 pp] | 46 |
| `active_10k` | −0.312 pp | [−0.436 pp, −0.179 pp] | 3,144 |
| `roi_only` | +0.022 pp | [−0.880 pp, 0.833 pp] | 140 |
| `clv_only` | −0.040 pp | [−0.233 pp, 0.164 pp] | 1,512 |
| `random_active` | −0.484 pp | [−0.778 pp, −0.191 pp] | 1,216 |

The cohorts' forward CLV is *positive but not distinguishable from zero*; the
baseline's is negative and does exclude zero. This is the weakest of the four
sources of evidence and is reported for completeness.

---

## 4. Paired monthly uplift against `active_10k`

Source: `var/factors/trader_walkforward.json` → `paired`. `mean_diff_pp` is
`100 × mean over shared months of (cohort mean ROI − baseline mean ROI)`.

| Comparison | mean diff | t-stat | shared months | positive-month hit rate | p (normal approx.) |
|---|---|---|---|---|---|
| `a2_scalable_sharp` vs `active_10k` | **+8.773 pp** | **1.315** | 17 | **82.35 %** | 0.1885 |
| `a3_whale_sharp` vs `active_10k` | **+16.246 pp** | **3.481** | 17 | **76.47 %** | 0.0005 |

- A2 wins on the month-level hit rate (14 of 17 months) but not on the
  t-statistic: with 17 monthly observations the uplift is not significant at a
  two-sided 5 % level. Its monthly A2 samples are small (290 member rows over
  20 month ends), so month means are noisy.
- A3 is the only result that clears a conventional bar (t = 3.48, hit rate
  76.5 %). It is also the smallest cohort (76 wallets, 51 bootstrap clusters),
  so the interval is wide.

`n_months = 17` is the number of **transitions** available for the pairing: the
forward frame has 21 months, A2 appears in 20, and only 17 months carry both A2
and baseline observations.

---

## 5. Whale ablation

Source: `var/factors/trader_walkforward.json` → `ablations`. Each variant drops
the `n` wallets with the largest cumulative forward PnL (summed over the
wallet's distinct `(wallet, month end)` windows, so a multi-cohort wallet counts
once) and re-runs the same statistics.

| Drop | wallets removed | A2 pooled ROI | A2 mean ROI | A2 mean CI | A2 paired t | A3 pooled ROI | A3 mean ROI | A3 mean CI | A3 paired t |
|---|---|---|---|---|---|---|---|---|---|
| 0 | 0 | 9.086 % | 1.216 % | [−7.553 %, 9.628 %] | 1.315 | 9.420 % | 10.449 % | [1.155 %, 19.066 %] | 3.481 |
| top 5 | 5 | 8.960 % | 1.168 % | [−8.813 %, 8.564 %] | 1.315 | 9.386 % | 10.459 % | [0.813 %, 18.892 %] | 3.484 |
| top 10 | 10 | 9.387 % | **0.143 %** | [−8.641 %, 8.464 %] | 1.182 | 9.995 % | 9.329 % | **[−0.700 %, 19.776 %]** | 3.774 |

Ablation reading (all figures from the same artifact key):

- The **dollar-weighted** result is robust: A2's pooled ROI moves 9.086 % →
  8.960 % → 9.387 % and A3's 9.420 % → 9.386 % → 9.995 % as the top five and
  top ten wallets are removed. The notional-weighted edge is not produced by
  the largest wallets.
- The **equal-weighted** A2 result is not robust: removing ten wallets takes
  the mean from 1.216 % to 0.143 % and the positive-transition rate from
  59.20 % to 58.18 %. The average A2 member's edge is carried by a handful of
  wallets.
- Removing the top ten pushes A3's bootstrap interval across zero
  (lower bound 1.155 % → −0.700 %) while its paired t rises (3.481 → 3.774,
  hit rate 76.47 %). The two measures disagree, which is exactly what a
  whale-sensitive mean looks like.

---

## 6. Concentration

Source: `var/factors/trader_walkforward.json` → `concentration`. The top-5
share is signed forward PnL of the five largest wallets over total cohort
forward PnL; Gini is computed on per-wallet cumulative PnL shifted by its
negative minimum.

| Cohort | top-5 PnL share | Gini | profitable wallets | wallets |
|---|---|---|---|---|
| `a2_scalable_sharp` | **79.46 %** | 0.270 | 53.61 % | 97 |
| `a3_whale_sharp` | **79.53 %** | 0.379 | 66.67 % | 51 |
| `active_10k` | 54.65 % | 0.015 | 48.77 % | 3,623 |
| `roi_only` | 86.51 % | 0.136 | 53.29 % | 152 |
| `clv_only` | 50.55 % | 0.018 | 53.03 % | 1,733 |
| `random_active` | 61.00 % | 0.013 | 50.17 % | 1,455 |

Five wallets out of 97 hold 79.5 % of A2's forward dollar PnL; five out of 51
hold 79.5 % of A3's. The baseline's top five out of 3,623 hold 54.7 % and its
Gini is 0.015. Whichever way the cohort is cut, the cohort's dollar result is a
few wallets' outcome.

---

## 7. Falsification

The analysis was built to kill H1 ("sharp selection persists"). These were the
kill conditions, and what happened to each:

| Kill condition | Result | Verdict |
|---|---|---|
| A2's paired monthly t < 2 and hit rate near 50 % | t = 1.315, hit 82.35 %, n = 17 | **A2 does not survive** a two-sided 5 % test, despite winning most months |
| A3's paired monthly t < 2 | t = 3.481, hit 76.47 %, n = 17 | survives, on 76 wallets and 51 clusters |
| Uplift vanishes once the top 5/10 wallets are removed | pooled ROI stable; equal-weighted A2 mean 1.216 % → 0.143 %; A3 CI lower bound crosses zero | **partly fails**: dollar edge survives, per-member edge does not |
| The baseline is not a fair control | `random_active` ≈ `active_10k` (2.493 % vs 2.643 % pooled; 51.3 % vs 51.0 % positive) | control is sound |
| Only one component of the rule matters | `roi_only` 5.695 % and `clv_only` 3.851 % both below A2/A3 9.1–9.4 % | conjunction is doing work |
| A2 confidence interval excludes zero | [−7.553 %, 9.628 %] | **fails** |
| A3 confidence interval excludes zero | [1.155 %, 19.066 %] | survives (wide) |

**What survived.** A3 (`a3_whale_sharp`) shows a consistent dollar-weighted
forward edge over the active baseline: pooled ROI 9.42 % vs 2.64 %, paired
+16.25 pp (t = 3.48 over 17 months), bootstrap mean CI [1.16 %, 19.07 %], and
the result holds in all three ablation variants on the pooled measure. The
positive-transition rate is 66.7 % vs 51.0 %.

**What did not survive.** A2's evidence is a hit-rate result, not a
significance result. Its mean-ROI interval spans zero and collapses under a
ten-wallet ablation. Treating A2 as validated would be over-reading 290
wallet-months.

**What remains unknown** (the honest list):

1. **Multiple testing.** Six cohort definitions and two primary comparisons plus
   three ablation variants were examined without pre-registration. A3's normal
   p = 0.0005 clears a 6-way Bonferroni threshold (0.0083) but not a 20-way one
   (0.0025); no correction was pre-specified.
2. **No out-of-sample design.** The A2/A3 predicates were developed on this
   same tape, and the whole panel is in-sample for those thresholds. This
   analysis measures persistence, not the rules' discovery bias.
3. **Seasonality.** The panel covers 2024-10 … 2026-10 with four empty month
   ends (2025-06, 2025-07, 2026-06, 2026-07), i.e. the summer windows are
   missing for every cohort. The paired estimator averages over observed months
   only; no seasonal adjustment was attempted.
4. **Whale dominance.** With 79.5 % of forward PnL in five wallets, the dollar
   result is a small number of outcomes. A single wallet's month moves it.
5. **Dormancy.** 40 % of A2 and 41 % of A3 member months never trade inside the
   forward window; the per-wallet evidence is thinner than the row counts
   suggest.
6. **Horizon.** Only the one-month forward horizon was run. Persistence at two
   or three months, and the effect of a decision delay, are not available.
7. **Costs.** Forward PnL is realised tape PnL (settlement − entry) and carries
   no explicit fee or slippage model; relative cohort comparison is unaffected
   only to the extent that cohorts face the same cost structure.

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

# phase 1 — panel, 4m26s, peak RSS 3,803 MiB
uv run python scripts/build_trader_walkforward.py --panel-only

# phase 2 — forward returns + statistics + artifact, ~6s, peak RSS 5,069 MiB
uv run python scripts/build_trader_walkforward.py --from-panel
```

The two phases are separate processes because the merged
`forward_returns` loads and explodes the full 15.5 M-row event cache in one
Polars frame, which peaks near 4.9–5.1 GiB on its own; the panel build peaks at
3.8 GiB. One process would add the two peaks. `--panel-only` writes
`var/cache/walkforward/panel.parquet`; `--from-panel` reads it and verifies the
recorded data version before and after the forward step. The DuckDB ceiling is
set to 1 GiB (`--duckdb-memory-limit`) so the shared aggregation spills into
`var/cache/walkforward` rather than growing the process.

Determinism: the artifact is a pure function of the tape, the lifecycle and
settlement artifacts and the frozen constants. Re-running with the same inputs
reproduces every reported statistic; the only variation observed across
different Polars thread counts was floating-point last-digit rounding in the
summation order (e.g. `8.77341343197703` vs `8.773413431977033`).

Test scope for the change (unchanged modules):

```bash
uv run pytest tests/data/test_factors_walkforward.py \
  tests/data/test_factors_walkforward_stats.py -q
```

---

## 9. Provenance of every figure

| Section | Artifact key (`var/factors/trader_walkforward.json`) |
|---|---|
| Panel size, months, data version | `panel` |
| Forward rows / wallets / months | `forward` |
| Per-cohort ROI, medians, hit rates, CIs, CLV | `cohorts.<cohort>` |
| Paired monthly uplift, t, hit rate, p | `paired.<cohort>_vs_active_10k` |
| Whale ablation | `ablations[exclude_top_n=0,5,10]` |
| Concentration | `concentration.<cohort>` |
| Empty cohort months | `cohort_month_coverage.<cohort>` |
| Month-by-month detail | `per_month` |
