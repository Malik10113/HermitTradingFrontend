# WS1 — Walk-forward statistical validation of the A2/A3 trader selection

**Question.** Do the sharp-trader cohorts the monthly leaderboards select ("A2"
scalable-sharp, "A3" whale-sharp) go on to earn a better *subsequent* month than
an ordinary active wallet? The test is deliberately adversarial: H1 is the claim
that selection persists, and the analysis is built to kill it.

Every number below is read from one artifact produced by one script in this
repository:

- producer: `scripts/build_trader_walkforward.py`
- artifact: `var/factors/trader_walkforward.json` (disposable, gitignored)
- data version: `sha256:182a48943adfcc29154fc4d46f8aeca3db2a726e5d6e03c0bc780988fade9cd1`
- builder/library version: `walk_forward_cohorts_v1`
- code version (`artifact.code_version`, the tree the run was made from):
  `dc17c91022395bf26aa19b12d859192b990a9f6a` — the commit that carries this
  report contains that same code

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
  (`walkforward.py::forward_returns`, `_forward_aggregates`). PnL is **clamped**,
  not `(settlement − exec_price) × signed_tokens`: every `(wallet, token)`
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
the clamp **1,840,740 wallet-month fills** are sells that found no inventory and
are now excluded from both PnL and notional. Every figure in this report is
computed after that exclusion, which is why none of them matches the numbers in
the earlier revision of this document (`sha256:a5cf230c…`, code `fac772c`).

### 1.4 Statistics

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
| `a2_scalable_sharp` | 290 | 139 | 168 | 42.07 % | 29,839,721.66 |
| `a3_whale_sharp` | 158 | 76 | 92 | 41.77 % | 28,662,076.84 |
| `active_10k` (baseline) | 17,716 | 5,418 | 9,135 | 48.44 % | 783,537,089.22 |
| `roi_only` | 453 | 229 | 256 | 43.49 % | 42,306,830.87 |
| `clv_only` | 7,465 | 2,495 | 4,155 | 44.34 % | 521,763,116.78 |
| `random_active` (control) | 3,545 | 2,469 | 1,807 | 49.03 % | 147,771,122.13 |

Two facts shape every reading below:

1. **The tested cohorts are tiny.** A2 is 290 wallet-months over 139 wallets;
   A3 is 158 wallet-months over 76 wallets. A3's whole forward PnL is earned on
   92 transitions.
2. **Four in ten cohort months are dormant.** 42 % of A2 rows and 42 % of A3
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
| `a2_scalable_sharp` | **9.623 %** | 8.590 % | 5.686 % | 60.12 % | [−5.683 %, 23.231 %] | 96 |
| `a3_whale_sharp` | **9.912 %** | 16.907 % | 11.650 % | 68.48 % | [−2.390 %, 38.460 %] | 51 |
| `active_10k` | 4.442 % | −21.763 % | 0.710 % | 56.98 % | [−54.560 %, −3.018 %] | 3,461 |
| `roi_only` | 10.773 % | 9.346 % | 5.268 % | 60.94 % | [−1.919 %, 20.881 %] | 150 |
| `clv_only` | 3.952 % | −39.699 % | 1.190 % | 60.24 % | [−112.583 %, −0.362 %] | 1,663 |
| `random_active` | 4.596 % | −1.506 % | 0.943 % | 57.55 % | [−4.207 %, 1.523 %] | 1,340 |

Reading:

- Both tested cohorts beat the baseline on the **dollar-weighted** measure
  (9.62 % and 9.91 % against 4.44 %), and on the positive-transition rate
  (60.1 % / 68.5 % against 57.0 %).
- Neither tested cohort's equal-weighted mean is distinguishable from zero:
  A2 `[−5.68 %, 23.23 %]` and A3 `[−2.39 %, 38.46 %]` both span zero. The
  baseline's interval does not: its mean is −21.8 % because a handful of
  ordinary active wallets lose most of their forward stake.
- The control behaves as a control on the pooled measure: `random_active`
  (4.60 %) is a near-copy of `active_10k` (4.44 %); its equal-weighted mean is
  the milder −1.51 % against −21.76 %, so the baseline's tail losses are not a
  property of the random draw.
- `roi_only` (10.77 % pooled) now *reaches* the A2/A3 pooled level on its own:
  the ROI component alone carries the dollar-weighted edge, and CLV adds
  nothing on top of it (`clv_only` 3.95 %). The earlier revision's claim that
  the *conjunction* beats either component does not survive the clamped
  accounting.

CLV of the forward window (`artifact.cohorts.<name>.bootstrap_mean_clv`, price
points, mean over member rows):

| Cohort | mean forward CLV | 95 % CI | clusters |
|---|---|---|---|
| `a2_scalable_sharp` | −0.563 pp | [−2.402 pp, 1.054 pp] | 88 |
| `a3_whale_sharp` | +0.620 pp | [−0.532 pp, 1.971 pp] | 46 |
| `active_10k` | −0.080 pp | [−0.252 pp, 0.101 pp] | 2,702 |
| `roi_only` | −0.466 pp | [−1.759 pp, 0.682 pp] | 136 |
| `clv_only` | +0.161 pp | [−0.076 pp, 0.405 pp] | 1,321 |
| `random_active` | −0.051 pp | [−0.445 pp, 0.273 pp] | 1,006 |

Every cohort's forward CLV is indistinguishable from zero once the naked sells
are excluded (the CLV weight is now the matched exposure, not the raw fill
notional). This is the weakest of the four sources of evidence and is reported
for completeness.

---

## 4. Paired monthly uplift against `active_10k`

Source: `var/factors/trader_walkforward.json` → `paired`. `mean_diff_pp` is
`100 × mean over shared months of (cohort mean ROI − baseline mean ROI)`.

| Comparison | mean diff | t-stat | shared months | positive-month hit rate | p (normal approx.) |
|---|---|---|---|---|---|
| `a2_scalable_sharp` vs `active_10k` | **+42.018 pp** | **1.708** | 17 | **76.47 %** | 0.0876 |
| `a3_whale_sharp` vs `active_10k` | **+51.799 pp** | **2.430** | 17 | **76.47 %** | 0.0151 |

- A2 wins on the month-level hit rate (13 of 17 months) but not on the
  t-statistic: with 17 monthly observations the uplift is not significant at a
  two-sided 5 % level (p = 0.088). Its monthly A2 samples are small (290 member
  rows over 20 month ends), so month means are noisy.
- A3 clears a two-sided 5 % test (t = 2.43, p = 0.0151) but not a 5 % test with
  any correction for the number of looks (see §7). It is also the smallest
  cohort (76 wallets, 51 bootstrap clusters), so the interval is wide.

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
| 0 | 0 | 9.623 % | 8.590 % | [−5.683 %, 23.231 %] | 1.708 | 9.912 % | 16.907 % | [−2.390 %, 38.460 %] | 2.430 |
| top 5 | 5 | 8.355 % | 8.550 % | [−6.714 %, 25.490 %] | 1.709 | 8.646 % | 16.924 % | [−3.062 %, 38.065 %] | 2.431 |
| top 10 | 10 | 8.099 % | 7.619 % | [−6.934 %, 23.738 %] | 1.672 | 8.500 % | 15.948 % | [−4.176 %, 40.319 %] | 2.382 |

Ablation reading (all figures from the same artifact key):

- The **dollar-weighted** result is robust: A2's pooled ROI moves 9.623 % →
  8.355 % → 8.099 % and A3's 9.912 % → 8.646 % → 8.500 % as the top five and
  top ten wallets are removed. The notional-weighted edge is not produced by
  the largest wallets.
- The **equal-weighted** result is weaker but does not collapse: removing ten
  wallets takes A2's mean from 8.590 % to 7.619 % and the positive-transition
  rate from 60.12 % to 59.12 %.
- A2's bootstrap interval spans zero in every variant, and so does A3's
  `[−2.390 %, 38.460 %]` → `[−4.176 %, 40.319 %]`. With the clamped accounting
  the *equal-weighted* A3 interval no longer excludes zero even before any
  ablation, so the ablation cannot show it "crossing" zero — it never left it.
  The paired monthly t is the only measure on which A3 separates from the
  baseline, and it is stable across the ablations (2.430 → 2.431 → 2.382).

---

## 6. Concentration

Source: `var/factors/trader_walkforward.json` → `concentration`. The top-5
share is signed forward PnL of the five largest wallets over total cohort
forward PnL; Gini is computed on per-wallet cumulative PnL shifted by its
negative minimum.

| Cohort | top-5 PnL share | Gini | profitable wallets | wallets |
|---|---|---|---|---|
| `a2_scalable_sharp` | **85.24 %** | 0.337 | 52.08 % | 96 |
| `a3_whale_sharp` | **86.16 %** | 0.459 | 64.71 % | 51 |
| `active_10k` | 33.35 % | 0.014 | 56.75 % | 3,461 |
| `roi_only` | 81.30 % | 0.223 | 52.67 % | 150 |
| `clv_only` | 41.26 % | 0.016 | 59.11 % | 1,663 |
| `random_active` | 43.35 % | 0.046 | 58.81 % | 1,340 |

Five wallets out of 96 hold 85.2 % of A2's forward dollar PnL; five out of 51
hold 86.2 % of A3's. The baseline's top five out of 3,461 hold 33.4 % and its
Gini is 0.014. Whichever way the cohort is cut, the cohort's dollar result is a
few wallets' outcome — and after the clamp the concentration is *higher* than
the earlier revision reported, because the excluded naked sells had been
spreading fabricated profit across the population.

---

## 7. Falsification

The analysis was built to kill H1 ("sharp selection persists"). These were the
kill conditions, and what happened to each:

| Kill condition | Result | Verdict |
|---|---|---|
| A2's paired monthly t < 2 and hit rate near 50 % | t = 1.708, hit 76.47 %, n = 17 | **A2 does not survive** a two-sided 5 % test, despite winning most months |
| A3's paired monthly t < 2 | t = 2.430, hit 76.47 %, n = 17 | survives a two-sided 5 % test (p = 0.0151), on 76 wallets and 51 clusters |
| A3's bootstrap mean interval excludes zero | [−2.390 %, 38.460 %] | **fails** — the equal-weighted interval spans zero |
| Uplift vanishes once the top 5/10 wallets are removed | pooled ROI stable (9.6 → 8.1 / 9.9 → 8.5); equal-weighted A2 mean 8.590 % → 7.619 %; A3 CI spans zero throughout | **partly fails**: dollar edge survives, per-member edge is unproven |
| The baseline is not a fair control | `random_active` ≈ `active_10k` (4.596 % vs 4.442 % pooled; 57.55 % vs 56.98 % positive) | control is sound |
| Only one component of the rule matters | `roi_only` 10.773 % pooled ≥ A2/A3 9.6–9.9 %; `clv_only` 3.952 % | **fails**: CLV adds nothing over ROI alone |
| A2 confidence interval excludes zero | [−5.683 %, 23.231 %] | **fails** |

**What survived.** A3 (`a3_whale_sharp`) shows a dollar-weighted forward edge
over the active baseline: pooled ROI 9.91 % vs 4.44 %, paired +51.80 pp
(t = 2.430 over 17 months, p = 0.0151), and the pooled result holds in all
three ablation variants. The positive-transition rate is 68.5 % vs 57.0 %.
Its per-wallet evidence is *not* significant: the bootstrap mean interval spans
zero, and only 51 wallets carry it.

**What did not survive.** A2's evidence is a hit-rate result, not a
significance result. Its mean-ROI interval spans zero, its paired t is 1.71,
and treating A2 as validated would be over-reading 290 wallet-months. The
component claim also fails: `roi_only` alone matches the A2/A3 pooled level.

**What remains unknown** (the honest list):

1. **Multiple testing.** Six cohort definitions and two primary comparisons plus
   three ablation variants were examined without pre-registration. A3's normal
   p = 0.0151 clears a two-sided 5 % level but **not** a 6-way Bonferroni
   threshold (0.05 / 6 = 0.0083) and not a 20-way one (0.0025); no correction
   was pre-specified, and on the corrected bar A3 does not survive either.
2. **No out-of-sample design.** The A2/A3 predicates were developed on this
   same tape, and the whole panel is in-sample for those thresholds. This
   analysis measures persistence, not the rules' discovery bias.
3. **Seasonality.** The panel covers 2024-10 … 2026-10 with four empty month
   ends (2025-06, 2025-07, 2026-06, 2026-07), i.e. the summer windows are
   missing for every cohort. The paired estimator averages over observed months
   only; no seasonal adjustment was attempted.
4. **Whale dominance.** With 85–86 % of forward PnL in five wallets, the dollar
   result is a small number of outcomes. A single wallet's month moves it.
5. **Dormancy.** 42 % of A2 and 42 % of A3 member months never trade inside the
   forward window; the per-wallet evidence is thinner than the row counts
   suggest.
6. **Horizon.** Only the one-month forward horizon was run. Persistence at two
   or three months, and the effect of a decision delay, are not available.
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

# phase 1 — panel, 5m01s, peak RSS 3,817 MiB
uv run python scripts/build_trader_walkforward.py --panel-only

# phase 2 — forward returns + statistics + artifact, 55s, peak RSS 5,506 MiB
uv run python scripts/build_trader_walkforward.py --from-panel
```

The two phases are separate processes because the merged `forward_returns` loads
and replays the full 15.5 M-row event cache in one Polars frame, which peaks near
5.4 GiB on its own; the panel build peaks at 3.8 GiB. One process would add the
two peaks. `--panel-only` writes `var/cache/walkforward/panel.parquet`;
`--from-panel` reads it and verifies the recorded data version before and after
the forward step. The DuckDB ceiling is set to 1 GiB
(`--duckdb-memory-limit`) so the shared aggregation spills into
`var/cache/walkforward` rather than growing the process, and `--max-rss-mb`
defaults to 6,144 MiB, which is the run's measured budget.

The forward phase replays the clamped ledger one hash bucket of tokens at a
time (eight buckets, `FORWARD_LEDGER_BUCKETS`): a single 15.5 M-row sort of the
whole frame peaked at 5.5 GiB before the window work even started. Bucketing by
token keeps every `(wallet, token)` position whole, so the per-bucket outputs
are additive.

Determinism: the artifact is a pure function of the tape, the lifecycle and
settlement artifacts and the frozen constants. Re-running with the same inputs
reproduces every reported statistic; the only variation observed across
different Polars thread counts was floating-point last-digit rounding in the
summation order of a paired mean (e.g. `1.7083077656845165` vs
`1.708307765684517`).

Test scope for the change:

```bash
uv run pytest tests/data/test_factors_walkforward.py \
  tests/data/test_factors_walkforward_stats.py \
  tests/data/test_factors_targets.py \
  tests/data/test_factors_leaderboards.py -q
```

---

## 9. Provenance of every figure

| Section | Artifact key (`var/factors/trader_walkforward.json`) |
|---|---|
| Panel size, months, data version | `panel` |
| Forward rows / wallets / months | `forward` |
| Naked sells excluded from PnL and notional | `forward.naked_sells`, `cohorts.<cohort>.naked_sells` |
| Per-cohort ROI, medians, hit rates, CIs, CLV | `cohorts.<cohort>` |
| Paired monthly uplift, t, hit rate, p | `paired.<cohort>_vs_active_10k` |
| Whale ablation | `ablations[exclude_top_n=0,5,10]` |
| Concentration | `concentration.<cohort>` |
| Empty cohort months | `cohort_month_coverage.<cohort>` |
| Month-by-month detail | `per_month` |
