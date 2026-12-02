# P0-b v2 pre-registration — gap-aware holdout (frozen 2026-12-02)

Machine contract: [`docs/p0b_v2_preregistration.json`](p0b_v2_preregistration.json).
Frozen before the run. Canonical hash:

`sha256:a0fa58c9b90fd227ee8b14b401e58d1c93d170a661633d480f36247b756994c8`

The hash is SHA-256 over the sorted-key, whitespace-free JSON of that file. Any
semantic edit to the registration changes the hash; an unchanged file always
hashes to the value above. The v1 registration in
`docs/p0b_preregistration.json` is left untouched as history.

## What this registers

Two primary hypotheses, both against baseline `active_10k` selected at the same
decision month:

| id | cohort | metric | direction | horizon | delay | family |
|---|---|---|---|---|---|---|
| `p0b-a2` | `a2_scalable_sharp` | `paired_month_mean_roi_diff` | two_sided | 2 months | 7 days | primary |
| `p0b-a3` | `a3_whale_sharp` | `paired_month_mean_roi_diff` | two_sided | 2 months | 7 days | primary |

Multiplicity: Holm over the `primary` family, α = 0.05. Overlap: Newey–West,
lag 1. Reference null: Student-t with `df = n_minus_1`. The window is
`next_trading`: the next two trading months, skipping the structural summer gap.

## Holdout: 17 decision months

`2024-11, 2024-12, 2025-01, 2025-02, 2025-03, 2025-04, 2025-08, 2025-09,
2025-10, 2025-11, 2025-12, 2026-01, 2026-02, 2026-03, 2026-04, 2026-05,
2026-08`

## What changed vs v1

- v1 evaluated 5 paired months (2026-01…05, 2026-08).
- v2 registers 17 decision months, the maximum the tape supports.
- v2 adds the gap-aware decision `2026-05`, whose outcome months are
  `2026-08` and `2026-09` (recorded in `evaluation.outcome_months`); the
  contiguous 2-month window from May falls in the Big-4 off-season.
- There is no 2024 May → August pair: Big-4 Polymarket markets do not exist
  before 2024-08 for the four leagues, and the tape starts 2024-10-08. This is
  recorded, not worked around.
- The period stays 2024-10 … 2026-08 as a decision-month range; the months
  below are excluded by rule, not by outcome.

## Pre-registered exclusions (exact labels and reasons)

The same eight labels are machine-readable in `evaluation.excluded_months`, in
ascending order, disjoint from the 17 decision months, so the artifact can
print exactly which months it dropped and why — `2024-10, 2025-05, 2025-06,
2025-07, 2026-06, 2026-07, 2026-09, 2026-10`.

- `2025-06, 2025-07, 2026-06, 2026-07` — Big-4 off-season: no cohort and no
  outcomes exist in any source. Structurally empty, not missing at random.
- `2026-09, 2026-10` — forward window beyond the tape end (last fill
  2026-10-05); they cannot be evaluated and are not part of the series.
  `2026-09` is still an outcome month of the `2026-05` decision; an outcome
  month is not a decision month.
- `2025-05` gap-aware — only 4 A2 / 4 A3 members at the decision month.
  Reported descriptively, never in the verdict series.
- `2024-10` — first partial month of the panel (tape starts 2024-10-08) and
  1 A2/A3 member. Sensitivity only.

## Power ceiling

From `docs/P0B_V2_HANDOFF.md` §3, measured on the v1 panel: A2 mean +55.26 pp,
sd 108.93 pp (d = 0.51); A3 +71.99 pp, sd 116.21 pp (d = 0.62). With Holm
α = 0.05 (first test at 0.025) and Student-t tails:

| Target | A2 (d = 0.51) | A3 (d = 0.62) |
|---|---:|---:|
| paired months for 80 % power | **39** | **27** |
| power at the maximum 17 | 0.36 | 0.53 |
| MDE at 80 % power with 17 | ≈ 0.80 SD (≈ 87 pp) | ≈ 0.80 SD (≈ 93 pp) |

The tape cannot reach 80 % power at the observed effect with the monthly-mean
estimator. 17 is the maximum available, not the number required. The artifact
reports `power` and `mde` alongside the test.

## How to read the result

A non-rejection at 17 months is **inconclusive**: the test cannot separate a
zero effect from one at the observed size. It is not evidence of no skill, and
it is not a licence to raise α, drop the 6-month floor or switch the metric
after seeing the numbers. A rejection is a rejection of the registered null,
nothing more.

Nothing in this registration claims a cohort is profitable, tradeable or
repeatable. It fixes what will be measured and how the decision is made.
