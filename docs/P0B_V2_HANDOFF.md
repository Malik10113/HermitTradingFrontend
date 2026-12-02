# P0-b v2 handoff — longer holdout, gap-aware months, and the power ceiling

> Written 2026-12-02 at the end of run `1202-1229` (P0-b v1). Start a **fresh session** for this
> work; do not reuse the v1 registration. Read `.trail/learnings/2026-12-02-p0-b-pre-registered-walk-forward-malik10113.md`
> first.
>
> Two experiments: **A** keeps the fixed A2/A3 rule and extends the holdout with gap-aware months
> (§1–§7); **B** derives a rolling cohort rule and tests the procedure out-of-sample (§8). Run A
> first as the benchmark; B is the higher-power route if the pilot supports it.

## 1. What this run must implement

1. **Gap-aware paired months (the "May → August" request).** For a decision month whose next two
   calendar months fall inside the structural summer gap, use the **next two trading months** as
   the outcome window. The cohort **and** the baseline are both selected at the decision month;
   never use May's best wallets as the benchmark, and never compare a May-selected cohort to an
   August-selected baseline.
2. **Extend the primary holdout to the maximum the tape supports** (numbers in §3).
3. **Apply the gap-aware rule to every year with data** — 2025 and 2026; 2024 and earlier are not
   available in the current tape (§2).
4. Report the **power/MDE** of the resulting test and treat a non-rejection as inconclusive, not as
   evidence of no skill.

## 2. Data boundary (measured, not assumed)

- `football_moneyline_tape.parquet` starts **2024-10-08** and ends **2026-10-05** (last fill;
  last event 2026-10-17). The panel starts 2024-10.
- EPL Polymarket markets start 2024-08; La Liga / Bundesliga / Ligue 1 start 2025. There are **no
  May 2024 Big-4 markets** (`epl-` markets begin 2024-08; the other three league prefixes have no
  pre-2025 rows). So there is no 2024 May→August pair, and no 2023 pair.
- The four summer month-ends **2025-06, 2025-07, 2026-06, 2026-07** have zero Big-4 matches, zero
  markets and zero fills in every source (the Big-4 off-season). They are structurally empty, not
  missing at random.
- May cohort sizes: **2025-05 A2 4 / A3 4 wallets** (too thin); **2026-05 A2 26 / A3 16**. August
  and September fills exist in both years.
- Before declaring 2024 unavailable, check the upstream SII trades once for Big-4 fills before
  2024-10; if any exist, extend the panel and add the 2024 May→August pair. Otherwise record
  "2024 not available" explicitly.

## 3. Holdout and the required sample size

Current v1: 5 paired months (2026-01…05, 08), `not_evaluable` against the 6-month floor.

The full panel contains **17 paired months** under the contiguous 2-month / 7-day rule
(2024-10 … 2026-08, excluding the four summer month-ends, the two Mays whose contiguous window is
the gap, and the 2026-09/10 tail).

Recommended primary holdout: **2024-11 … 2026-08** = **16 paired months**, plus the gap-aware
**2026-05 → 2026-08/09** month = **17**. Exclude 2024-10 as a sensitivity (1 A2/A3 member); exclude
2025-05 gap-aware (4 members) and report it descriptively.

**The power ceiling (this is the important part).** The monthly paired differences are very
volatile: A2 mean +55.26 pp, sd 108.93 pp (d = 0.51); A3 +71.99 pp, sd 116.21 pp (d = 0.62). With
Holm α = 0.05 (first test at 0.025) and Student-t tails:

| Target | A2 (d = 0.51) | A3 (d = 0.62) |
|---|---:|---:|
| paired months for 80 % power | **39** | **27** |
| power at the maximum 17 | 0.36 | 0.53 |
| MDE at 80 % power with 17 | ≈ 0.80 SD (≈ 87 pp) | ≈ 0.80 SD (≈ 93 pp) |

**The tape cannot reach 80 % power at the observed effect with the monthly-mean estimator.** 17 is
the maximum, not the required number. Therefore:

- register the maximum holdout (17) and **report `power` and `mde` in the artifact**;
- a non-rejection is **inconclusive**, never "no skill";
- if 80 % power at the observed effect is required, the next run must choose one of:
  1. a pre-registered **wallet-level within-month estimator** (month fixed effects, wallet-clustered
     SEs, winsorized/trimmed ROI) that uses all rows instead of 17 monthly means — this is the
     most promising route and needs its own power analysis;
  2. **more data** (earlier Big-4 fills if upstream has them, or a summer league such as MLS);
  3. a larger cohort via different thresholds — a different hypothesis, not a fix.

Do **not** lower the 6-month floor, change α, or pick a metric after seeing the result.

## 4. Registration parameters (freeze before the run)

- Primary family: `p0b-a2`, `p0b-a3` vs `active_10k`; metric = paired monthly mean forward ROI
  difference; direction two-sided; **window = next 2 trading months**; delay = 7 days; Holm α = 0.05;
  Student-t `df = n − 1`; Newey–West lag 1 for overlapping windows.
- Holdout: **2024-11 … 2026-08**, with the pre-registered month list; add the gap-aware
  **2026-05** decision with outcome months **2026-08 and 2026-09**.
- Pre-registered exclusions (write the exact labels):
  - `2025-06, 2025-07, 2026-06, 2026-07` — no cohort membership and no outcomes;
  - `2026-09, 2026-10` — forward window beyond the tape end;
  - `2025-05` gap-aware — 4 A2/A3 members, reported descriptively, not in the series;
  - `2024-10` — first partial month, sensitivity only.
- Baseline `active_10k` selected at the **same** decision month; `random_active` as the control.
- Multiplicity: the two primary hypotheses only. Year-specific gap-aware contrasts are **secondary
  and descriptive** (one observation per year; n = 2 cannot support a t-test). If they are promoted
  to hypotheses, declare a separate family and correct over it.
- Output: `window_mode`, `trading_months`, `paired_month_ends`, `n_months`, `power`, `mde`,
  `missing_forward_month_ends`; no profitability wording.

## 5. Engine work

- Add an explicit **gap-aware window mode**: `outcome_months` (or `window_mode="next_trading"`)
  with the exact month labels above. Do not encode it as a larger contiguous `horizon_months`.
- Keep the contiguous path unchanged; the existing H=1/H=2 tests must stay green.
- For each gap-aware decision, select the cohort **and** baseline at that decision month, then
  measure their fills placed in the outcome months. Positions still open at the end of the last
  outcome month are marked at the window end; unresolved markets are censored, never zero.
- Tests: May 2025/2026 exclusion vs inclusion; a month with no fills is skipped; the baseline is
  selected at the decision month (not the outcome month); a gap-aware month enters the verdict
  series exactly once; the contiguous path is byte-identical on the existing fixture.
- Bump the builder version; keep the data-version/provenance checks.

## 6. Acceptance

- `scripts/test_domains.sh --all` green; data tests cover the new window and exclusions.
- The artifact's verdict shows the 17 months, `n_months`, `power`, `mde`, and the exact excluded
  labels; the pre-registration hash matches the JSON.
- The run log records wall clock and peak RSS; a 2-month/17-month run is expected near 6.4 GiB.
- A clean-context reviewer checks the numbers against the artifact before the report is revised.

## 7. Do not

- Do not use May's best wallets as the control, or compare a May-selected cohort with an
  August-selected baseline.
- Do not impute a zero for an empty month, a dormant wallet, or an unresolved market.
- Do not lower the 6-month floor or α, or choose the metric after seeing the result.
- Do not claim a verdict from 17 months at the observed effect; report the power ceiling.
- Do not touch `/root/FundedBetBacktesting/`; read-only.

## 8. Experiment B — rolling cohort rule (pilot → freeze → verdict)

Experiment A tests a fixed rule on more months; it does not remove the threshold-discovery bias and
its A3 cohort is tiny (1–17 wallets per month). Experiment B tests a **rule-construction procedure**
that is re-derived point-in-time, which is genuinely out-of-sample for the rule and can keep the
monthly cohort large enough to be stable.

### What is already rolling vs what is fixed

The trailing features are already point-in-time: 31-day activity, cumulative resolved
markets/notional, raw ROI/CLV, and the shrinkage population mean recomputed per month. Fixed are the
cutoffs (`10k`/`50k` notional, shrunk ROI `> 0.10`, CLV `> 0`, `20` resolved markets). Experiment B
replaces those cutoffs with a **rolling quantile selection**.

### Procedure (freeze before the pilot is evaluated)

- At month end *t*, take eligible wallets: active within 31 days, ≥ 20 resolved markets, ≥ $1,000
  resolved notional (the existing floor).
- Rank by **shrunk ROI** using only data through *t* (optionally ROI + CLV; choose one and freeze).
- Cohort = the top **q %** of the eligible pool with a minimum `$10k` notional floor. `q` is the only
  new free parameter; the cohort size should stay roughly constant across months.
- Baseline = `active_10k` selected at the **same** *t*. Control = a deterministic random top-*q %*
  sample of the same eligible pool (`RANDOM_SEED` as today).
- Window = next **2 trading months**, 7-day delay, gap-aware (same rule as §1).
- If the rolling cohort does not beat the random top-*q %* control, the rule is selecting variance,
  not skill.

### Pilot (descriptive, no verdict)

On the existing tape, for `q ∈ {5 %, 10 %, 20 %}` with an expanding window:

- monthly cohort size, monthly mean forward ROI, sd of the monthly difference vs baseline, wallet
  turnover between consecutive months, and the implied power/MDE;
- the same for the random control;
- design-only burn-in: use the earliest months only to choose the window/quantile, and **exclude
  them from the verdict run**. With a panel starting 2024-10, a 12-month history leaves ~13
  evaluation months; the broader cohort may offset the shorter series, but measure it, do not assume
  it.

Stop at the pilot: it is a scoping result, not a pre-registered verdict, and no p-value from it may
be quoted as a result.

### Freeze and verdict

- Freeze one specification: `q`, the window length, ROI-only vs ROI+CLV, and the evaluation window.
- Register two hypotheses: rolling top-*q* vs `active_10k`; rolling top-*q* vs random top-*q*
  (declare the family and the Holm correction). The fixed A2/A3 rule is a **secondary benchmark**,
  not the primary.
- If the evaluation must be truly OOS for the procedure, use **future months (2026-11 onward)**;
  otherwise use a pre-committed window that the pilot did not tune against and say so explicitly.
- Report `power`, `mde`, monthly turnover, and the random-control contrast. A non-rejection is
  inconclusive, not “no skill”.

### Guardrails

- Do not try many `q`/windows and pick the best for the verdict; the pilot/freeze split exists to
  prevent that. Any grid tried in the pilot belongs in the multiplicity story.
- Do not drop the 6-month floor or α to force significance.
- Monthly observations share wallets and overlapping windows: use wallet-clustered uncertainty and
  Newey–West; consider a wallet-level within-month estimator (month fixed effects, wallet-clustered
  SEs, winsorized ROI) as the primary if it materially improves power.
- Minimum history: the first evaluation month needs a full ranking window; document the exact
  burn-in months and never include them in the verdict.
- Keep the fixed `classify_sharp_cohorts` path unchanged for the secondary benchmark; the rolling
  selector is a new module/parameter with its own tests (constant cohort size, point-in-time
  ranking, no outcome leakage, random-control determinism).
