# Handoff — adaptive-q rolling cohort test (2026-12-03)

> **For the next agent. Start a fresh session.** The experiment B pilot is finished and its
> results are set aside: they are **not an input** to this design and must not be used to pick
> the grid, the warm-up, the criterion or the window. If a comparison is wanted later, the pilot
> is a fixed-q comparator row, nothing more.

## 1. What to build

A walk-forward test in which the quantile `q` is chosen **at each decision month from past
realised outcomes only**, with a warm-up period before the first choice. No split into
design/holdout; every evaluated month uses a `q` that was fixed before that month's outcome
existed.

This is a test of the **procedure** ("choose the best of a small q grid on recent realised
performance, then hold the resulting top-q cohort for the next window"), not of one fixed q.

## 2. Procedure (freeze before running)

At each decision month-end `t`:

1. **Eligible pool** at `t`: active within 31 days, ≥ 20 resolved markets, ≥ $10,000 cumulative
   resolved notional. Rank by `shrunk_roi` (ROI-only), as in
   `backend/data/factors/rolling.py`.
2. **Available history `H_t`**: prior decision months `m < t` whose forward window has **fully
   closed before `t`**, i.e. `window_end(m) < month_end(t)`, and whose paired difference is
   non-null. With the 2-trading-month window and 7-day delay this is roughly `m ≤ t−3`
   contiguously; a gap-aware May month enters only after its Aug+Sep window closes (from
   October). Null differences are skipped, never zero-filled.
3. **Warm-up**: the first `W` panel month-ends are history only. No selection and no evaluated
   row until `|H_t| ≥ W_closed`. `W` and `W_closed` are frozen below.
4. **Choose** `q_t = argmax_{q ∈ Q} mean_{m ∈ H_t} (mean_forward_roi(top-q at m) −
   mean_forward_roi(active_10k at m))`. Ties break to the smallest `q`.
5. **Form** `adaptive_member` at `t` = top `max(1, int(round(q_t · n)))` of the eligible pool,
   ranked by `shrunk_roi` desc / wallet asc.
6. **Evaluate** that cohort's forward window (next 2 trading months, 7-day delay, gap-aware:
   May → Aug+Sep).
7. **Aggregate** the evaluated monthly differences vs `active_10k`: mean, sample sd, two-sided
   t with `df = n−1`, Newey–West lag 1, power and MDE at α = 0.05, the `q_t` path, cohort size
   and turnover.

No lookahead: step 4 reads only closed windows; step 6's outcome is never used to choose its own
`q`. The `q_t` path must be identical if any future outcome is perturbed.

## 3. Frozen parameters (proposed; do not tune after seeing results)

| Parameter | Value |
|---|---|
| `Q` grid | `{0.05, 0.10, 0.20}` |
| selection criterion | highest mean past paired difference |
| tie-break | smallest `q` |
| warm-up `W` | 12 panel month-ends before the first selection |
| minimum closed history `W_closed` | 6 months |
| window | next 2 **trading** months |
| decision delay | 7 days |
| eligibility | 31-day activity, ≥ 20 resolved markets, ≥ $10k notional |
| ranking metric | `shrunk_roi` (ROI-only) |
| test | paired monthly mean diff vs `active_10k`, two-sided t, `df = n−1`, NW lag 1, α = 0.05 |
| multiplicity | family size 1 (one procedure); fixed-q comparators are descriptive only |

Write these into a pre-registration note + JSON **before** the first run, with a single
registration hash, exactly like the existing P0-b v2 registration.

## 4. Data facts the runner must respect

- Tape: `polymarket/football/football_moneyline_tape.parquet`, read-only, data version currently
  `sha256:044734f0…808c5a`; panel `2024-08 … 2026-10`, 129,546 rows / 14,051 wallets.
- `2026-06` and `2026-07` have a zero eligible pool (Big-4 off-season) → null differences, not
  zeros. `2026-09`/`2026-10` have no realised window yet.
- Gap-aware decisions: `2025-05` and `2026-05` → same-year Aug+Sep (both exist in the panel).
- Panel cache: `var/factors/rolling_cohort_panel.parquet` (4.7 MB, gitignored). Cold build
  peaks ~8.1 GiB; warm forward aggregation ~7.1 GiB. Keep the cache.

## 5. Implementation plan (suggested atoms)

1. **Selector variant** — `rolling.py#select_rolling_cohort_by_month(panel, q_by_month:
   Mapping[int, float], ...)`: flags `adaptive_member` using a per-month q; same validation and
   tie-break as `select_rolling_cohort`. Unit tests: per-month size, q switching, determinism.
2. **History/selection core** — pure function
   `choose_q_path(monthly_by_q, available_months, q_grid, warmup, min_closed, tie_break)`:
   returns `[{month, q, n_closed, history}]`. Tests: warm-up, closed-window availability,
   no-lookahead (perturb a future month, assert unchanged), tie-break.
3. **Runner** — `scripts/rolling_cohort_adaptive.py`: load/build panel; run `forward_returns`
   once with the six fixed-q cohorts + `active_10k` (needed to build history), derive the
   `q_t` path, add `adaptive_member`, run a second `forward_returns` for the adaptive cohort;
   write an artifact. Do **not** modify `scripts/rolling_cohort_pilot.py`.
4. **Artifact** — `rolling_cohort_adaptive_q_v1`, gitignored under `var/factors/`:
   ```json
   {
     "schema": "rolling_cohort_adaptive_q_v1",
     "data_version": "sha256:...",
     "settings": {"q_grid": [], "warmup_months": 12, "min_closed_months": 6,
                  "window": "next_trading_2", "delay_days": 7, "alpha": 0.05},
     "q_path": [{"month": "...", "q": 0.05, "n_closed": 6, "history": ["..."]}],
     "months": [{"month": "...", "q": 0.05, "cohort_size": 0,
                 "mean_forward_roi": null, "mean_diff_vs_baseline_pp": null,
                 "turnover": null}],
     "summary": {"n_months": 0, "mean_diff_pp": null, "sd_diff_pp": null,
                 "t_stat": null, "power": null, "mde_pp": null,
                 "q_counts": {"0.05": 0, "0.10": 0, "0.20": 0}}
   }
   ```
   No `verdict`, `p_value`, `reject` keys until the pre-registration names them.
5. **Docs** — a results note after the run; a written disclosure of the `q_t` path (how often
   each q was selected). Compare to the fixed-q pilot only as a labelled benchmark row.

## 6. Acceptance

- `scripts/test_domains.sh --all` green; new tests cover warm-up, availability, no-lookahead,
  per-month q sizing, artifact schema and the exit-2 guard.
- A clean-context reviewer checks: no future month enters any `q_t` history; the q path is
  deterministic; nulls are never zeroed; the artifact has no verdict key before registration.
- Run log records wall clock and peak RSS; a single run with the cached panel should stay under
  ~8 GiB and a few minutes.

## 7. Do not

- Do not read pilot results to choose `Q`, `W`, `W_closed`, the criterion, the window or the
  metric.
- Do not add a second layer of tuning (e.g. choose the window at the same time); one adaptive
  degree of freedom is the hypothesis.
- Do not lower the 6-month floor or α, drop null months, or impute zeros.
- Do not touch `/root/FundedBetBacktesting/`; `var/` is the only generated state.
- Do not modify the fixed A2/A3 path or the frozen pilot protocol/runner.
