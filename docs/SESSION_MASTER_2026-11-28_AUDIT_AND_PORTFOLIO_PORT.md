# Session master — 2026-11-28 (spec audit, prediction-market templates, portfolio optimisation)

> Supersedes `SESSION_MASTER_2026-11-27_V1_FRONTEND_DATA.md` for current state.
> The brief remains authoritative for design. This file records the full-codebase
> audit and the first portfolio-optimisation slice between 2026-11-27 and
> 2026-11-28, what was measured, and what is still open.

## Goal

Audit every contract in `docs/BRIEF.md` and `AGENTS.md` against the code that
claims to implement it, fix the regressions the audit found, then port the
prediction-market indicators, strategy templates and cross-run portfolio
optimiser from `FundedBetBacktesting/` into the dashboard without inventing a
number or crossing a boundary. The brief, not this file, remains the contract.

## Current state

| Item | Value |
|---|---|
| Build checkout | `/root/HermitTradingFrontend`, `master` at **`ba0bddb`** |
| Production checkout | `/opt/hermit/prod`, detached at **`4757418`** (code cut `891d87c` plus the 2026-11-27 session-master docs) |
| Promotion path | `deploy/promote.sh` — the only supported build → production path; `master` is ready for it |
| Production state | `HTF_VAR=/opt/hermit/var` |
| Build/dev state | `HTF_VAR=/root/HermitTradingFrontend/var` |
| Service | `hermit-frontend.service`, `127.0.0.1:8787` |
| Build data version | `sha256:898cf6ab1b01d2acee425b61dd037c09af04316d686021c7b83e392bb30e12e8` |
| Production data version | `sha256:0b9082529ffa9664f7acbc794e22a0454a72b8bde124dd5301526d87b0416b00` (unchanged since the 2026-11-27 cut) |
| Backend tests | 453 collected: data 87, indicators 105, engine 216, api 43, tooling 2 |
| Indicator registry | 16 specs (10 classic + 6 prediction-market/flow) |
| Built-in strategies | 15 (`CATALOGUE_VERSION = "2"`) |
| Frontend tests | 27 files / **238 passing** |
| Tooling | `scripts/test_domains.sh --domain tooling --fast` → `passed=tooling; blocked=none; failed=none` |

Production serves the 2026-11-27 cut; the audit and portfolio work is only in
the build checkout until `deploy/promote.sh` runs. The production `var/` is
outside the checkout and is never overwritten by a promotion.

## Part 1 — Full-codebase spec audit and bug fixes (`7506424..bffbc66`)

The audit was split by subsystem. Each bullet names the code that now enforces
the contract and the regression it closed.

### Engine and analytics (`7b0e2ee`, `47071d0`, `ffe4b31`, `d6f081b`, `5762d8b`)

- **Hold-to-expiry equity** — `backend/engine/analytics.py` (`build_equity`,
  `analyse`) appends a settlement cash flow at the post-bar expiry timestamp
  when a lot is still open past the last bar. Before this, `metrics.net_pnl_usd`
  (`final_equity - starting_cash`) disagreed with the closed-trade net P&L on a
  buy-and-hold run because the settlement value existed in the trade list but
  not on the equity curve.
- **Partial-exit fee allocation** — `reconstruct_trades` deducts only the
  closing lot's `entry_fee_share` from `lot.entry_fee_usd`; the remainder stays
  attached to the open quantity, so an entry fee is never double-allocated
  across partial exits.
- **`unsettled` is explicit** — when `settled_ts_ns` is missing, the position
  stays `status = "unsettled"` and no `entry_ts_ns` is imputed as an exit
  timestamp. `analytics.analyse` forwards `default_settle_ts_ns` so a run with
  market-metadata expiry still settles, while a truly unknown expiry does not.
- **Three-valued `not`** — `backend/engine/rule_strategy.py`
  (`evaluate_condition`) walks the tree as `True | False | None`; an operand
  that is `None` (indicator warm-up, unknown lifecycle phase) makes its node
  `None`, so `{"not": ...}` can never turn "not ready" into `true`.
  `backend/rules/schema.py` validates the tree shape before a job exists.
- **Embargo validation** — `SplitConfig` accepts
  `(test_start - train_end).days == embargo_days` (the brief's 1-day example)
  and rejects a zero-gap split; `runner.py` excludes trades entered inside
  `(train_end, test_start)` from `in_sample`, so the embargo window is neither
  training nor test data.
- **`RiskConfig.max_trades`** — the cap is enforced by the runner/strategy, not
  just accepted by the schema.
- **200k pagination** — `runner.py` pages `load_bars(..., 200_000)` with a
  `has_more` cursor instead of silently truncating an instrument's history.
- **Exact plan rows** — the signal plan restores `volume` (exact USD notional)
  and `trade_count` from the raw bar rows after `bar_to_dict`, because Nautilus
  bars quantise volume to the size increment and drop trade count. Plan and
  runtime now carry the same tape values.
- **Book leakage guard** — `backend/engine/execution.py` fails closed with
  `missing_decision_timestamp` when `decision_ts <= 0`; a snapshot can never be
  used to price a fill it might postdate.
- **Token-aware NO book** — the Book fill path passes the traded
  `instrument_id`, and `backend/data/books.py`
  `CompactBookProvider.get_snapshot(condition_id, ts_ns, instrument_id)`
  selects `token2` for a `-NO.POLYMARKET` instrument. A short entry that buys
  NO now walks the NO book, not the YES book.
- **Full-series plan cache** — `runner.py` loads the whole primary bar series,
  builds the signal plan over it, and dispatches only the evaluation window to
  Nautilus. A cached plan therefore covers any date range and carries warm-up
  before `start_ns`.
- **Atomic artifacts** — `backend/engine/artifacts.py` writes JSON via
  `path.with_suffix(... + ".tmp")` then `os.replace`, and Parquet via
  `.parquet.tmp` then `replace`; a crash cannot leave a half-written artifact
  that looks complete.

### Data, jobs and API (`db74000`, `d61655f`, `ea6e098`, `5762d8b`)

- **Cross-tape dedupe** — `backend/data/instruments.py` (`_condition_rows`)
  chooses one deterministic `tape_source` per `condition_id` with
  `min(tape_source)` and counts fills only from that tape. EPL conditions that
  appear in both `football_moneyline_tape.parquet` and
  `epl_moneyline_tape.parquet` are no longer counted twice.
- **Relative path hashing** — `backend/data/versions.py` hashes a missing
  file's checkout-relative path, keeping `VERSION_SCHEMA = "relpath-1"` so
  existing cache keys and production runs are not needlessly orphaned. Cache
  metadata is written through `tempfile.mkstemp` before replacement.
- **SPA containment / dataset errors** — `backend/main.py` resolves a fallback
  path and accepts it only when `resolved.is_relative_to(DIST.resolve())` and
  it is a file; any traversal falls through to `index.html`. A missing
  registered dataset returns `503 dataset_missing` from the app handler instead
  of a generic failure.
- **Terminal status immutability** — `backend/jobs/state.py` `update_run`
  appends `AND status NOT IN ('complete','failed','cancelled','orphaned')` to
  any status update, so a late worker or duplicate queue claim cannot
  resurrect a cancelled/finished run or overwrite it with `failed`.
- **Stable holdout variants** — `state.record_reveal` reuses the first
  `variant_index` assigned to a `(universe, split_hash, strategy_hash)` group;
  revealing another strategy in between no longer renumbers it.
- **Window-independent indicator preview** — `services.indicator_preview`
  computes and caches over the full instrument series, then slices the series
  and timestamps to `[from, to]`. Range keys never collide and warm-up precedes
  the requested start.
- **Preflight sizing** — `services.preflight` returns a `sizing` block from the
  same `position_sizing` function the engine uses: `stake_usd`, `contracts`,
  `notional_usd`, `max_loss_usd`, `max_payout_usd`, `max_profit_usd`, plus
  `reference_price`; when the token has no usable expiry it returns the stake
  with `contracts: null` rather than inventing one. `warmup_bars` is scaled by
  the requested timeframe's minutes before the quality check, and
  `PreflightRequest` accepts `indicators`/`warmup_bars`.
- **OOS artifact redaction** — `GET /api/backtests/{id}/artifacts/summary.json`
  applies the holdout gate to the raw artifact: an unrevealed split returns the
  in-sample slice with `out_of_sample: null` and `oos_hidden: true`, matching
  the detail response.
- **Atomic experiment creation** — `POST /api/experiments` validates and
  prepares every variant (`_prepare`) before writing the experiment row or
  submitting any job; one bad variant returns `422 bad_variant` and leaves the
  experiment atomically uncreated.

### Frontend (`ac03739`, `f280d9a`, `7d9cf5f`, `bffbc66`)

- **Warning TDZ crash** — `frontend/src/components/StrategyRail.tsx` declares
  `warnings` above the `config = useMemo(...)` that reads it and includes it
  (with `acknowledged`) in the dependency list. The acknowledgement resets when
  the warning key or instrument changes.
- **Pre-run sizing preview** — the rail renders the preflight `sizing` block
  before submission, labelled with the same USD semantics as the result.
- **Advanced JSON preserved** — `frontend/src/lib/config.ts`
  `buildBacktestConfig` keeps an advanced JSON `direction` and `execution`
  overrides (profile, fee, slippage, book, fill timing) instead of overwriting
  them from the rail controls.
- **Preset round-trip** — `frontend/src/pages/PresetsPage.tsx`
  `presetNeedsFullConfig` returns true when the quick-mode URL would drop
  `risk`, non-default `execution` or `evaluation.split`, so the full config
  travels in `strategyJson`.
- **Single-day ranges** — `frontend/src/lib/strategyValidation.ts` allows
  `start == end` (one match day) and rejects only `start > end`.
- **No stale resources** — `frontend/src/hooks/useApi.ts` `useApiResource`
  clears `data`/`error` when `enabled` becomes false and clears `data` on a
  loader error, so a removed indicator or changed instrument cannot show the
  previous answer.
- **Run progress** — `frontend/src/hooks/useRun.ts` updates `statusRef`
  synchronously on every run read and keeps the slow poll alive after an SSE
  error instead of freezing the view.
- **Runtime-only token** — `frontend/src/api/client.ts` `getAppToken` reads
  `localStorage["htf.app_token"]` only. It deliberately never reads
  `import.meta.env.VITE_APP_TOKEN`, because Vite inlines `VITE_*` values into
  the publicly served `/assets` bundle.
- **YES/NO sibling toggle** — `frontend/src/components/MarketBar.tsx` switches
  between the YES and NO instruments of the same condition by suffix
  (`-YES.` / `-NO.`), with an explicit disabled state when the sibling is not
  recorded.
- **Run actions** — `frontend/src/pages/RunsPage.tsx` exposes `Cancel` for a
  queued/running run and `Delete` for a terminal one; deleting removes the run
  from the comparison/portfolio selection and reloads the list.
- **Saved rules** — `StrategyRail.tsx` loads a saved rule from
  `GET /api/strategies` and saves the current rule via `POST /api/strategies`,
  with idle/saving/saved/error states.

## Part 2 — FundedBetBacktesting templates and portfolio optimisation port (`1ef25de..ba0bddb`)

### Six prediction-market and trade-flow indicators (`ef9a81c`)

`backend/indicators/registry.py` now registers 16 specs; the six new ids are
scored against a first-principles reference implementation in
`tests/indicators/reference.py` and exercised by the parity suite
(`tests/indicators/test_parity.py`, 58 tests):

| id | pane | outputs | warm-up | meaning |
|---|---|---|---|---|
| `logit` | separate | `value` | 0 | log-odds of the clipped probability, `log(p/(1-p))` with `p` in `[eps, 1-eps]` |
| `prob_change` | separate | `value`, `pct` | `period` | absolute and percentage probability change over N bars |
| `prob_vol` | separate | `value` | `period` | rolling sample std of one-bar probability changes |
| `extreme_dist` | separate | `from_high`, `from_low`, `position` | `period - 1` | distance below/above the N-bar extreme and range position |
| `rolling_volume` | separate | `value`, `sum`, `ratio` | `period - 1` | rolling mean/total USD volume and the latest bar's ratio |
| `flow_imbalance` | separate | `value`, `signed_volume` | `period - 1` | net signed volume / gross volume, bar sign from open→close |

`backend/indicators/compute.py` implements the Nautilus-compatible classes and
routes every registry id through one `_impl_for` table. Warm-up still returns
`null`, never `0`; the chart and the backtest consume the same computed series.

### Five ported strategy templates (`339cd56`, `472a515`)

`backend/strategies/builtins.py` gains five prediction-market templates and
bumps `CATALOGUE_VERSION = "2"` (15 built-ins total: the previous 10 plus these
5). Each carries a provenance tag naming the sibling file:

| id | label | core rule | provenance |
|---|---|---|---|
| `flow_momentum` | Flow-Confirmed Momentum | `prob_change` move confirmed by `flow_imbalance` | `polymarket_research/strategies/flow_momentum.py` |
| `large_trade_follow` | Large Trade Flow Follow | relative volume surge + aggressor-signed flow | `strategies/large_trade.py`, `smart_money.py` |
| `short_horizon_reversion` | Short-Horizon Probability Reversion | fade a shock at a recent range extreme, exit at the rolling mean | `backtest/reversion_optimizer.py`, strategy register |
| `logit_reversion` | Logit Odds Mean Reversion | fade clipped log-odds excursions filtered by RSI | `betting_signals/features/probability.py` |
| `prob_vol_breakout` | Probability Volatility Regime Breakout | fast `prob_vol` above baseline + range breakout | `backtest/breakout_optimizer.py`, `regime_grid.py` |

**Why the odds-based `betting_signals` catalogue was not ported wholesale.**
The sibling catalogue is written for decimal odds (`> 1.0`) and exchange
back/lay semantics: a lay is a separate position with its own liability, and
its features assume odds-space returns. This dashboard trades one Nautilus
`BinaryOption` per outcome token at a 0–1 probability, and its intent contract
is BUY/SELL token only; buying the NO token is not an exit for YES and no
naked short is simulated. Porting the odds catalogue verbatim would require
inventing an odds↔probability conversion and a back/lay execution model the
brief forbids. Instead the five templates reproduce the same edge ideas through
the new probability/flow indicators and the existing declarative rule schema;
`logit` gives odds-space mean reversion without changing the instrument model.
`472a515` also makes `short_horizon_reversion`'s zone cross-check reachable and
aligns its provenance string.

### Portfolio optimisation engine (`bbafadd`, `fd98a34`, `c7ba329`, `a7bccb8`)

`backend/engine/portfolio.py` is a pure-function port of
`FundedBetBacktesting/src/polymarket_research/portfolio/{kelly,weighting,allocation}.py`.
No module state, RNG, clock or I/O; every output is derived from stored equity
points.

- **`KellyConfig` / `kelly_stake_fraction`** — frozen defaults
  `fraction=0.25`, `max_stake=0.05`, `min_stake=0.0`, `lcb_z=1.0`,
  `window=60`, `min_periods=5`, `variance_floor=1e-8`. The stake fraction is
  `clip(fraction * lcb_mean / max(variance, floor), min_stake, max_stake)` with
  `lcb_mean = mean - lcb_z * stderr`. Fewer than `min_periods` observations or
  a non-positive LCB returns exactly `0.0` (no evidence means no stake).
- **`cap_weights`** — normalises positive weights, scales to
  `min(1, max_weight * n_positive)` and water-fills any weight above
  `max_weight`; when the cap binds, the shortfall stays in cash rather than
  being levered back into the book.
- **Five weighting rules** (`compute_weights`, `PORTFOLIO_METHODS`):
  `equal`, `inverse_volatility`, `risk_parity`, `exponential` (positive part of
  an exponentially decayed mean, one step = one day),
  `shrunk_mean_variance` (shrinkage toward a diagonal target, PSD projection,
  inverse-vol fallback). `fd98a34` zeroes ineligible risk-parity sleeves and
  excludes pre-start dates from sleeve volatility.
- **`three_stage_allocate`** — Stage 1 requires `min_periods` finite returns
  (never fewer than two) and builds an inverse-volatility baseline; Stage 2
  visits sleeves by ascending volatility (then run id) and drops any sleeve
  correlated at or above `max_pair_correlation` (default `0.95`) with an
  already-kept sleeve, keeping the calmer one; Stage 3 reallocates survivors by
  `1 / (1 + correlation_penalty * mean_positive_correlation)` and applies the
  shared water-fill cap. It returns `weights`, `dropped`, `reasons`,
  `reallocated`, `effective_n`, `max_pair_correlation` and `kept`.
- **`optimize_runs`** — aligns runs on the union of UTC calendar days when they
  span at least three days, otherwise on the union of bar timestamps and emits
  the `intraday_bar_returns` warning. Each sleeve is forward-filled from its
  first observation; steps before that carry `NaN` (never a fabricated flat
  zero) and contribute `0.0` to the composed curve. The composed equity is
  normalised to `100.0` at the first aligned timestamp. `a7bccb8` keeps aligned
  slice positions (`list(returns[id][-vol_window:])`) instead of compacting the
  finite tail before covariance, so a late-starting sleeve pairs the same
  calendar dates as an earlier sleeve.

### API endpoint (`6fe706e`, `c7ba329`)

`POST /api/portfolio/optimize` is defined in `backend/api/routes.py`
(`PortfolioOptimizeRequest`, `extra="forbid"`) and implemented by
`backend/api/services.py::portfolio_optimize`.

- 2–10 distinct `run_ids` (whitespace-stripped, duplicates collapsed);
  anything else is `422 bad_portfolio`.
- Every run must exist (`404 not_found`) and have `status == "complete"`;
  otherwise `422 run_not_complete` with the run id and status.
- A completed run whose split has not been revealed
  (`holdout_reveals == 0`) contributes only points with
  `ts_ns < train_end`; missing or malformed `train_end` fails closed with
  `422 invalid_split`. A revealed run may use its full curve.
- Member provenance includes `run_id`, `instrument_id`, `strategy_hash`,
  `data_version` and `run_hash`; mixed data versions produce a warning and
  per-member `data_version` is returned.
- Request knobs: `method` (six values, default `three_stage`),
  `max_weight=0.35`, `vol_window=20`, `min_periods=5`,
  `correlation_penalty=0.5`, `max_pair_correlation=0.95`,
  `kelly_fraction=0.25`, `lcb_z=1.0`, `bankroll_usd=1000.0`. Invalid values
  return `422 bad_portfolio`.

### Frontend UI (`1ef25de`, `fd5ab3d`)

- `frontend/src/components/results/PortfolioPanel.tsx` (425 lines) is mounted
  on `frontend/src/pages/RunsPage.tsx`. It selects up to `MAX_PORTFOLIO_RUNS =
  10` completed runs from the table, offers the six allocation methods (labels
  describe the method, never a result), and exposes sleeve-cap and Kelly
  fraction controls validated to `[0.05, 1]`.
- The result view shows summary cards (effective sleeves, max pair correlation,
  portfolio Kelly fraction, composed metrics), a member table with weights,
  Kelly fractions and drop reasons, a pairwise correlation matrix, advisory
  warnings, provenance and a historical-simulation disclaimer.
- `frontend/src/api/client.ts` gained `portfolioOptimize`; the response types
  live in `frontend/src/api/types.ts`. `PortfolioPanel.test.tsx` covers the
  request body, below-two disable state, server weights, duplicate drop reason,
  correlation matrix and the warning/disclaimer block.

## Decisions

| Decision | Why | Alternative rejected |
|---|---|---|
| Port five templates, not the whole `betting_signals` catalogue | sibling uses decimal odds + back/lay; dashboard is 0–1 `BinaryOption` tokens with BUY/SELL intents | inventing an odds conversion or lay execution, both outside the brief |
| Align portfolio returns on UTC days (or bar timestamps for short runs) | runs can be multi-day or single-match intraday; a fabricated zero would bias volatility | padding every run to a common bar grid |
| Keep `NaN` before a sleeve's first observation | a late-starting sleeve must be measured over its active window only | forward-filling back to the portfolio start |
| Fail closed on an unrevealed holdout with no usable `train_end` | optimisation must not see OOS history | silently using the full curve or truncating at today |
| Keep `VERSION_SCHEMA = "relpath-1"` | relative path hashing fixes missing-file collisions without changing keys for existing data | `relpath-2`, which would orphan every existing production run |
| Read the app token only from `localStorage` | Vite inlines `VITE_*` into the unauthenticated `/assets` bundle | a build-time `VITE_APP_TOKEN` fallback |
| Append post-bar settlement to equity | net P&L must agree with closed-trade net P&L on hold-to-expiry runs | leaving the last equity point before settlement |

## Verification

- `scripts/test_domains.sh --domain tooling --fast` →
  `passed=tooling; blocked=none; failed=none`.
- `frontend`: 27 test files / 238 tests passing (includes
  `PortfolioPanel.test.tsx`, `MarketBar.test.tsx`, `RunsPage.test.tsx`,
  `PresetsPage.test.tsx`, `config.test.ts`).
- Backend collection: data 87, indicators 105 (16 specs), engine 216
  (27 built-in catalogue tests, 28 portfolio tests, 22 analytics, 35 rule
  strategy, 8 runner expiration, 44 execution), api 43 (13 portfolio tests),
  tooling 2.
- The portfolio fixes are covered by `tests/engine/test_portfolio.py` (28) and
  `tests/api/test_portfolio.py` (13): staged-start volatility, intraday
  alignment, min-periods eligibility, duplicate collapse, in-sample
  truncation, fail-closed split, data-version warnings and member provenance.
- Not measured this session: Playwright e2e (gated by `HTF_E2E=1`); browser
  checks of `PortfolioPanel` at small viewports; live promotion (not run).

## Known limitations and next steps

1. **Promote the build.** Run `deploy/promote.sh` to move `master` (`ba0bddb`)
   to `/opt/hermit/prod` on `127.0.0.1:8787`, then verify `/api/health`,
   `/api/meta`, `/api/strategies` (15 entries), indicator preview with a new
   flow indicator, and `POST /api/portfolio/optimize` against two completed
   production runs. Production still serves the 2026-11-27 cut.
2. **Optional fill-level flow.** `flow_imbalance` is derived from bar
   open/close volume because the canonical bar carries no aggressor flag. A
   `backend/data/trades.py` read model over the fill tape (`side_yes`,
   `usd_amount`) would expose true tick-level aggressor flow; it is not
   required by the brief and must be registered as a data source first.
3. **Optional fractional-Kelly single-run sizing.** `kelly_stake_fraction`
   exists in `backend/engine/portfolio.py`, but `SizingConfig.mode` is still
   only `fixed_stake | risk_pct`. Adding `fractional_kelly` would need trailing
   per-run trade returns and a documented calibration; deferred to v1.1 with
   the rest of Kelly sizing.
4. **Optional frontend decomposition.** `StrategyRail.tsx`, `SweepsPanel.tsx`
   and `PriceChart.tsx` are the largest components; splitting them is a
   readability change with no behaviour change.

The portfolio output is a historical simulation summary, not investment
advice: no weight, Kelly fraction or metric says a strategy works or should be
traded.

## Commit map

| Area | Commits |
|---|---|
| Engine/analytics audit | `7b0e2ee`, `47071d0`, `ffe4b31`, `d6f081b`, `5762d8b` |
| Data/jobs/API audit | `db74000`, `d61655f`, `ea6e098`, `5762d8b`, `e14fce0`, `95d74b6` |
| Frontend audit | `ac03739`, `f280d9a`, `7d9cf5f`, `bffbc66` |
| Prediction-market indicators | `ef9a81c` |
| Strategy templates | `339cd56`, `472a515` |
| Portfolio engine | `bbafadd`, `fd98a34`, `c7ba329`, `a7bccb8` |
| Portfolio API | `6fe706e`, `c7ba329` |
| Portfolio UI | `1ef25de`, `fd5ab3d` |
| Trail/docs | `1ccea78`, `ba0bddb` |

## Next step

Promote `ba0bddb` with `deploy/promote.sh`, then re-run the domain suite and
check the live endpoints. Everything else on the list is optional and can wait
for a product decision.
