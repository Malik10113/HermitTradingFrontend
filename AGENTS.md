# AGENTS.md

> **HermitTradingFrontend** — a single-user, local-first dashboard for
> prediction-market OHLC data, dynamic technical indicators and NautilusTrader
> backtests, served on the tailnet.
>
> The authoritative design is [`docs/BRIEF.md`](docs/BRIEF.md). This file is the
> working contract: what the project is, what an agent may change, and how a
> change is judged. When the two disagree, the brief wins and this file is
> corrected.

## 1. What this project is

A research instrument, not a trading system. It reads acquired prediction-market
data, renders it as candles, lets the user add indicators and compose a
strategy, then runs a deterministic NautilusTrader backtest and shows the
result.

The user is the owner, on one machine, over Tailscale. There is no sign-up, no
multi-tenancy and no public exposure.

## 2. Non-negotiable boundaries

- **Read-only data.** `/root/FundedBetBacktesting/` and its `data/` are never
  written to, moved or deleted. Open Parquet/DuckDB read-only. All generated
  state goes under `var/`.
- **No live trading.** No order placement, no venue credentials, no account
  management, no fund movement. Backtests only.
- **No arbitrary code.** Strategies come from the built-in catalogue or the
  declarative rule schema. The UI never uploads or evaluates Python. No `eval`,
  no string code generation.
- **No invented numbers.** Every price, metric, probability and timestamp shown
  must come from stored data or a computed artifact. If a value is missing, show
  "not available"; never interpolate, estimate or hard-code a plausible number.
- **No profit claims.** The dashboard reports historical simulation output. It
  does not say a strategy "works", "should" be traded, or will be profitable.
- **UTC only.** All timestamps are timezone-aware UTC; naive datetimes are a
  bug. Nanoseconds at the engine boundary, ISO-8601 in JSON.
- **Tailnet only.** Bind `127.0.0.1`; expose with `tailscale serve`. Never bind
  `0.0.0.0`, never enable Funnel, never add a public URL.

## 3. Stack and layout

| Area | Choice |
|---|---|
| Frontend | React + TypeScript + Vite, TradingView `lightweight-charts`, Tailwind CSS |
| Backend | Python 3.13+, FastAPI, Uvicorn, Pydantic v2 |
| Engine | NautilusTrader 2.x, pinned exactly (currently `2.0.0rc9`) |
| Data | Parquet + DuckDB; Polars for transforms |
| Env | `uv` for Python, `npm` for Node |
| Storage | SQLite for app state; Parquet for bars, runs and artifacts |

```
frontend/            React app; presentation and input validation only
backend/             FastAPI app, API schemas, job orchestration
backend/engine/      Nautilus adapter: instruments, catalog, RuleStrategy, runner
backend/data/        Bar builders, data-version hashing, DuckDB read model
backend/indicators/  IndicatorSpec registry and Nautilus replay adapter
docs/                BRIEF.md, DATA_TRACE.md, DATA_REGISTER.md, CHANGELOG.md, session masters
scripts/             Operational entry points (build bars, build catalog, test)
var/                 Generated: bars/, catalog/, runs/, app.db (gitignored)
tests/               Domain-scoped tests (see §10)
```

Rules:

- `frontend/` never talks to Nautilus or reads Parquet. It calls the API.
- `backend/engine/` is the only place that imports `nautilus_trader`.
- A change that crosses a boundary updates the boundary's contract and its test.
- The repository has one GitHub remote, `origin`
  (`git@github.com:Malik10113/HermitTradingFrontend.git`); `master` is the
  mainline and tracks `origin/master`. Code, docs, tests and trail learnings
  live there; data never does (see §2 and §4).

## 4. Data contract

- The sibling data register is the upstream truth. This repo keeps its own
  `docs/DATA_REGISTER.md` listing only the datasets it reads, with path, license,
  row count, coverage and the rebuild command.
- Register a dataset before the first code path reads it.
- A **data version** is SHA-256 over ordered
  `(path, size, mtime_ns, rows, min_ts, max_ts)` plus the builder version.
  Store it on every bar file and every run. Same data version + same config +
  same code = identical result.
- Never silently fall back to a different source. If the expected path is
  missing, fail with a clear error naming the dataset and the register entry.
- Missing data is explicit: no bar for an empty interval, `is_stale` on a
  stale bar, and a visible gap in the chart.

v1 sources (see the brief for the full table):

- `polymarket/football/football_moneyline_tape.parquet`
- `polymarket/epl/epl_moneyline_tape.parquet`
- `polymarket/sii/markets.parquet`
- `results/polymarket_events.parquet`, `results/big4_matches.parquet`
- `events/espn/summary` (2026 cache) → derived
  `var/lifecycle/match_lifecycle.parquet` from ESPN `keyEvents` kickoff and
  end-regular-time wallclock. Pre-2026 is backfilled via the ESPN scoreboard
  API; missing rows mean `phase = unknown`.

Kalshi and Betfair are v2. Do not add their readers before the adapter lands.

## 5. Instrument and bar contract

- Instruments are Nautilus `BinaryOption` instances, one per outcome token.
- Prices are 0–1 probabilities. Venue precision is recorded, never assumed.
- Order intents are explicit: open long = BUY token; close long = SELL token;
  open short YES = BUY NO; close short = SELL NO. Buying NO is not an exit for
  YES. A market sell is fill-and-kill at the bid, and no naked short is ever
  simulated. The trade list shows the actual side and token.
- Settlement is 0 or 1 at expiry, from the mapped results table.
- Lifecycle phases come only from `match_lifecycle` (ESPN `keyEvents` kickoff /
  end-regular-time wallclock). No row → `phase = unknown`, filter disabled, no
  nominal duration.
- Canonical bar fields: `instrument_id, bar_type, ts_event, ts_init, open,
  high, low, close, volume, trade_count, source, data_version`.
- 1-minute bars are the base (`...-1-MINUTE-LAST-EXTERNAL`). Higher timeframes
  are composite bars (`...-5-MINUTE-LAST-INTERNAL@1-MINUTE-LAST-EXTERNAL`).
- Non-time bars: `TICK`, `VOLUME`, `VALUE`, `RENKO`, and imbalance/runs
  variants. Nautilus 2.x has no range bars; do not promise them.
- Polymarket bars are built from fills: OHLC is last trade, volume is USD
  notional, and `trade_count` is retained.
- Kalshi (v2) will use the same canonical schema from its one-minute quotes,
  retaining bid/ask separately.
- No bar is fabricated for an interval with no trades.

## 6. Indicator contract

- One implementation: Python wrapping Nautilus indicator classes. The chart and
  the backtest use the same computed series. There is no JavaScript indicator
  math.
- Every indicator is an `IndicatorSpec`: id, label, pane, inputs, parameter
  schema (type, min, max, default, step), outputs, warm-up.
- v1: SMA, EMA, WMA, RSI, MACD, Bollinger, ATR, Stochastic, Donchian, VWAP.
- Cache by `(data_version, bar_type, spec_hash)`. A parameter change is a new
  entry, not a mutation.
- Return nulls during warm-up. Never return 0 for "not ready".
- Every indicator has a golden-fixture parity test. A chart value and a backtest
  value that disagree is a release blocker.

## 7. Strategy contract

Two authoring paths, one execution path.

**Built-ins** are curated and versioned, each with a provenance tag naming the
source file (sibling strategy or Nautilus example). v1 set: `nautilus_ema_cross`,
`sma_trend`, `rsi_reversion`, `bollinger_reversion`, `macd_trend`,
`donchian_breakout`, `atr_vol_breakout`, `vwap_reversion`, `buy_and_hold`,
`random_entry`.

**Rules** are declarative JSON, split into four sections:

- `strategy`: indicator instances, entry/exit rules, direction, lifecycle
  filters;
- `execution`: profile, fill timing, fees, slippage, book options;
- `risk`: sizing, maximum position, maximum trades;
- `evaluation`: date range, train/test split.

Operands are price fields, `indicator:<instance_id>:<output>`, lifecycle
variables and constants. Comparators are `gt`, `gte`, `lt`, `lte`,
`crosses_above`, `crosses_below`; boolean nodes are `all`, `any`, `not`, with
capped depth and node count.

Validation happens before a job exists: unknown indicator, out-of-range
parameter, empty tree or malformed operand returns `422` with a field path.
Canonicalise the JSON (sorted keys). The **strategy_hash** covers the strategy
section; the **run_hash** covers strategy + execution + risk + evaluation +
data version + code version.

Execution:

- One `RuleStrategy` Nautilus class interprets the validated JSON at runtime.
- Market orders. Buys walk asks; sells walk bids and are fill-and-kill. Default
  fill timing is the next bar's open; the convention is recorded.
- Sizing: Fixed stake (USD, the tape's notional) or Risk % of bankroll, with
  stake/contracts/max loss/max payout/max profit shown. Fractional Kelly is deferred to v1.1; it needs a
  calibrated probability.
- One position per instrument; no pyramiding in v1.

### 7.1 Execution profiles

One user-facing set of five profiles. Each resolves to an internal cost source
(`none`, `fixed`, `dynamic`) recorded in the manifest, never shown as a second
set of labels.

| Profile | Cost source | Fee | Slippage | Minimum absolute | Fallback |
|---|---|---|---|---|---|
| Frictionless | `none` | 0 | 0 | 0 | none |
| Optimistic | `fixed` | venue | 0 | 0 | — |
| Conservative | `fixed` | venue | 10 bps | 0.001 | — |
| Stress | `fixed` | venue | 25 bps | 0.002 | — |
| Book | `dynamic` | venue | book walk | — | Conservative |

Fill price for a token at `c`:

```
slip      = max(c * slippage_bps / 10_000, min_abs_slippage)
buy_fill  = clamp(c + slip, tick, 1 - tick)
sell_fill = clamp(c - slip, tick, 1 - tick)
```

The formula applies to YES and NO because each token is its own instrument; the
side comes from the open/close intent.

Book uses the latest L2 snapshot with `ts <= decision_ts`, walks asks for buys
and bids for sells up to `max_depth_levels` (default 10), prices impact as
`(VWAP − mid) / mid`, and records partial fills. No queue position.

Fallback is Book → Conservative, never to Frictionless.

- Run-level: no book coverage → effective Conservative with
  `reason: no_book_coverage` and the coverage window in the manifest. The
  preflight warns before submission.
- Fill-level: missing or stale snapshot (older than `book_staleness_s`, default
  60) → that fill at Conservative, `execution_source: conservative_fallback`,
  and the summary reports the fallback rate.
- Invalid profile parameters reject the run; never downgrade to Frictionless.

Results report gross and net, fees/spread/impact, total cost in bps, and the
fallback rate. Net is never shown without its profile badge.

## 8. Backtest contract

- Every run stores `config.json`, `summary.json`, `equity.parquet`,
  `trades.parquet`, `positions.parquet`, `signals.parquet`, `costs.parquet`,
  `diagnostics.json`, `log.txt`, `manifest.json`.
- The manifest records: strategy hash, run hash, data version, lifecycle
  version, signal cache key/hit/source/plan hash, source paths, bar type and
  aggregation chain, requested/effective execution profile, fallback reason and
  rate, book coverage window, evaluation split, holdout reveal count, git SHA,
  Nautilus version, artifact hashes, and the advisory data-quality warnings
  (including `zero_signals`).
- Signal plans are cached in two tiers: the process LRU and
  `var/cache/signals/` (one parquet plus metadata JSON per
  `signal_spec_hash`, atomic temp-file + replace, LRU capped at 128 plans /
  256 MiB). A worker process reuses a plan written by an earlier worker when
  only execution, sizing or evaluation changed.
- Out-of-sample results are hidden behind an explicit reveal. Each reveal
  appends to the holdout ledger; the second reveal for the same
  `(universe, strategy_hash, split)` warns. Execution and sizing changes do not
  reset the count; the experiment records the variant count.
- Workers are separate processes. Nautilus engines are never shared across
  threads or requests. Concurrency defaults to 1.
- Queued → running → complete/failed/cancelled. Progress and logs stream over
  SSE; the UI never polls in a tight loop.
- Cancellation is SIGTERM, then SIGKILL after a grace period. Orphans are reaped
  on startup.
- A run whose data version is absent is `orphaned`; it is shown, not re-run.

## 9. API and UI contract

- API routes live under `/api`; the built frontend is served at `/`.
- Errors are `{code, message, details}` with a stable code.
- Units are explicit in field names (`_usd`, `_bps`, `_ns`) and documented.
- The chart renders server-computed series only. URL state carries instrument,
  bar type, range, indicator specs and run id, so a view is shareable and
  reproducible.
- `POST /api/execution/preflight` returns the requested/effective profile, book
  coverage and a cost estimate before a run is submitted.
- Every page shows the data version; every result page shows the run hash, the
  execution profile, the holdout state and, when they differ, the fallback
  reason.
- Empty, loading, stale and error states are designed, not incidental.
- Accessibility: keyboard navigation, colour-blind-safe palette, sufficient
  contrast in both themes.

## 10. Testing protocol

Domains: `frontend`, `api`, `engine`, `data`, `indicators`, `e2e`, `tooling`.
Run only the domains a change touches, plus their dependents. The runner is a
milestone 0 deliverable with this interface:

```bash
scripts/test_domains.sh --changed
scripts/test_domains.sh --changed --fast
scripts/test_domains.sh --domain engine
scripts/test_domains.sh --all          # before merge
```

Until it lands, run the suite for the area you touched directly:
`npm test` in `frontend/`, `pytest tests/<domain>` in the backend.

- Unit: Vitest for `frontend`; pytest for `backend`, `data`, `indicators`.
- E2E: Playwright against a built app with a small fixture catalog.
- Golden fixtures: one indicator fixture per indicator; one deterministic
  backtest fixture with a known equity curve and trade count; one fixture per
  execution profile (Frictionless, Optimistic, Conservative, Stress, Book) and
  one for Book's Conservative fallback.
- Intent tests: close-long sells the held token, open-short buys NO, and no
  complement purchase is treated as an exit.
- Lifecycle tests: a missing `match_lifecycle` row yields `unknown`; a delayed
  kickoff uses the observed wallclock; no nominal duration is ever substituted.
- Tests never reach the network or the sibling repo. A test that needs data
  uses a checked-in fixture or skips with a reason.
- A test may not pass by mocking the thing under test.

## 11. Working rules

- Read `docs/BRIEF.md` and `docs/DATA_REGISTER.md` before changing data or
  strategy behaviour.
- Use trail before grepping: `trail ask "<task>" --source`. Save a learning when
  a decision, bug cause or correction would otherwise be lost. Run `trail check`
  before committing.
- Commit after each discrete change. Conventional messages. Never commit
  `var/`, credentials, or generated artifacts.
- Push each commit to `origin` (`git push origin master`) once its tests pass
  and `trail check` is clean; never force-push `master`. Work that is not ready
  stays on a local topic branch, rebased on `master` before its first push.
- Keep the sibling repo untouched; if its data is wrong, record it in this
  repo's data register and raise it with the user.
- Prefer boring, deterministic code. No hidden global state, no time-of-day
  dependence, no random seeds outside an explicit fixture.
- When a requirement is ambiguous, ask; do not guess a number, a venue rule or a
  cost assumption.
- Mode calls:
  - **defer** (mandatory when invoked — including via phrases like *"defer"* or
    *"use <model> for everything except orchestration"*): the primary
    `orchestrator` agent performs **orchestration only**. It must **never** read
    repository source files directly, edit/write repository files, or run
    implementation/test commands itself. All exploration goes to
    `recon`/`explore` subagents and all file edits, tests, trail notes/checks,
    commits, and pushes go to `implementer`/`general` subagents (pinned to
    `opencode-go/deepseek-v4.1-flash#high`; see the subagent-model rule
    below when the parent runs on `claude-agent`). Even single-atom tasks or tasks
    that fail the `/parallel` gate must be delegated to a single `implementer`
    subagent in the main checkout (Tier B) rather than executed by the
    orchestrator. Push and update trails after each discrete change via
    subagent.
    **Supervision is orchestration, not implementation.** The orchestrator owns
    each delegated atom's `budget_s`, runs
    `node .opencode/skills/parallel/scripts/watch_run.mjs <run>` between
    dispatches, and intervenes when an atom is overdue or off-track: first a
    `STEER` to the same `sessionID` (≤ 120 words: fact, boundary, one next
    action), then `NARROW` to a fresh executor with a smaller write set, then
    `SPLIT` or `ABANDON`. It must never copy a subagent's transcript, report, or
    diff into its own context or into a successor's prompt: hand off exact
    `path:line` facts, the contract, and the failing command instead. Model
    choice is per attempt — attempt 1 is the pinned flash model; a second
    attempt on the same atom may raise it only together with a narrower write
    set.
  - **Subagent model on `claude-agent`:** when the parent session's model is
    from the `claude-agent` provider, every subagent role that
    `opencode.jsonc` pins to `opencode-go/deepseek-v4.1-flash#high`
    (`explore`, `general`, `recon`, `implementer`, `reviewer`, and any
    other DeepSeek-pinned role) is launched with an explicit
    `model: "claude-agent/haiku#high"` instead. The config pin still applies
    for parents on other providers. A second attempt that raises the model
    (see **defer**) starts from Haiku, not DeepSeek.
  - **wrapup**: write one master doc for the session, delete redundant session
    docs, update trails, push.

## 12. Decision log

| Date | Decision | Answer |
|---|---|---|
| 2026-11-18 | Data | Polymarket only for the MVP; Kalshi and Betfair are v2 |
| 2026-11-18 | Instrument model | One `BinaryOption` per outcome token; explicit open/close intents; buying NO is not an exit for YES; no naked shorting |
| 2026-11-18 | Bars | 1-minute base with resampling, plus tick/volume/value/Renko |
| 2026-11-18 | Frontend | React + TypeScript + Vite; single Research Workspace with secondary Data/Runs/Presets |
| 2026-11-18 | Authoring | Declarative rules **and** a curated built-in catalogue sourced from the sibling strategies and Nautilus examples |
| 2026-11-18 | Indicators | Nautilus/Python for both chart and backtest |
| 2026-11-18 | Hosting | `tailscale serve`, tailnet-only |
| 2026-11-18 | Backtests | Single instrument, long and short |
| 2026-11-18 | Execution | Five profiles: Frictionless, Optimistic, Conservative, Stress, Book; Book falls back to Conservative, never Frictionless |
| 2026-11-18 | Lifecycle | ESPN `keyEvents` kickoff / end-regular-time wallclock; no row means `unknown`, no nominal duration |
| 2026-11-18 | Sizing | Fixed stake (USD, the tape's notional) or Risk % of bankroll; Kelly deferred to v1.1 |
| 2026-11-18 | Holdout | Soft warning plus append-only ledger, keyed by strategy hash and split |
| 2026-11-18 | Remote | GitHub `origin` (`Malik10113/HermitTradingFrontend`); `master` is mainline and every discrete change is pushed after tests and `trail check` |

<!-- trail:start -->
## Trail — repo context graph

This repo is indexed in `.trail/cache/`: small linked markdown nodes that explain each
system and carry exact file:line spans, kept in sync with the code through git.

For ANY task here — understanding how something works, finding where code lives,
or scoping a change — get context from the graph before grepping or opening
source files. Re-ask freely (it's cheap) and reuse literal identifiers you
already have (symbol, error string, file name) as the query. New to this repo?
Run `trail map` first — a token-budgeted orientation (dir clusters, hubs,
hotspots), no LLM, no key.

- Run `trail ask "<your question>" --source` → ranked nodes with the relevant
  code spans inlined (each hit's ≤8-line crux by default; `--full` for whole
  definitions when the crux isn't enough). Match the tool to the task shape:
  for understanding or editing, the top node IS the answer — cite its
  `covers:` file:line spans and edit straight from `--source`. For
  exhaustive tasks ("every occurrence / every caller of this pattern"), ranked
  results are top-N, not complete — run `trail grep "<literal>"` instead
  (exhaustive over indexed files, grouped by enclosing symbol), falling back
  to raw `grep -rn` only for unindexed files.
- `trail skeleton <file>` → every definition's signature + span, ~10× cheaper
  than reading the file; use it to skim an API surface.
- `trail callers <symbol>` gives precomputed, exact edges — who calls this.
  Add `--direction out` for what it calls, or `--depth N` to walk
  transitively for the full blast radius. For structural questions, skip
  ranking and use this directly.
- Or browse: `.trail/cache/INDEX.md` lists every node; follow the links.
- Monorepos and folders of multiple repos rank fairly across sub-projects —
  hits carry `[scope/]` labels naming which one they're from. Narrow with
  `trail ask "<task>" --in <scope>/` once you know where you're working.

If a returned span is truncated ("+N more lines"), open the file at that exact
range before finalizing. Only open source files when a node genuinely lacks a
needed detail, and then at the exact file:line the node points to — never
re-read whole files.

After big code changes, refresh the graph with `trail build` (deterministic,
no API key, $0).
<!-- trail:end -->
