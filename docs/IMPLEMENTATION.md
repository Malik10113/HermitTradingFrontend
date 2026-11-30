# Implementation notes (v1)

This is the working implementation contract. `docs/BRIEF.md` remains
authoritative for design; this file records how the code satisfies it, the
data semantics the code relies on, and the interfaces between packages.

## Environment

- Python 3.13 via `uv`; dependencies pinned in `pyproject.toml`.
- `nautilus_trader==2.0.0rc9` (the 2.x pre-release named by the brief).
- Node 26 / npm for `frontend/`.
- The sibling data root is read-only:
  `/root/FundedBetBacktesting/data` (override with `HTF_DATA_ROOT`).
- Generated state lives under `var/` (override with `HTF_VAR`).

## Data semantics

### Polymarket tape

`polymarket/{football,epl}/*_moneyline_tape.parquet` is YES-normalised:

- one row per fill, keyed by `condition_id`;
- `condition_id` identifies one binary moneyline leg (home/draw/away), not a
  whole match;
- `price_yes` is the YES-token price; the NO-token price is its complement,
  `1 - price_yes`;
- `usd_amount` is the fill notional in USD; `token_amount` is contracts;
- `side_yes = +1` when the taker ends up long YES;
- `match_key` joins the lifecycle and results spine.

### Markets and tokens

`polymarket/sii/markets.parquet` supplies `condition_id`, `slug`,
`token1` (YES), `token2` (NO), `answer1/answer2`, `end_date` and `outcome_prices`.
One Nautilus `BinaryOption` is created per token:

```
instrument_id = "{market_slug}-YES.POLYMARKET"   # or -NO
```

`market_slug` is unique per leg and readable in the UI. The YES and NO
instruments of a condition are a pair: a long on the primary token buys it, a
short buys the sibling token. Closing always sells the held token.

`results/polymarket_events.parquet` supplies the match spine (`match_key`,
league, event date, home/away names) used to join tape conditions to markets
and results. `backend/data/instruments.py` reads it and
`instrument_index_version` includes it. It is not registered in
`docs/DATA_REGISTER.md`; that register gap is real and must be closed before
the next restore (see the session master's known gaps).

### Settlement

`results/polymarket_markets.parquet` has one row per `(market_id, selection_index)`,
where `market_id` is the `condition_id` and `selection_index = 0` is YES.
`settlement_value` is 0 or 1. We index it into
`var/settlement/settlement.parquet`; when a row is missing the value is unknown
and a run refuses to settle that instrument (the UI says so).

`markets.parquet.end_date` is the expiry used by the instrument and the runner.
It is market metadata, not a verified resolution timestamp; we do not invent
one. When `end_date` is absent, the runner falls back to the settlement index's
`settled_ts_utc` (built from `markets.updated_at` for closed markets) and
records that source on the `SettlementRecord`. When both are absent, a position
is reported as `unsettled`; no value or timestamp is imputed.

### Lifecycle

`scripts/build_match_lifecycle.py` reads the cached ESPN summaries
(`data/events/espn/summary/{league}_{event_id}.json.gz`) through
`data/events/fixture_map.parquet` and writes
`var/lifecycle/match_lifecycle.parquet` with:

```
match_key, actual_kickoff_utc, actual_end_utc, source, precision
```

`source = espn_keyevents`, `precision = observed`. Rows without a `wallclock`
are omitted. `backend/data/lifecycle.py` computes phases from that file only;
a missing row yields `phase = unknown` and no nominal duration.
The rule operand `market_status` uses the observed match end: it is `open`
before that timestamp, `closed` from match end until the indexed settlement
timestamp, and `settled` at or after settlement. A missing lifecycle row yields
`null`; settlement data alone does not infer a market lifecycle.

The default run is offline. `python scripts/build_match_lifecycle.py --backfill`
adds missing fixtures by reading `results/polymarket_events.parquet` as the
match spine, fetching the ESPN scoreboard for each league/date
(`eng.1`, `esp.1`, `ger.1`, `fra.1` for `epl`, `lal`, `bun`, `fl1`) and then the
event summary. Raw responses are cached gzipped under
`var/raw/espn/scoreboard/{league}_{YYYY-MM-DD}.json.gz` and
`var/raw/espn/summary/{league}_{event_id}.json.gz`, so a rerun resumes without
repeating successful requests. Options: `--from`, `--to`, `--leagues`,
`--limit`, `--delay` (default 0.25 s), `--concurrency` (default 1, cap 8),
`--refresh`, and `--stage`. `--concurrency` parallelises summary fetches inside
each league/date group; the shared limiter spaces request starts globally, so
the delay is not multiplied by worker count. Retries and backoff are unchanged,
duplicate scoreboard/summary URLs are coalesced to one request per run, and the
artifact is written once after all workers finish. `--stage` writes
`<out>.next` and atomically replaces the real lifecycle only after success, so
readers never see a partial slice. A cached observation and an existing
artifact row always win over a backfilled one; no wallclock is invented, and
unmatched or incomplete fixtures are reported but not written.

### Bars

Canonical fields: `instrument_id, bar_type, ts_event, ts_init, open, high,
low, close, volume, trade_count, source, data_version`.

- 1-minute bars are built from fills. `open/high/low/close` are last-trade
  prices in time order (`timestamp`, `log_index`); `volume` is USD notional;
  `trade_count` counts fills.
- A token's bars use its own price: YES uses `price_yes`, NO uses
  `1 - price_yes`.
- `ts_event` is the UTC start of the minute bucket; `ts_init` is the bucket
  close (`ts_event + 60s`), which Nautilus bar execution requires.
- Empty minutes produce no bar.
- Higher timeframes are aggregated from 1m bars; a bucket with no 1m bars
  produces no bar.
- Bar types: `...-1-MINUTE-LAST-EXTERNAL`,
  `...-5-MINUTE-LAST-INTERNAL@1-MINUTE-EXTERNAL` (rc9 rendering), and the same for
  15m/1h/1d. The composite's inner specification omits `-LAST` because it is
  implicit; `docs/BRIEF.md` and `AGENTS.md` write the documentation form with
  an inner `-1-MINUTE-LAST-EXTERNAL`, which `parse_bar_alias` accepts and
  normalises. The stored artifact keeps the rc9 composite type.
- Non-time bar types render as `...-100-TICK-LAST-EXTERNAL`,
  `...-1000-VOLUME-LAST-EXTERNAL`, `...-10000-VALUE-LAST-EXTERNAL` and
  `...-10-RENKO-LAST-EXTERNAL` for the default `renko_0.01` brick (0.01 / 0.001
  price tick).
- Non-time bars (`tick`, `volume`, `value`, `renko`) are built from the fill
  stream and use the same canonical schema. A `tick` bar closes every N fills,
  `volume` every N contracts (`token_amount`), `value` every N USD, and `renko`
  every brick of price movement (default 0.01). They are not supported by
  Nautilus bar execution; a run that uses one delivers the bars to the strategy
  with `bar_execution=False` and fills at the next bar's open quote.
- The artifacts are precomputed, so the runner re-types every non-1m series as
  `AggregationSource.EXTERNAL` before adding it to the engine. Nautilus would
  otherwise try to aggregate a composite a second time.

## Indicators and strategy catalogue

`backend/indicators/registry.py` registers **16** `IndicatorSpec`s. The ten
classic indicators are `sma`, `ema`, `wma`, `rsi`, `macd`, `bollinger`, `atr`,
`stochastic`, `donchian` and `vwap`. The six prediction-market / trade-flow
indicators added in `ef9a81c` are:

| id | outputs | meaning |
|---|---|---|
| `logit` | `value` | log-odds of the clipped probability, `log(p/(1-p))` |
| `prob_change` | `value`, `pct` | absolute and percentage probability change over N bars |
| `prob_vol` | `value` | rolling sample std of one-bar probability changes |
| `extreme_dist` | `from_high`, `from_low`, `position` | distance from the N-bar extreme and range position |
| `rolling_volume` | `value`, `sum`, `ratio` | rolling mean/total USD volume and latest-bar ratio |
| `flow_imbalance` | `value`, `signed_volume` | net signed volume / gross volume (bar sign from open→close) |

`backend/indicators/compute.py` has one implementation per id and the chart and
backtest share it. Warm-up returns `null`, never `0`. Every id has a
first-principles reference in `tests/indicators/reference.py` and a parity test
in `tests/indicators/test_parity.py`.

`backend/strategies/builtins.py` is the curated catalogue,
`CATALOGUE_VERSION = "2"`, **15** built-ins: the original ten plus
`flow_momentum`, `large_trade_follow`, `short_horizon_reversion`,
`logit_reversion` and `prob_vol_breakout`. Each entry carries a provenance tag
naming the sibling source. The sibling's decimal-odds `betting_signals`
catalogue is not ported wholesale because it assumes odds `> 1.0` and
back/lay exchange semantics; this dashboard uses 0–1 `BinaryOption` tokens and
explicit BUY/SELL-token intents.

## Nautilus 2.0 notes (verified)

- `BinaryOption` works in the matching engine, but **every quantity passed as
  data or an order must use the instrument's size precision**. Use
  `instrument.make_qty(...)`; a raw `Quantity.from_int` is silently dropped by
  the matching engine (upstream issue #5461).
- Bar execution requires external, time-aggregated bars with
  `ts_init = bar close`.
- A market order submitted from `on_bar` fills at that bar's close. To get the
  configured **next-bar-open** convention we also add one zero-spread
  `QuoteTick` per bar at the bar's open, with `ts_event = open` and
  `ts_init = open + 1 ns`. The strategy queues the intent in `on_bar` (close of
  bar N) and submits it in `on_quote` (open of bar N+1). Bars are added before
  the open quotes, so at a shared timestamp the signal bar closes before the
  next open quote.
- Composite (5m/15m/1h/1d) and non-time bars are replayed to Nautilus as
  precomputed EXTERNAL bars. Only `1m` sets `bar_execution=True`; for every
  other alias the engine receives the bars for `on_bar` but does not generate
  fills from them, and fills come from the next bar's open quote.
- Execution profiles are implemented with a `FillModel` that returns a
  synthetic L1 `OrderBook` at the profiled fill price, and a `FeeModel` that
  charges `fee_bps` of notional. The fill model receives the order and can read
  `order.side` and `order.ts_last`.
- A sell must pass `reduce_only=True`; a CASH account otherwise rejects it as
  a naked short. An exit sells exactly the held quantity, not a freshly sized
  stake.
- Settlement is applied by the analytics layer as an explicit cash flow for
  positions still open at expiry, using the indexed settlement value. The
  settlement *timestamp* is the market metadata `end_date` (the brief's expiry).
  Only when `end_date` is absent does the runner use the settlement index's
  `settled_ts_utc` (built from `markets.updated_at` for closed markets), and it
  records that source. `updated_at` is never used to inflate a holding period
  when `end_date` exists, and the value itself is never inferred from a price.
- Out-of-sample metrics are hidden by the API until an explicit reveal; the
  unrevealed response reports the in-sample slice and `oos_hidden: true`.
  Overall metrics are withheld because they would include the test window. The
  append-only ledger is keyed by `(universe, strategy_hash, split_hash)`; the
  second reveal warns, execution and sizing changes do not reset the count, and
  a new strategy hash increments the variant index.
- `config.acknowledged_warnings` records the preflight warnings the user
  accepted. The runner copies them into `manifest.json`; they are advisory and
  do not block a run.
- `FillModel.get_orderbook_for_fill_simulation` must not raise: an exception
  aborts the fill. Guard all lookups.

## Currency

The Polymarket tape's notional is USD (`usd_amount`). There is no verified GBP
conversion in the stored data, so v1 sizes and reports in **USD**. The UI labels
stake, bankroll and P&L in USD; `bankroll_gbp` is accepted only as a legacy
input alias and normalised to `bankroll_usd`. This corrects the £ wording in the
brief rather than inventing an exchange rate.

Sizing is `risk.sizing` with two modes:

- `fixed_stake`: `value` is the USD stake per entry;
- `risk_pct`: `value` is the percent of `bankroll_usd` (0–100).

`bankroll_usd` must be positive; the engine starts a CASH account with
`Currency("USD")`. Fees, P&L, settlement and book impact are reported in USD
(`_usd`) and basis points (`_bps`). No FX rate is stored, computed or assumed.

## Execution profiles

Resolved once per run and recorded in the manifest:

| Profile | Cost source | Fee | Slippage | Minimum absolute |
|---|---|---|---|---|
| Frictionless | `none` | 0 | 0 | 0 |
| Optimistic | `fixed` | venue | 0 | 0 |
| Conservative | `fixed` | venue | 10 bps | 0.001 |
| Stress | `fixed` | venue | 25 bps | 0.002 |
| Book | `dynamic` | venue | book walk | — |

`slip = max(c * slippage_bps / 10_000, min_abs_slippage)`, buy at `c + slip`,
sell at `c - slip`, clamped to `[tick, 1 - tick]`. Book uses the latest L2
snapshot with `ts <= decision_ts`, walks asks for buys and bids for sells up to
`max_depth_levels`, and falls back per fill to Conservative when the snapshot
is missing or older than `book_staleness_s`. A run with no book coverage is
priced as Conservative with `reason = no_book_coverage`; it never silently uses
Frictionless.

## Caching

- **Indicator series:** in-process LRU (`IndicatorCache`, capacity 32) keyed by
  `(data_version, bar_type, spec_hash, indicator_impl_version)`. Stats are at
  `GET /api/cache/stats`. A parameter change is a new key, not a mutation.
- **Bars:** Parquet files under `var/bars/{instrument_id}/{alias}.parquet`; the
  metadata records `data_version`, `builder_version` and `bar_type`, and a
  matching key is reused without a rebuild.
- **Signals:** a two-tier cache: an in-process LRU (`SignalCache`, capacity 32)
  over a persistent store at `var/cache/signals/`. The key is
  `(data_version, bar_type, strategy_hash, warmup_bars,
  indicator_impl_version)`. A plan is the per-bar truth of every rule tree plus
  the indicator snapshot; it contains no positions, sizes, fees or profiles, so
  a run that changes only `execution`/`risk`/`evaluation` reuses it. The plan
  rows are built from exactly the bars Nautilus dispatches (`bar_to_dict`), so
  plan and runtime truths use the same price precision. `RuleStrategy` still
  owns the entry/exit state machine: it consumes the row truths instead of
  re-evaluating the trees. `lifecycle_version` is stored on the plan and a
  mismatched cached plan is served as a miss (the entry is kept); it is not in
  the key because `run_data_version()` already fingerprints the lifecycle
  parquet. The manifest records `signal_cache` (key, hit, source, rows,
  warm-up, plan hash, true counts), and `log.txt` names the source.
- **Signal store format:** one `<signal_spec_hash>.parquet` (rows) plus
  `<signal_spec_hash>.json` (key, lifecycle version, warm-up, plan hash,
  created-at, row count, true counts) per plan. The JSON is written last with
  temp-file + `os.replace` and is the commit marker; a partial pair, unreadable
  parquet or content-hash mismatch is a miss and both files are deleted. On a
  disk hit the plan is reconstructed and its recomputed `plan_hash` must match
  the metadata before it is served, then the plan is promoted to the memory
  LRU. Eviction is LRU by metadata mtime: at most 128 plans and 256 MiB by
  default, the newest entry is never evicted, and reads/writes are serialised
  by the store lock.
- **Stats:** `GET /api/cache/stats` keeps the indicator cache's flat
  `hits`/`misses`/`size`/`capacity` keys and adds `indicator` and `signal`
  blocks; the signal block reports `memory` and `disk`
  entries/bytes/hits/misses, the disk root and caps.

## Top-trader factor model

`backend/data/factors/` ranks Polymarket football wallets from the fill tape.
The read contract is a point-in-time projection: factor and ranking inputs are
computed strictly before the requested instant, and a market contributes only
once `resolved_ts <= as_of`.

- `var/factors/trader_tape_events.parquet` and
  `var/factors/trader_factor_panel.parquet` are the factor panel;
  `var/factors/trader_model_fit.json` is the walk-forward fit.
- `var/factors/trader_monthly_leaderboards.json` is the cumulative month-end
  series. For each month end from the month of the first fill through the month
  of the last fill, it stores the top 50 for `shrunk_roi`, `net_pnl_usd` and
  `shrunk_clv`, using every fill and resolved market from the start of the tape
  through that month end. It is built once with
  `uv run python scripts/build_trader_leaderboards.py`; the API reads the
  artifact and only rebuilds it when the factor data version or a requested
  floor differs.
- Per-condition PnL uses the same sequential token clamp as the point-in-time
  ranking (`_clamped_token_flows`), so a sell cannot create a naked short and
  buying NO is never treated as an exit for YES.
- The monthly endpoint is ranking-only: it exposes no factor decomposition or
  model weight for a row, because the artifact does not compute them.

## Experiments

`POST /api/experiments` takes a base `RunConfig` and one or two axes of
`{path, values}`. The cartesian product is bounded: 50 variants by default and
200 as a hard cap (`backend/config.py`). Each variant is a standard child run
tagged with `experiment_id`; every variant is retained and none is
auto-promoted. Cancelling the parent cancels its non-terminal children. The
workspace sweep panel exposes one- or two-axis sweeps, a progress table, and a
two-axis heatmap.

## Run artifacts

Every completed run writes `config.json`, `summary.json`, `equity.parquet`,
`trades.parquet`, `positions.parquet`, `signals.parquet`, `costs.parquet`,
`diagnostics.json`, `log.txt` and `manifest.json` under `var/runs/<run_id>/`.
The manifest records the strategy/run hashes, data/code/Nautilus/lifecycle
versions, source paths, instrument and condition, bar type and aggregation
chain, requested/effective execution profile with fallback reason and rate,
book coverage, evaluation split and split hash, risk config and
`acknowledged_warnings`.

`GET /api/backtests/{run_id}` exposes the run detail. Trade rows preserve the
artifact direction (`direction: long|short` and `intent`) separately from the
actual entry order side (`side: BUY`; `close_side: SELL`, or `null` when the
lot settled). `entry_execution_source`/`entry_fallback_reason` and
`exit_execution_source`/`exit_fallback_reason` come from the fill records;
an absent value stays `null`, and a settlement exit has no fill source.
`slippage_usd` is derived from reference vs fill prices when that leg has a
reference, otherwise `null`. `entry_context` is the nearest stored signal at
or before the entry timestamp for the same instrument and entry action; it
carries the signal time, action/condition, reference price, phase and the
persisted indicator snapshot. With no matching signal row the field is `null`.

`positions` is one window per closed trade (`entry_ts`, `exit_ts`, token,
direction/intent, quantity, entry/exit price, `settlement`, `status` and
per-leg execution provenance). `open_positions` lists entries from
`positions.parquet` whose status is `unsettled`; their `exit_ts` is `null`
because no exit was observed. A zero-trade run returns `trades: []`,
`positions: []` and `open_positions: []`.

## Package layout

```
backend/
  config.py              paths, settings, code version
  data/                  versions, sources, bars, instruments, quality,
                         lifecycle, settlement, read model
  indicators/            registry, Nautilus computation, cache
  rules/                 Pydantic schema, validation, canonical hashes, evaluator
  strategies/            built-in catalogue
  engine/                instruments, execution, RuleStrategy, runner, analytics,
                         portfolio optimiser
  jobs/                  queue, subprocess, SSE, cancellation, orphan reap
  api/                   FastAPI routes and schemas
  main.py                app factory
frontend/src/            React workspace
scripts/                 build bars, catalog, lifecycle, test runner
tests/                   domain tests
var/                     generated (gitignored)
```

## API contract

All routes are under `/api`. Errors are `{code, message, details}` with an
HTTP status. Timestamps are ISO-8601 UTC in JSON; bar timestamps are also
available as `_ns` integers. Sizes/notional are `_usd`; probabilities are
0–1; costs are `_bps`.

```
GET  /api/health
GET  /api/meta
GET  /api/instruments?venue=&league=&date=&from=&to=&q=&limit=&offset=
GET  /api/instruments/{instrument_id}
GET  /api/instruments/{instrument_id}/quality?from=&to=
GET  /api/search?q=&venue=&league=&date=&from=&to=&limit=&offset=
GET  /api/bars?instrument_id=&bar_type=&from=&to=&limit=
GET  /api/indicators
POST /api/indicators/preview
POST /api/execution/preflight
GET  /api/strategies
POST /api/strategies
GET  /api/presets  / POST /api/presets
DELETE /api/presets/{preset_id}
POST /api/backtests
GET  /api/backtests?status=&limit=&offset=
GET  /api/backtests/{run_id}
GET  /api/backtests/{run_id}/events        (SSE)
GET  /api/backtests/{run_id}/artifacts/{name}
POST /api/backtests/{run_id}/reveal-holdout
GET  /api/runs/compare?ids=
POST /api/portfolio/optimize
GET  /api/experiments  / POST /api/experiments
GET  /api/experiments/{id}
POST /api/experiments/{id}/cancel
GET  /api/cache/stats
GET  /api/factors/top-traders
GET  /api/factors/top-traders/monthly?metric=&top_k=&min_resolved_markets=&min_notional_usd=&shrinkage_lambda=
GET  /api/factors/traders/{wallet}
GET  /api/factors/model
GET  /api/factors/consensus
DELETE /api/backtests/{run_id}
```

`bar_type` in the API is a semantic alias (`1m`, `5m`, `15m`, `1h`, `1d`,
`tick_100`, `volume_1000`, `value_10000`, `renko_0.01`) or a full Nautilus bar
type string.

### Inventory filters

`GET /api/instruments` and `GET /api/search` share one filter set:

| Query | Meaning |
|---|---|
| `venue` | `polymarket` only in v1. Any other value is `422 bad_venue` with `details.supported`; it never returns every venue silently. |
| `league` | Case-insensitive exact league (`epl`, `lal`, …). |
| `date` | Exact `event_date` (`YYYY-MM-DD`). |
| `from`, `to` | Inclusive `event_date` range (`YYYY-MM-DD`). |
| `q` | Whitespace-separated tokens, all of which must appear in the market, team, match or instrument text. |
| `limit`, `offset` | Page. `total` is the true number of matching rows, never the page length. |

`date` and `from`/`to` are mutually exclusive (`422 ambiguous_date_filter`);
a reversed range is `422 bad_date_range`; a malformed or impossible date is
`422 bad_date`. The filter is over the stored `event_date`; a row with no date
cannot match a date filter and is excluded rather than assumed. `venue` is
reported per instrument from its id suffix (`.POLYMARKET`), not guessed.

`GET /api/search` returns the same items plus `query`, `limit` and `offset`.
The command palette uses it for results beyond the local inventory page.

### Run history

`GET /api/backtests?status=` accepts `queued`, `running`, `complete`, `failed`,
`cancelled` or `orphaned`. An unknown value is `422 bad_status`. The response
carries `items`, `runs`, `total` (true matching count), `status`, `limit` and
`offset`. `orphaned` follows the display rule: a `complete` run whose stored
data version is not the current data version is returned by
`status=orphaned` and excluded from `status=complete`.

### P&L basis

The API echoes `metric_semantics` next to a run's metrics so gross can never be
read as fee-inclusive:

- `gross_pnl_usd` — `(executed exit price - executed entry price) * quantity`.
  Spread and slippage are embedded in the fill prices; fees are **excluded**.
  UI label: "gross after spread, before fees".
- `net_pnl_usd` — gross less `fees_usd`. The fee line is separate; slippage is
  already in the fills and is not subtracted twice. UI label: "net after fees".
- `fees_usd` — venue fees charged as a separate cash line: excluded from gross,
  included in net.
- `slippage_usd` — executed price minus reference price, reported for
  attribution. It is already inside both gross and net.
- `cost_bps_of_notional` — `(fees_usd + slippage_usd) / entry notional *
  10,000`. A cost measure, not a return.

No fee-inclusive "gross" or slippage-excluded variant is invented; the stored
numbers and their definitions travel together.

`GET /api/meta` names the market metadata dataset as
`polymarket/sii/markets.parquet` (and settlement as
`results/polymarket_markets.parquet`). Its `catalog` block is computed from the
stored instrument index: instrument count and first/last fill timestamps. It
does not claim a bar count or a global book window, which are not computable
without extra scans.

`GET /api/bars` response:

```json
{
  "instrument_id": "epl-bou-ars-2024-10-19-bou-YES.POLYMARKET",
  "bar_type": "...-1-MINUTE-LAST-EXTERNAL",
  "data_version": "sha256:…",
  "bars": [
    {"ts_event": "2024-10-19T10:00:00Z", "ts_event_ns": 1729332000000000000,
     "open": 0.42, "high": 0.44, "low": 0.41, "close": 0.43,
     "volume_usd": 1234.5, "trade_count": 17}
  ],
  "has_more": false
}
```

`POST /api/indicators/preview` body:

```json
{"instrument_id": "...", "bar_type": "1m",
 "from": "2024-10-01", "to": "2024-12-01",
 "indicators": [{"instance_id": "ema20", "type": "ema", "params": {"period": 20}}]}
```

Response: `{"series": {"ema20": {"value": [null, …]}}, "warmup": {"ema20": 19},
"data_version": "…", "bars": 1234}`.

`POST /api/execution/preflight` body is the same `execution` block as a run
plus instrument/date, an optional `risk` block, and optional
`indicators`/`warmup_bars`. The response carries `requested`, `effective`,
`fallback_reason`, `book_coverage` (with ISO `from`/`to`, snapshot count and
window) and a `cost_estimate` (per side, in bps and price points), never a
profitability claim. It also returns a `sizing` preview computed by the same
`position_sizing` function the engine uses: `stake_usd`, `contracts`,
`notional_usd`, `max_loss_usd`, `max_payout_usd`, `max_profit_usd` and
`reference_price`; a token with no usable expiry returns the stake with
`contracts: null` rather than an invented quantity. `warmup_bars` is scaled by
the requested timeframe's minutes before the quality check. A dynamic (Book)
estimate reports fee only, with `total_cost_bps: null` and a note that the walk
is not known before execution.

`POST /api/portfolio/optimize` composes 2–10 completed runs into one weighted
portfolio (`backend/engine/portfolio.py::optimize_runs`). The request takes
`run_ids`, `method` (`equal`, `inverse_volatility`, `risk_parity`,
`exponential`, `shrunk_mean_variance`, `three_stage`), `max_weight`,
`vol_window`, `min_periods`, `correlation_penalty`, `max_pair_correlation`,
`kelly_fraction`, `lcb_z` and `bankroll_usd`; unknown fields are rejected. A
non-complete run is `422 run_not_complete`; fewer than two or more than ten
distinct ids is `422 bad_portfolio`. An unrevealed split contributes only
points before `train_end` (`422 invalid_split` when the boundary is missing or
malformed), so the holdout cannot leak. The response carries frozen weights,
Kelly fractions, the pairwise correlation matrix, composed summary metrics,
per-member provenance (`run_id`, `instrument_id`, `strategy_hash`,
`data_version`, `run_hash`), drop reasons and advisory warnings. It is a
historical simulation, never a profitability claim.

`POST /api/backtests` accepts the full config (`strategy`, `execution`,
`risk`, `evaluation`). It returns `{run_id, status, run_hash, strategy_hash}`.
Status is `queued|running|complete|failed|cancelled|orphaned`.

## Testing domains

`scripts/test_domains.sh` maps changed paths to `frontend`, `data`,
`indicators`, `engine`, `api`, `e2e`, `tooling` and runs dependents. Domain
behaviour is now real, not a placeholder: `frontend` runs Vitest when
`frontend/node_modules` exists and skips with a reason otherwise; `e2e` runs
Playwright only when `HTF_E2E=1`; a domain with no tests prints "nothing to
run". `--changed` prints the mapping it used.
