# Copy-trade portfolio results (2026-12-06)

> Latest re-run (2026-12-12, `remainder_kind`): partial exits with unknown settlement = 0 (0.00 USD). See [Re-run 2026-12-12 (remainder_kind)](#re-run-2026-12-12-remainder_kind).

## Re-run 2026-12-12 (remainder_kind)

Method: the same runner (`scripts/copy_trade_portfolio.py`) and the same frozen inputs, re-executed at code `b0708df` (master). This is not a new registration. The runner now writes the `remainder_kind` column (commits `8d9ec49`, `b6032b7`), so the partial-exit settlement count below is measured for the first time. Registration `sha256:7bb227c61090661c9dc8453a562bc7c5117f9a170f8266253df99db844531c2d`. Data version `sha256:73c737dd9b7085dce03ecc7c25d60422c5eb81f302554fe8324653e13d1ba3c2`. Membership `b47d4999…` (`membership_stale` false). Artifacts (untracked): `var/rerun_1211b/portfolio/copy_trade_portfolio.json` (SHA-256 `9f182622cfc06136a8faf2b716199bc585d82ca951770a4ff90bf7d51eadaad1`) and `copy_trade_portfolio_trades.parquet` (SHA-256 `67d98c3b405547783b533c706139429de249645e6c4b2dc8815b77bcf96d0c99`, 24,918 rows).

The headline figures equal the 2026-12-11 re-run. Key paths: `cells[cohort=…,sizing_mode=…].summary.<metric>`.

| Figure | 2026-12-11 re-run | 2026-12-12 re-run |
|---|---:|---:|
| Cohort A, fixed stake, trades | 10,872 | 10,872 |
| Cohort A, fixed stake, final equity USD | 94,072.39 | 94,072.39 |
| Cohort A, fixed stake, total return | −5.93 % | −5.93 % |
| Cohort A, fixed fraction, final equity USD | 94,004.75 | 94,004.75 |
| Cohort B, fixed stake, final equity USD | 100,910.75 | 100,910.75 |
| Cohort B, fixed fraction, final equity USD | 100,536.20 | 100,536.20 |

**Partial exits with unknown settlement, per config**

- Rule: rows with `remainder_kind = 'unresolved'` and `exit_kind != 'unresolved'`; stake = `entry_cost_usd`.
- Result: **0 rows, 0.00 USD** in every cohort, sizing mode and delay (24,918 rows scanned). `remainder_kind` takes only `null` (24,620 rows) and `settlement` (298 rows); no row carries `unresolved`.
- Not a partial exit: 6 rows have `exit_kind = unresolved` (`entry_cost_usd` sum 65.16 USD), all in Cohort A (fixed stake and fixed fraction). These are unresolved primary exits and book zero net.

Only the figures in this section were checked against the artifact for this run; the other rows of the 2026-12-11 section were not re-checked here.

## Re-run 2026-12-11 (code 0cbd4c6)

Method: the same runner (`scripts/copy_trade_portfolio.py`) and the same frozen inputs, re-executed on code `0cbd4c6` with factor data version `sha256:73c737dd…`. Artifact (untracked): `var/rerun_1211/portfolio/copy_trade_portfolio.json`, SHA-256 `57a907bf92bcf306…`. The values below are read from that artifact's `cells[*].summary`. Covered: trades, final equity, total return, maximum drawdown, peak and time-weighted utilisation, and peak concurrent positions.

Audit context: docs/COPY_TRADE_AUDIT_2026-12-10.md (fix status, batch 2).

| Figure | Published | Re-run 2026-12-11 |
|---|---:|---:|
| Cohort A, fixed stake, trades | 10,597 | 10,872 |
| Cohort A, fixed stake, final equity USD | 92,962.22 | 94,072.39 |
| Cohort A, fixed stake, total return | −7.04 % | −5.93 % |
| Cohort A, fixed stake, max drawdown USD | 9,070.19 | 7,896.45 |
| Cohort A, fixed stake, peak utilisation | 11.12 % | 5.65 % |
| Cohort A, fixed stake, time-weighted mean utilisation | 0.90 % | 0.16 % |
| Cohort A, fixed stake, peak concurrent positions | 100 | unchanged |
| Cohort A, fixed fraction, trades | 10,597 | 10,872 |
| Cohort A, fixed fraction, final equity USD | 92,944.56 | 94,004.75 |
| Cohort A, fixed fraction, total return | −7.06 % | −6.00 % |
| Cohort A, fixed fraction, max drawdown USD | 9,051.55 | 7,964.09 |
| Cohort A, fixed fraction, peak utilisation | 11.08 % | 5.62 % |
| Cohort A, fixed fraction, time-weighted mean utilisation | 0.90 % | 0.16 % |
| Cohort A, fixed fraction, peak concurrent positions | 100 | unchanged |
| Cohort B, fixed stake, trades | 1,587 | unchanged |
| Cohort B, fixed stake, final equity USD | 100,910.75 | unchanged |
| Cohort B, fixed stake, total return | 0.91 % | unchanged |
| Cohort B, fixed stake, max drawdown USD | 5,837.86 | 6,245.16 |
| Cohort B, fixed stake, peak utilisation | 15.11 % | 8.68 % |
| Cohort B, fixed stake, time-weighted mean utilisation | 2.44 % | 0.11 % |
| Cohort B, fixed stake, peak concurrent positions | 65 | 37 |
| Cohort B, fixed fraction, trades | 1,587 | unchanged |
| Cohort B, fixed fraction, final equity USD | 100,542.83 | 100,536.20 |
| Cohort B, fixed fraction, total return | 0.54 % | unchanged |
| Cohort B, fixed fraction, max drawdown USD | 5,884.66 | 6,300.59 |
| Cohort B, fixed fraction, peak utilisation | 14.91 % | 8.54 % |
| Cohort B, fixed fraction, time-weighted mean utilisation | 2.40 % | 0.11 % |
| Cohort B, fixed fraction, peak concurrent positions | 65 | 37 |

**Superseded statements** (original sentence, then the re-run figure):

- §"Correction against the previous artifact": "peak utilisation therefore rises slightly in every cell (for example cohort A `fixed_stake` 11.10 % → 11.12 %)" → cohort A `fixed_stake` peak utilisation is 5.65 % in the re-run.

Partial exits with unknown settlement: 0 rows, 0.00 USD per config on the 2026-12-12 run; see `## Re-run 2026-12-12 (remainder_kind)`.

> Figures below are the original publication; where the table above differs, the re-run supersedes them.

Portfolio reporting for the frozen copy-trade matrix. Historical simulation
output only: this document reports what the registered metrics measured, makes
no claim of gain and is not a recommendation. No order was placed, no venue
credential was used and no fund moved.

Artifact: `var/factors/copy_trade_portfolio.json` (12,801,586 bytes, SHA-256
`6030861671d83b8c422bb07f26dd7ad47c4d8bf8033fb4a7b4a25f47920392f4`).
Per-trade rows: `var/factors/copy_trade_portfolio_trades.parquet` (24,368 rows,
SHA-256 `6f2fa9896a96a1a4c80e32c916dcca3a3a3a13608133268c2ca3870b97318592`).
Note: `var/factors/copy_trade_portfolio_note.md` (SHA-256
`c87a596e751542ee68442fb598b7990d9cf2717d9c3b4dd620fbf646703c27b6`). All
three are generated and untracked; two consecutive reruns of the same command
reproduced the JSON, note and trade rows byte-for-byte.

## Frozen matrix

- Registration: `docs/copy_trade_portfolio_preregistration_2026-12-06.json`,
  canonical SHA-256
  `sha256:7bb227c61090661c9dc8453a562bc7c5117f9a170f8266253df99db844531c2d`.
- Data version:
  `sha256:73c737dd9b7085dce03ecc7c25d60422c5eb81f302554fe8324653e13d1ba3c2`
  (hashed factor inputs). Code version of the observed run:
  `662ddf5eb60a065e3f66259b2e4fd9672c5a7c0d`. Event frame:
  `var/factors/trader_tape_events.parquet`; membership:
  `var/factors/walkforward_consistency.json`.
- Cohorts: A (point-in-time consistency cohort) and B (hindsight set, not a
  tradeable selector; never pooled with A).
- Delay: 30 s. Execution profile: `frictionless`. Exit policy: `first_sell`
  (first wallet sell). Fill model: `wallet_only`.
- Capital: 100,000.00 USD, realised only (`closed_trade_realized_net_pnl_only`);
  open positions are never marked.
- Sizing pins, read from
  `docs/copy_trade_sizing_sltp_preregistration_2026-12-04.json` (file SHA-256
  `sha256:89a99b738cd31612900d341f71fe636e9ff37b5a6a6878e8789e9f1517a7bdb1`)
  and recorded in `generated_from.sizing`: `fixed_stake_usd` = 1,000.00,
  `fraction` = 0.01, `risk_fraction` = 0.005, `fill_model` = `wallet_only`.
- Cap and bankroll pins, from the same registration and recorded in
  `generated_from.sizing.caps` / `generated_from.sizing.bankroll`:
  `max_position_fraction` = 0.05 of bankroll,
  `signal_notional_fraction` = 0.05 of the signal's notional, `token_usd` =
  5,000.00, `market_usd` = 10,000.00, `total_open_cost_usd` = 50,000.00,
  `max_concurrent_positions` = 100, `bankroll.base_usd` = 100,000.00.
  The runner fails closed, before any simulation, if any of these values, the
  three sizing values, the fill model, or `model.PAPER_BANKROLL_USD` versus
  `sltp.BASE_BANKROLL_USD` drifts from the registration.
- Fees: `null_not_available`. The tape has no fee column, so every figure is
  before fees and is never shown as net of fees.

## Membership provenance — frozen Cohort A definition

`var/factors/walkforward_consistency.json` carries
`data_version = sha256:044734f0ce390844356a68730eaa27bbaab7e424297e50b022c01e8aca808c5a`
(file SHA-256
`sha256:b47d4999a305eeeff931380123a3bad76a52eaea6107cee1b80f9fd892322e63`),
exactly the value pinned for the frozen Experiment C membership in
`docs/copy_trade_feasibility_preregistration_v2_2026-12-03.json`
(`data.membership_artifact_data_version`). The artifact records
`membership_stale: false` and asserts that pin before any simulation.

That version is **deliberately different** from the factor data version
`sha256:73c737dd…`: the panel fingerprints the tape, settlement, lifecycle,
results and markets tables with the `walk_forward_cohorts_v3` builder token,
while `factor_data_version()` fingerprints the event-frame inputs with
`trader_factors_v2`. The Stage 1 feasibility registration records the
difference and states that Cohort A is taken frozen, never recomputed. A
runner that compared the two namespaces would reject the frozen cohort on
every run; a runner that treated the difference as staleness would report the
pre-registered membership as out of date. Neither is correct.

The runner fails closed only when the artifact's `data_version` differs from
the pinned Stage 1 value — that is, when the file is not the frozen Cohort A
definition, for example after a rebuild from other sources.
`--allow-stale-membership` remains an explicit opt-in to report such an
artifact with `membership_stale: true`; it is not needed for the frozen file.

## Metric definitions and denominators

- Equity at an exit timestamp is the base capital plus the cumulative realised
  net of every exit at or before that timestamp. An unresolved exit books zero
  net and still closes its position.
- Total return is realised net divided by the 100,000.00 USD base capital.
- Max drawdown is the deepest fall of exit-point equity below the running peak
  (the peak series starts at the base capital), expressed in USD, as a
  percentage of the base capital, and as a percentage of the running peak.
- Utilisation is the summed entry cost of open positions divided by realised
  equity at that same timestamp, sampled at **every entry and exit event
  tick**, not only at exits. Equity is flat across an entry tick; open cost is
  the state after all events at the tick. Peak utilisation is the maximum of
  that ratio, so an entry-only tick can be the peak. The time-weighted mean
  weights each interval between event timestamps by its duration.
- An interval whose equity is zero or negative is excluded from both the
  numerator and the denominator of the time-weighted mean, because the ratio
  is undefined there. The number of excluded intervals is reported as
  `intervals_skipped_nonpositive_equity` (zero in every cell below). A
  zero-length interval carries no duration and is skipped without being
  counted as skipped for non-positive equity.
- Concurrency counts open positions after all events at a timestamp; at equal
  timestamps exits are applied before entries.
- A daily row exists only for a UTC date with at least one exit. Its return is
  that date's realised net divided by the date's start equity. Dates without
  exits are omitted, never interpolated; best and worst day read the daily rows
  only.
- Unresolved exits are counted as trades and contribute zero net.

## Correction against the previous artifact

The previous run sampled utilisation only at exit timestamps, which understated
the peak whenever open cost was highest at an entry. The corrected series
samples every event tick; peak utilisation therefore rises slightly in every
cell (for example cohort A `fixed_stake` 11.10 % → 11.12 %). The time-weighted
mean already used event ticks and is unchanged in definition; its refreshed
values are listed below. Per-trade rows, equity, drawdown and daily returns are
unchanged.

## Cohort A — fixed_stake

| Metric | Value |
| --- | --- |
| Trades | 10,597 |
| Unresolved exits | 3 |
| Final equity | 92,962.22 USD |
| Total return | -7.04 % of base |
| Max drawdown | 9,070.19 USD |
| Max drawdown vs base | 9.07 % |
| Max drawdown vs peak | 8.90 % |
| Peak utilisation (all event ticks) | 11.12 % |
| Time-weighted mean utilisation | 0.90 % |
| Intervals skipped (equity <= 0) | 0 |
| Peak concurrent positions | 100 |
| Daily rows (UTC dates with exits) | 262 |
| Best day return | 2.01 % |
| Worst day return | -2.49 % |

## Cohort A — fixed_fraction

| Metric | Value |
| --- | --- |
| Trades | 10,597 |
| Unresolved exits | 3 |
| Final equity | 92,944.56 USD |
| Total return | -7.06 % of base |
| Max drawdown | 9,051.55 USD |
| Max drawdown vs base | 9.05 % |
| Max drawdown vs peak | 8.88 % |
| Peak utilisation (all event ticks) | 11.08 % |
| Time-weighted mean utilisation | 0.90 % |
| Intervals skipped (equity <= 0) | 0 |
| Peak concurrent positions | 100 |
| Daily rows (UTC dates with exits) | 262 |
| Best day return | 2.01 % |
| Worst day return | -2.45 % |

## Cohort B — fixed_stake

Cohort B is a hindsight set, not a tradeable selector; its numbers describe a
selection made with hindsight and are not an out-of-sample result.

| Metric | Value |
| --- | --- |
| Trades | 1,587 |
| Unresolved exits | 0 |
| Final equity | 100,910.75 USD |
| Total return | 0.91 % of base |
| Max drawdown | 5,837.86 USD |
| Max drawdown vs base | 5.84 % |
| Max drawdown vs peak | 5.84 % |
| Peak utilisation (all event ticks) | 15.11 % |
| Time-weighted mean utilisation | 2.44 % |
| Intervals skipped (equity <= 0) | 0 |
| Peak concurrent positions | 65 |
| Daily rows (UTC dates with exits) | 243 |
| Best day return | 5.80 % |
| Worst day return | -1.44 % |

## Cohort B — fixed_fraction

Cohort B is a hindsight set, not a tradeable selector; its numbers describe a
selection made with hindsight and are not an out-of-sample result.

| Metric | Value |
| --- | --- |
| Trades | 1,587 |
| Unresolved exits | 0 |
| Final equity | 100,542.83 USD |
| Total return | 0.54 % of base |
| Max drawdown | 5,884.66 USD |
| Max drawdown vs base | 5.88 % |
| Max drawdown vs peak | 5.88 % |
| Peak utilisation (all event ticks) | 14.91 % |
| Time-weighted mean utilisation | 2.40 % |
| Intervals skipped (equity <= 0) | 0 |
| Peak concurrent positions | 65 |
| Daily rows (UTC dates with exits) | 243 |
| Best day return | 5.75 % |
| Worst day return | -1.45 % |

## `risk_to_stop` — not applicable

| Cell | Status | Reason |
| --- | --- | --- |
| Cohort A — risk_to_stop | `not_applicable` | `no_stop_in_exit_policy` |
| Cohort B — risk_to_stop | `not_applicable` | `no_stop_in_exit_policy` |

The frozen `first_sell` exit policy carries no stop price, so
`backend/data/copy_trade/sizing.py` returns `invalid_risk` for `risk_to_stop`.
The cell is accepted by `--sizing` and reported as `not_applicable`; it is not
simulated and no zero PnL is reported. This is a property of the frozen exit
policy, not a data gap.

## Artifacts and reproduction

```bash
uv run python scripts/copy_trade_portfolio.py
uv run python scripts/copy_trade_portfolio.py --note-only
uv run pytest tests/data/test_copy_trade_portfolio_runner.py -q
scripts/test_domains.sh --domain data --fast
```

The runner verifies the registration hash against the pinned value in the
script, pins the sizing values, fill model, position-percent and
signal-notional caps, absolute token/market/total-open-cost caps, the
concurrent-position cap and the bankroll to the sizing registration (failing
closed on any drift), records the membership file's own data version and
SHA-256 and asserts it equals the frozen Stage 1 pin (failing closed on a
mismatch unless `--allow-stale-membership` is passed), stamps the artifact with
a `generated_from` block (code version, factor data version, event-frame and
membership paths and digests, the expected frozen membership version, sizing
and cap pins, bankroll and registration digests), writes only under
`<repo>/var/`, writes the artifact and trade parquet atomically, and renders
the note from the artifact only. `--note-only` rejects an artifact whose
registration digest differs from the pinned value or whose provenance block is
incomplete.

Observed hashes of this run (identical on a rerun):

- `copy_trade_portfolio.json`: `6030861671d83b8c422bb07f26dd7ad47c4d8bf8033fb4a7b4a25f47920392f4`
- `copy_trade_portfolio_trades.parquet`: `6f2fa9896a96a1a4c80e32c916dcca3a3a3a13608133268c2ca3870b97318592`
- `copy_trade_portfolio_note.md`: `c87a596e751542ee68442fb598b7990d9cf2717d9c3b4dd620fbf646703c27b6`

## Limitations

- **Membership provenance:** the artifact asserts the frozen Stage 1
  membership pin. If that pin drifts, the run fails closed; the cells are never
  silently rebased onto a different membership. Cohort A is the pre-registered
  Experiment C definition and is not a fresh point-in-time selection.
- Equity is realised only; open positions are never marked, so the final equity
  is the base capital plus realised net.
- An unresolved exit books zero net by the frozen policy; it is counted and
  never reported as a gain or a loss.
- Fees are unavailable on the tape and stay `null`; every figure is before fees.
- Daily rows cover dates with exits only; a date without an exit has no row and
  no return.
- Utilisation, drawdown and daily returns are event-tick or exit-point
  observations of a historical simulation, not continuous marks, forecasts or
  recommendations.
- Cohort B is a hindsight set and is never pooled with cohort A.
