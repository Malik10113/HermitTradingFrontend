# Handoff — from adaptive-q research to a measured strategy (2026-12-03)

> **For an agent starting fresh. Read this whole note, then start at §9.**
> Everything below is descriptive. Nothing here is a verdict, a significance
> claim or a profitability claim.

## 1. Start here / one sentence

The adaptive-q work is finished and descriptive: the selector chose `q`, the
cohorts were measured, and the result is one paired-difference series on a
27-month panel. The next job is to turn that selection signal into a **measured
strategy and a higher-power estimator using the panel that is already on disk**.

**Do not gate current work on data that does not exist.** The working dataset is
the panel through `2026-10` (tape ends `2026-10-04T23:59:28Z`). A later
out-of-sample check on a future tape is optional future validation, not a
prerequisite for §6 A–C. Do not write "we need 2026-11+ before we can proceed"
in a status update, a note or another handoff.

## 2. What is already done

Commits on `master` (oldest first):

| Commit | What landed |
|---|---|
| `3d52ce9` | Pre-registration note + machine JSON for the adaptive-q procedure (`Q = {0.05, 0.10, 0.20}`, warm-up 12) |
| `e99a965` | `rolling.select_rolling_cohort_by_month` — per-month-`q` cohort selector |
| `c236227` | `backend/data/factors/adaptive.py` — `choose_q_path`, `summarise_adaptive` |
| `c43dead` | `scripts/rolling_cohort_adaptive.py` + 17 tests + `test_domains.sh` attribution |
| `a46bd65` | First run + `EXPERIMENT_B_ADAPTIVE_Q_RESULTS_2026-12-03.md` + CHANGELOG |
| `dbecee5` | Review fixes: data-coverage disclosure, comparator identity, pinned window boundaries |
| `6effdca` | Pre-registration for the exploratory 1/3/5 variant (`Q = {0.01, 0.03, 0.05}`, warm-up 6) |
| `cca6a00` | 1/3/5 run + `EXPERIMENT_B_ADAPTIVE_Q_135_RESULTS_2026-12-03.md` |
| `3bd23fb` | Turnover/disclosure correction, 1/3/5 session master, session close |

Artifacts (gitignored, one machine, under `var/`):

- `var/factors/rolling_cohort_panel.parquet` — the wallet-month panel (4.7 MB).
  Keep it; a cold rebuild peaks ~8.1 GiB.
- `var/factors/rolling_cohort_adaptive_q.json` — first adaptive run.
- `var/factors/rolling_cohort_adaptive_q_135.json` — 1/3/5 variant.

Session masters: `docs/SESSION_MASTER_2026-12-03_ADAPTIVE_Q.md` and
`docs/SESSION_MASTER_2026-12-03_ADAPTIVE_Q_135.md`. Open ledgers:
`/tmp/opencode/parallel/1203-adq/` and `/tmp/opencode/parallel/1203-adq135/`
(briefs, reports, run logs; local to this machine, not committed).

## 3. Facts to reuse (do not re-derive)

- Data version `sha256:044734f0ce390844356a68730eaa27bbaab7e424297e50b022c01e8aca808c5a`
  (abbreviated `sha256:044734f0…808c5a`).
- Panel: 129,546 rows / 14,051 wallets / 27 months, `2024-08` … `2026-10`.
  One row per `(wallet, month)`; columns include `wallet`, `month`,
  `month_index`, `month_end`, `resolved_markets_count`, `cum_notional_usd`,
  `cum_pnl_usd`, `active_within_31d`, `raw_roi`, `shrunk_roi`, `active_10k`,
  `a2_scalable_sharp`, `a3_whale_sharp`, `random_active`, `data_version`.
- Tape last event `2026-10-04T23:59:28Z` (epoch `1791158368`), so `2026-10` is a
  partial month.
- Gap months `2025-05` and `2026-05` map to the same year's **Aug + Sep**
  window; June/July are never filled in.
- Zero-pool months: `2025-06`, `2025-07`, `2026-06`, `2026-07` — empty eligible
  pool, null differences, not zeros.
- Unrealised: `2026-09`, `2026-10` (no fill after their window opens).
  `2026-08` is a **partial** window (scored through the tape's last event).
- Eligibility used by both registrations: active within 31 days, ≥ 20 resolved
  markets, ≥ $10,000 cumulative resolved notional; rank by `shrunk_roi`
  (ROI-only); baseline cohort `active_10k`.
- Window: next 2 **trading** months, 7-day decision delay.
- The first adaptive series selected `q = 0.05` in all 15 evaluation months, so
  it is **the same cohort** as the fixed-q pilot's `q = 0.05` series, month for
  month. It is a second runner over one cohort, **not independent
  corroboration**. Do not present the two runs as agreeing evidence.

## 4. Results in one table

Both rows are paired monthly mean forward-ROI differences vs `active_10k`, in
percentage points. `power` and `mde_pp` are design quantities from the observed
spread, not test results. Neither row is a verdict; both are exploratory and
descriptive, and the 1/3/5 row cannot confirm anything because its grid and
warm-up were chosen after the first run and the pilot were seen.

| Run | `q` grid | warm-up | `q` selection | `n` months | mean diff | sd | NW lag-1 `t` | power @ α=0.05 |
|---|---|---|---|---:|---:|---:|---:|---:|
| first adaptive | `0.05/0.10/0.20` | 12 | `0.05` in 15/15 | 11 | +26.30 pp | 56.72 | 1.71 | 0.245 |
| 1/3/5 variant | `0.01/0.03/0.05` | 6 | `0.01` 11/18, `0.05` 7/18, `0.03` 0/18 | 12 | +32.20 pp | 60.50 | 1.98 | 0.361 |

Say this plainly when quoting it: the 1% cohorts are **1–24 wallets** per month
(median ~3 in the earliest months), so both the evaluated differences and the
`q` path that selected them are noisy. The first adaptive run's `q` never moved
off the smallest grid point, so the adaptive procedure added no selection
variation on this sample.

Full monthly tables, `q` paths and the n−1 sensitivities are in the two results
notes; take numbers from there, not from memory.

## 5. Accepted limitations (do not silently "fix")

- `2026-08` is a partial window and stays in the primary summary; the n−1
  sensitivity in each results note is post-hoc.
- 1% cohorts are 1–24 wallets; the early selection history rested on 1–2-wallet
  cohorts.
- The artifact `settings` block omits some frozen fields (e.g. eligibility
  activity days, gap rule, selection criterion); the registration JSON is the
  authority for them.
- Determinism holds up to floating-point reduction order (monthly means come
  from a parallel aggregation); artifacts are not bit-identical run to run.
- Fake-forward unit tests do not exercise the gap-numeric path.
- `q` degenerates to the smallest grid point on this panel.

Changing any of these needs a new test and a new frozen spec, not a quiet edit.

## 6. Next work, in priority order, all on the existing panel

### A. Fragility check on the 1% cohorts (cheap, do first)

Post-hoc, explicitly labelled as such, on the stored 1/3/5 artifact and panel:

1. Report the **cohort-size distribution** across the 18 evaluation months
   (count, min, median, max, and how many months have < 10 members).
2. Recompute the summary restricted to months whose cohort has ≥ 10 and ≥ 20
   members; report `n`, mean, sd, `t`, power for each cut.
3. Recompute with **winsorized** wallet ROI (state the bound, e.g. 1%/99% of
   the cohort's forward ROI) before the monthly mean.
4. Drop the **single largest contributor** (the month with the largest absolute
   paired difference — `2026-01`, +214.31 pp in the 1/3/5 series) and report the
   summary without it.

Deliverable: a short note with one table, headed "post-hoc, not registered".
This decides whether a strategy is worth building at all: if the result lives
in 1–3 wallets and one month, say so and stop.

### B. Wallet-level within-month estimator (higher power)

This is the measurement the P0-b handoff named. It uses all wallet-months
instead of 12–17 monthly means.

- Unit of observation: `(wallet, decision_month)`.
- Outcome: forward-window ROI from `walkforward.forward_returns(...)` with
  `cohort_names=("adaptive", "active_10k")` and `window_mode="next_trading"`
  plus the `may_to_same_year_aug_sep` mapping, exactly as the runner does.
- Model: outcome ~ cohort indicator + **month fixed effects**, **standard
  errors clustered by wallet**, winsorized ROI. Report the cohort coefficient,
  its clustered SE, `n` observations, `n` wallets, `n` months.
- Choose and write down the winsorization rule and the clustering level
  **before** running it; one specification, no grid.
- Place it in a new module (e.g. `backend/data/factors/within_month.py`) with
  unit tests for: month-FE absorption, cluster-robust SE against a hand-computed
  small fixture, winsorization bounds, null-outcome rows dropped not zeroed, and
  determinism. No network, no sibling-repo reads.

Deliverable: module + tests + a descriptive note. Report power/MDE alongside so
a reader can see whether the route actually bought power.

### C. First strategy definition and backtest

Pick **one** expression and freeze it before coding:

> Month-end rebalance into the top-`q` cohort (use the frozen `q` the selector
> actually chose; do not re-tune), equal weight, hold to the next rebalance or
> to settlement, one position per market/token.

Then:

1. **Read-only recon first.** Map wallet fills to markets/tokens/settlement.
   The event contract in `backend/data/factors/tape.py` already carries
   `wallet`, `condition_id`, `token_symbol`, `side`, `exec_price`,
   `signed_tokens`, `price_yes`, `timestamp`, `yes_settlement`,
   `token_settlement`, `settlement_known`, `resolved_ts(_utc)`. Confirm, on the
   panel's months, that these cover the cohort's fills and that settlement maps
   per `(condition, token)`. Write the mapping down; do not start coding the
   backtest until the recon note exists.
2. **Backtest with the existing profiles.** Use the engine's execution profiles
   at minimum `conservative` and `stress` (`backend/engine/execution.py`,
   `PROFILES`, `profiled_fill_price`, `calculate_cost_estimate`). Book can come
   later; if it is used, its fallback is Conservative, never Frictionless.
3. **Report** gross vs net, fees, spread/slippage cost, turnover, number of
   rebalances, and capacity (notional actually available in the cohort's
   markets per month). No live orders, no venue credentials.

Deliverable: a frozen strategy spec note + a backtest result note + the stored
run artifacts. The dashboard's backtest contract (`AGENTS.md` §8) applies.

### D. Freeze the analysis spec before A–C run

Before running A, B or C, write the estimator/backtest definitions into one
spec note (or extend the existing registration format): unit of observation,
outcome, winsorization, clustering, fixed effects, strategy expression,
rebalance rule, profile set, and what counts as in-sample. Label everything
in-sample/descriptive. A change after seeing output is a new spec with a new
hash, not an edit.

## 7. Where to look

| Concern | Path |
|---|---|
| Per-month-`q` selector, eligibility, turnover | `backend/data/factors/rolling.py` (`eligible_wallets`, `select_rolling_cohort_by_month`, `monthly_turnover`) |
| `q`-path choice + summary statistics | `backend/data/factors/adaptive.py` (`choose_q_path`, `summarise_adaptive`) |
| Runner, gap mapping, artifact schema | `scripts/rolling_cohort_adaptive.py` (`build_artifact`, `_forward_with_gaps`, `_gap_mapping`) |
| Forward ROI/PnL per wallet-month | `backend/data/factors/walkforward.py` (`forward_returns`) |
| Realised wallet-month returns, PnL clamping | `backend/data/factors/returns.py` (`wallet_month_returns`, `_condition_pnl`) |
| Forward targets, settlement, ledgers | `backend/data/factors/targets.py` (`build_forward_snapshot_targets`, `_settlement_column`) |
| Event contract / tape columns | `backend/data/factors/tape.py` (`_EVENT_COLUMNS`) |
| Execution profiles, fills, cost estimate | `backend/engine/execution.py` (`PROFILES`, `profiled_fill_price`, `calculate_cost_estimate`) |
| Run execution, manifest, artifacts | `backend/engine/runner.py` (`prepare_run`, `execute_run`) |
| Registrations | `docs/experiment_b_adaptive_q_preregistration.json`, `docs/experiment_b_adaptive_q_135_preregistration.json`, and the two `*_PREREGISTRATION_2026-12-03.md` notes |
| Results | `docs/EXPERIMENT_B_ADAPTIVE_Q_RESULTS_2026-12-03.md`, `docs/EXPERIMENT_B_ADAPTIVE_Q_135_RESULTS_2026-12-03.md` |
| Prior power argument | `docs/P0B_V2_HANDOFF.md` §3 (the wallet-level estimator route) |
| Trails | `trail ask "adaptive q cohort" --source`, `trail ask "wallet clustered standard errors" --source` |

Test scope for this work: `data` (and `tooling` if a script's CLI changes);
run `scripts/test_domains.sh --domain data`. Full suite before merge.

## 8. Do not

- Do not run another `q`/warm-up grid variant on this panel without a new frozen
  spec and a new registration hash. The 1/3/5 variant was already chosen after
  seeing earlier output; another sweep compounds that.
- Do not tune anything after seeing output; do not re-pick `q` because the
  fragility check looks bad.
- Do not gate A–C on a 2026-11+ tape or any future data.
- No live trading, no order placement, no venue credentials.
- Do not write to `/root/FundedBetBacktesting/`; `var/` is the only generated
  state.
- Do not describe any result as profitable, significant, working or tradeable.
- Do not modify the frozen fixed-q pilot path or the two existing
  registrations; new work gets new files.

## 9. First action

Two things, in this order:

1. **A** — the 1% fragility check on the existing artifact + panel (cheap, a
   short note; no new run of the adaptive procedure).
2. **C's read-only recon** — confirm the tape fields that map wallet fills to
   `(condition, token, settlement)` and note the exact columns and joins. It
   gates C and costs nothing.

Do not start another adaptive-q run. Do not wait for new data.
