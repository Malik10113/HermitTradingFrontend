# Post-hoc, not registered — 1/3/5 adaptive-q fragility

This note reports one descriptive check of the 1/3/5 adaptive-q result
([`EXPERIMENT_B_ADAPTIVE_Q_135_RESULTS_2026-12-03.md`](EXPERIMENT_B_ADAPTIVE_Q_135_RESULTS_2026-12-03.md))
under the frozen shape in
[`EXPERIMENT_B_ADAPTIVE_Q_135_FRAGILITY_SPEC_2026-12-03.md`](EXPERIMENT_B_ADAPTIVE_Q_135_FRAGILITY_SPEC_2026-12-03.md).
The check was written after the 1/3/5 results were seen; it adds no
out-of-sample claim and is not a second evaluation. Every number below is
arithmetic on the existing panel, the existing frozen membership and the
existing realised forward windows. Nothing here states that a cohort, a cut or
a strategy is usable, profitable or better in any general sense.

- Data version: `sha256:044734f0ce390844356a68730eaa27bbaab7e424297e50b022c01e8aca808c5a`
- Code: first analysis `29483eb`; hardened code landed as `f7020a8` (the
  review-fix worktree run stamped `edb4cb6` because it preceded the commit);
  canonical checkout rerun `11f056a`. All three produced the same numbers.
- Script: `scripts/adaptive_q_fragility.py`; artifact
  `var/factors/adaptive_q_fragility_135.json` (gitignored, not committed)
- Run: `timeout 900 uv run python scripts/adaptive_q_fragility.py`, exit 0,
  144.9 s wall, 7.13 GiB peak RSS in the review-fix worktree; the canonical
  rerun took 185.5 s and 7.61 GiB. The worktree run rebased the recorded
  `settlement`/`lifecycle` paths onto its mirror; the canonical rerun read the
  recorded paths directly and rebased nothing.

## Reproduction check

The frozen membership was rebuilt from `q_path` and compared with the artifact:
all 18 `cohort_size` values match exactly (hard gate, no tolerance), and every
one of the 12 per-month raw `mean_diff_vs_baseline_pp` values matches the
artifact within `0.10` pp. The raw primary summary recomputes to 12 months, mean
`32.203596596867676` pp, sd `60.49887812278576` pp and Newey–West lag-1 t
`1.9829465191239501`; the artifact records `32.203596596867676`,
`60.49887812278574` and `1.9829465191239508`. The differences (`0.0`, `2e-14`,
`7e-16`) sit inside the frozen `0.10` pp / `0.10` pp / `0.05` gate, and the
run aborts before writing on any per-month or aggregate mismatch.

## Cuts

Columns are the fields returned by `summarise_adaptive`; all values in
percentage points except `n months`, `t` and `power`. Two decimals shown. The
raw rows are the unwinsorized series; the winsorized rows clip every
wallet-month ROI to the same four pooled 1/99 bounds (§8) and are never
recomputed per cut.

| cut | kind | n months | mean diff pp | sd pp | NW lag-1 t | power | MDE pp |
|---|---|---|---|---|---|---|---|
| primary | raw | 12 | 32.20 | 60.50 | 1.98 | 0.36 | 53.73 |
| primary | winsorized 1/99 | 12 | 18.04 | 19.56 | 2.81 | 0.84 | 17.37 |
| `cohort_size >= 10` | raw | 12 | 32.20 | 60.50 | 1.98 | 0.36 | 53.73 |
| `cohort_size >= 10` | winsorized 1/99 | 12 | 18.04 | 19.56 | 2.81 | 0.84 | 17.37 |
| `cohort_size >= 20` | raw | 6 | 9.02 | 15.32 | 1.82 | 0.13 | 21.83 |
| `cohort_size >= 20` | winsorized 1/99 | 6 | 8.55 | 11.32 | 2.47 | 0.24 | 16.12 |
| drop-largest (`2026-01`) | raw | 11 | 15.65 | 20.20 | 2.20 | 0.63 | 18.93 |

The raw primary row is retained **only** to reproduce the stored artifact; the
winsorized rows are the §8 summaries and the drop-largest row uses the
unwinsorized series (§9). No number silently replaces another: each row says
which series it summarises. The `>= 10` cut equals the primary row because
every primary month already has at least 11 adaptive members; it is not
independent evidence, it is the same series. The drop-largest row removes
`2026-01`, whose raw difference is `214.31` pp, and recomputes the unwinsorized
series.

## Cohort-size distribution

Two distributions are shown separately; do not read one as the other.

- **All 18 evaluation months:** count `18`, minimum `0`, median `14.5`, maximum
  `35`, months below 10 members `5`, below 20 members `12`, above 0 members
  `14`. The median is the mean of the two middle values (documented
  convention). The four zero-size months (`2025-06`, `2025-07`, `2026-06`,
  `2026-07`) stay in this distribution; they contribute no paired value.
  `2026-10` has one member and an unrealised window.
- **The 12 primary paired months:** sizes `[11,12,13,14,15,19,20,21,22,24,28,35]`,
  median `19.5`, minimum `11`, maximum `35`. None is below 10; six of the
  twelve have 11–19 members.

## Winsorization bounds

Pooled non-null `forward_roi` over the 18 evaluation months, nearest-rank
`ceil(p * n)` on the sorted vector:

| cohort | 1st percentile | 99th percentile | n |
|---|---|---|---|
| `adaptive_member` | -1.0000007 | 3.0766627 | 156 |
| `active_10k` | -1.0001317 | 1.4390244 | 9259 |

The same four bounds are used by the primary series and both size cuts; they
are never recomputed per cut. The winsorized rows of the cuts table above are
the result.

## Reading

The raw primary mean of `32.20` pp is not spread across the evaluation months:

- `2026-01` alone carries `214.31` pp. Dropping that one month leaves
  `15.65` pp over 11 months.
- The four bounds clip the same tail: the winsorized mean is `18.04` pp over
  the same 12 months, less than two thirds of the raw mean, and its sd falls
  from `60.50` to `19.56` pp.
- Restricting to months with at least 20 adaptive members leaves 6 months and
  `9.02` pp raw (`8.55` pp winsorized). In the full 18-month frame five months
  have fewer than 10 members, but none of the twelve primary paired months
  does; those twelve have a median of `19.5` members and six of them have
  11–19.

So the headline is concentrated in one month and in small cohorts (11–35
wallets; the one 1-wallet month is unrealised and contributes nothing). The
months that are both measured and larger than 20 members average `9.02` pp
(raw) on six observations, `8.55` pp after clipping. This is a concentration
finding, not a refutation and not a confirmation: it says the headline number
is not a stable monthly rate, and that a 1/3/5 result of this shape is not a
base to build the next experiment on. **Recommendation: stop before B/C**, and
treat any resumption as a new, pre-registered question with its own data
version and holdout, not as a continuation of this one.

Because the analysis is in-sample and descriptive, these numbers are
compatible with many explanations (a handful of wallets in one month, a
partially realised window, an artefact of a 1–5% quantile on a small pool).
None of those explanations is tested here. `2026-08` remains a partial window,
`2026-09` and `2026-10` remain unrealised, and all six gaps stay `null` rather
than zero.
