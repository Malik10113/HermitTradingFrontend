# Copy-trade portfolio results (2026-12-06)

Portfolio reporting for the frozen copy-trade matrix. Historical simulation
output only: this document reports what the registered metrics measured, makes
no claim of gain and is not a recommendation. No order was placed, no venue
credential was used and no fund moved.

Artifact: `var/factors/copy_trade_portfolio.json` (12 MB, SHA-256
`a046a265b8c137809a52bd9bed3a5ea1fd0e1f68988fcc4cd39e874bacd90b68`).
Per-trade rows: `var/factors/copy_trade_portfolio_trades.parquet` (24,368 rows).
Note: `var/factors/copy_trade_portfolio_note.md`. All three are generated and
untracked; two consecutive reruns of the same command reproduced them
byte-for-byte.

## Frozen matrix

- Registration: `docs/copy_trade_portfolio_preregistration_2026-12-06.json`,
  canonical SHA-256
  `sha256:7bb227c61090661c9dc8453a562bc7c5117f9a170f8266253df99db844531c2d`.
- Data version:
  `sha256:0016d9222cd1486a375641514cb6ce1b5e829028a5355ba4b6c1d5a1272c7315`
  (hashed factor inputs). Code version:
  `388359bb0280af6dd05872b435e4e6ec6273c721`. Event frame:
  `var/factors/trader_tape_events.parquet`; membership:
  `var/factors/walkforward_consistency.json`.
- Cohorts: A (point-in-time consistency cohort) and B (hindsight set, not a
  tradeable selector; never pooled with A).
- Delay: 30 s. Execution profile: `frictionless`. Exit policy: `first_sell`
  (first wallet sell). Fill model: `wallet_only`.
- Capital: 100,000.00 USD, realised only (`closed_trade_realized_net_pnl_only`);
  open positions are never marked.
- Sizing: `fixed_stake` = 1,000.00 USD per trade; `fixed_fraction` = 1 % of
  bankroll at entry. `risk_to_stop` is part of the frozen matrix but is not
  evaluable under `first_sell` (see below).
- Fees: `null_not_available`. The tape has no fee column, so every figure is
  before fees and is never shown as net of fees.

## Metric definitions and denominators

- Equity at an exit timestamp is the base capital plus the cumulative realised
  net of every exit at or before that timestamp. An unresolved exit books zero
  net and still closes its position.
- Total return is realised net divided by the 100,000.00 USD base capital.
- Max drawdown is the deepest fall of exit-point equity below the running peak
  (the peak series starts at the base capital), expressed in USD, as a
  percentage of the base capital, and as a percentage of the running peak.
- Utilisation is the summed entry cost of open positions divided by realised
  equity at that exit point. Peak utilisation is the maximum of that ratio; the
  time-weighted mean weights each interval between event timestamps by its
  duration.
- Concurrency counts open positions after all events at a timestamp; at equal
  timestamps exits are applied before entries.
- A daily row exists only for a UTC date with at least one exit. Its return is
  that date's realised net divided by the date's start equity. Dates without
  exits are omitted, never interpolated; best and worst day read the daily rows
  only.
- Unresolved exits are counted as trades and contribute zero net.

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
| Peak utilisation | 11.10 % |
| Time-weighted mean utilisation | 0.90 % |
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
| Peak utilisation | 11.06 % |
| Time-weighted mean utilisation | 0.90 % |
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
| Peak utilisation | 15.09 % |
| Time-weighted mean utilisation | 2.44 % |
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
| Peak utilisation | 14.89 % |
| Time-weighted mean utilisation | 2.40 % |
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
The cell is not simulated and no zero PnL is reported. This is a property of the
frozen exit policy, not a data gap.

## Artifacts and reproduction

```bash
uv run python scripts/copy_trade_portfolio.py
uv run python scripts/copy_trade_portfolio.py --note-only
uv run pytest tests/data/test_copy_trade_portfolio_runner.py -q
scripts/test_domains.sh --domain data --fast
```

The runner verifies the registration hash against the pinned value in the
script, stamps the artifact with a `generated_from` block (code version, factor
data version, event-frame and membership paths, registration digest), writes the
artifact and trade parquet atomically, and renders the note from the artifact
only. `--note-only` rejects an artifact whose registration digest differs from
the pinned value or whose provenance block is incomplete.

Observed hashes of this run (identical on a rerun):

- `copy_trade_portfolio.json`: `a046a265b8c137809a52bd9bed3a5ea1fd0e1f68988fcc4cd39e874bacd90b68`
- `copy_trade_portfolio_trades.parquet`: `6f2fa9896a96a1a4c80e32c916dcca3a3a3a13608133268c2ca3870b97318592`
- `copy_trade_portfolio_note.md`: `d8b16b4f180592b44f6dc61de6d64f6a832a212c067e17e27f2b8ab44b2487dd`

## Limitations

- Equity is realised only; open positions are never marked, so the final equity
  is the base capital plus realised net.
- An unresolved exit books zero net by the frozen policy; it is counted and
  never reported as a gain or a loss.
- Fees are unavailable on the tape and stay `null`; every figure is before fees.
- Daily rows cover dates with exits only; a date without an exit has no row and
  no return.
- Utilisation and drawdown are exit-point observations of a historical
  simulation, not continuous marks, forecasts or recommendations.
- Cohort B is a hindsight set and is never pooled with cohort A.
