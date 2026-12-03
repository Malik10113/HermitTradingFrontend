# Session master — adaptive-q 1/3/5 variant (2026-12-03)

## 1. Objective

Run the exploratory 1/3/5% adaptive-q variant frozen before the run:
`Q = {0.01, 0.03, 0.05}`, warm-up 6 months, closed-history floor 6 months, no
cohort floor. At each decision month-end the procedure picks `q` from closed
past windows only. **Exploratory only — no verdict, no p-value.**

## 2. Status

**DONE, exploratory only.** Registration, run, results note and this close are
on `master`. The grid and shorter warm-up were chosen after the first adaptive-q
run and the fixed-q pilot were seen, so nothing here confirms or upgrades them.

## 3. Commits

| Commit | What landed |
|---|---|
| `6effdca` | Pre-registration note + machine JSON for the 1/3/5 variant |
| `cca6a00` | Run, `EXPERIMENT_B_ADAPTIVE_Q_135_RESULTS_2026-12-03.md`, CHANGELOG |
| this commit | Turnover correction, this session master, trail learning |

## 4. Run facts

Data version `sha256:044734f0…808c5a`; wall 222.2 s; peak RSS 7.70 GB
(7,698,136 kB); exit 0; panel cache reused (129,546 rows / 14,051 wallets / 27
months, `2024-08` … `2026-10`). `q_counts = {0.01: 11, 0.03: 0, 0.05: 7}`;
first selection `2025-05`; `q_path` 18 months; 12 months with a usable paired
difference. Artifact `var/factors/rolling_cohort_adaptive_q_135.json`
(gitignored).

## 5. Summary (descriptive, not evidence)

n = 12, mean +32.20 pp, sd 60.50 pp, Newey–West lag-1 t 1.98, power 0.361,
MDE 53.73 pp. The `0.01` cohorts are only 1–24 wallets, the earliest selection
history rests on 1–2-wallet cohorts, and 0.03 was never selected. This is an
exploratory design probe, not evidence that the selector adds value or that
anything is profitable.

## 6. Data coverage

Tape ends `2026-10-04T23:59:28Z`. `2026-08` is a partial window but stays in the
primary summary; the n = 11 sensitivity (mean 35.58 pp, t 2.08) excludes it and
is post-hoc. `2026-09`/`2026-10` are unrealised (`null`); `2026-06`/`2026-07`
and `2025-06`/`2025-07` are zero-pool months. Nulls are gaps, never zeros.

## 7. Review

Clean-context review **APPROVE**: 0 blocker, 0 major, 3 minor. The turnover
sentence is corrected in this commit; the artifact `settings` omission and some
unpinned doc references remain accepted.

## 8. Verification

Data suite green; `scripts/test_domains.sh --all` green (`data indicators engine
api frontend tooling`; e2e skipped by operator default); `trail check` no real
conflicts.

## 9. Next

A real test needs the 2026-11+ out-of-sample window and a frozen verdict spec.
The 1% slices are too thin to stand as a standalone strategy hypothesis. Start a
fresh session.
