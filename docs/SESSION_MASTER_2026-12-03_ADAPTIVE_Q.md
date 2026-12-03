# Session master — Experiment B adaptive-q (2026-12-03)

## 1. Objective

Implement and run the adaptive-q rolling-cohort procedure frozen in
[`EXPERIMENT_B_ADAPTIVE_Q_HANDOFF_2026-12-03.md`](EXPERIMENT_B_ADAPTIVE_Q_HANDOFF_2026-12-03.md):
at each decision month choose `q` from closed past windows only, then hold the
resulting top-q cohort for the next two trading months. **Descriptive only — no
verdict, no p-value, no significance or profitability claim.**

## 2. Status

**DONE, descriptive only.** Code, pre-registration, runner, run and results note
are merged on `master`. The run artifact is
`var/factors/rolling_cohort_adaptive_q.json` (gitignored).

## 3. Parallel run `1203-adq` (base `0b1472a`)

| Atom | Commit | What landed |
|---|---|---|
| F1-PR | `3d52ce9` | Pre-registration JSON + note + hash test |
| F1-E1 | `e99a965` | `select_rolling_cohort_by_month` per-month-q selector |
| F1-E2 | `c236227` | `backend/data/factors/adaptive.py` (`choose_q_path`, `summarise_adaptive`) |
| F1-E3 | `c43dead` | `scripts/rolling_cohort_adaptive.py` + 17 tests + `test_domains.sh` attribution |
| F1-RUN | `a46bd65` | First run + results note + CHANGELOG |
| F1-FIX | `dbecee5` | Review fixes (data coverage, comparator identity, pinned boundaries) |

## 4. Contracts added

- `rolling.select_rolling_cohort_by_month(panel, *, q_by_month: Mapping[int, float],
  metric="shrunk_roi", min_notional_usd=10000.0, min_resolved_markets=20,
  out_column="adaptive_member") -> pl.DataFrame` — per-month top
  `max(1, int(round(q*n)))`, rank metric desc / wallet asc; unmapped month gets
  no members.
- `adaptive.choose_q_path(monthly_by_q, panel_months, q_grid, *, warmup_months,
  min_closed_months, window_end_by_month) -> list[dict]` — chronological
  `{"month", "q", "n_closed", "history"}`; only windows closed strictly before
  the decision month, only non-null differences, tie-break smallest `q`.
- `adaptive.summarise_adaptive(diffs, *, alpha=0.05) -> dict` — `n_months`,
  `mean_diff_pp`, `sd_diff_pp`, `t_stat` (Newey–West lag 1), `power`, `mde_pp`;
  undefined statistics are `None`.
- `scripts/rolling_cohort_adaptive.py` writes schema
  `rolling_cohort_adaptive_q_v1` with `data_version`, `settings`, `q_path`,
  `months`, `summary`, `provenance`; no verdict/p-value/reject keys.

## 5. Run facts

Data version `sha256:044734f0…808c5a`; panel 129,546 rows / 14,051 wallets /
27 months (2024-08 … 2026-10); wall 201.7 s; peak 7.24 GiB; tape max
`2026-10-04T23:59:28Z`. Primary summary: n=11, mean +26.30 pp, sd 56.72,
NW lag-1 t 1.71, power 0.245, MDE 53.14 pp. `q_counts {0.05: 15, 0.10: 0,
0.20: 0}` — q=0.05 chosen in every month, so the adaptive series equals the
pilot's fixed-q 0.05 cohort. `2026-08` is a partial window; post-hoc sensitivity
n=10: mean 29.47, sd 58.76, t 1.81, power 0.250, MDE 58.45.

## 6. Review

First clean-context review **BLOCK**: 1 blocker (partial `2026-08` presented as
realised), 2 major (self-contradiction on last non-null month; comparator
identity), 6 minor. Fixed in `dbecee5`. Fix review **APPROVE** with 4 accepted
minors: cutoff wording, provenance test strength, rounding test pair, artifact
`code_version` stamped at the base commit.

## 7. Verification

`scripts/test_domains.sh --all` green (`data indicators engine api frontend
tooling`; e2e skipped by operator default); targeted data suite green;
`trail check` no real conflicts.

## 8. Accepted risks / open work

- `q` degenerates to 0.05 on this sample, so the selector adds nothing here.
- Nominal-window closure keeps the partial `2026-08` in the primary (disclosed,
  with n=10 sensitivity).
- Fake forward tests do not exercise gap numerics.
- Artifact `code_version` is the base commit; the run used the fix tree.
- Determinism holds only up to floating-point reduction order.
- `_gap_mapping` falls back to contiguous when a year lacks Aug/Sep.
- A real test needs a genuine future out-of-sample window (2026-11+) and a
  frozen verdict specification; do not cite this pilot as evidence.
- The higher-power wallet-level within-month estimator remains unimplemented.

## 9. Artifacts

`/tmp/opencode/parallel/1203-adq/` (ledger, briefs, reports, run logs);
`var/factors/rolling_cohort_adaptive_q.json` (gitignored).

## 10. Next session

Start fresh. Do not reload the `parallel` skill here.
