# Copy-trade portfolio reporting — frozen preregistration (2026-12-06)

> **Status: Frozen 2026-12-06.** This document fixes how portfolio statistics
> are computed for copy-trade runs before the first run. It is a diagnostic
> description of historical simulation output. It makes no claim that any
> cohort, sizing mode or profile is tradeable, and it states no expectation
> about future returns.

- Canonical JSON: [`docs/copy_trade_portfolio_preregistration_2026-12-06.json`](copy_trade_portfolio_preregistration_2026-12-06.json)
- Canonical hash: `sha256:7bb227c61090661c9dc8453a562bc7c5117f9a170f8266253df99db844531c2d`
- Schema: `copy_trade_portfolio_preregistration_v1`
- Capital source: [`docs/copy_trade_sizing_sltp_preregistration_2026-12-04.json`](copy_trade_sizing_sltp_preregistration_2026-12-04.json) `#sizing.bankroll`

## Purpose

Report the portfolio path of a copy-trade run: realised equity, drawdown,
utilisation, concurrency and daily returns. The numbers describe what the
stored trades did. They are not a recommendation and carry no forecast.

## Capital basis

The base bankroll is **100,000 USD**, the capital convention already frozen in
the sizing registration. Equity is realised only:

```
equity_t = base_usd + sum(net_pnl_excl_fees_usd of exits with exit_ts <= t)
```

Open positions are **not** marked to market. An open position contributes its
`entry_cost_usd` to utilisation, never an unrealised gain or loss to equity. An
exit that the tape leaves unresolved books a net of zero and is still counted.

## Drawdown

Two denominators are reported, and neither replaces the other:

- **vs base bankroll** — `(peak_or_t - equity_t) / base_usd`, referenced to the
  100,000 USD starting capital.
- **vs running peak** — `(running_peak_t - equity_t) / running_peak_t`, where
  `running_peak_t` is the maximum equity seen up to and including `t`.

## Utilisation and time-weighted utilisation

Point-in-time utilisation is the sum of `entry_cost_usd` over open positions
divided by `equity_t`. The time-weighted mean is

```
sum(utilisation_i * duration_i) / sum(duration_i)
```

over the intervals between consecutive entry and exit events, so a length of
time with no open position still contributes a zero interval.

## Concurrency

Concurrency is the count of open positions at every entry and exit event. When
an exit and an entry share a timestamp, the exit is applied first, so a slot
freed at `ts` can be reused at the same `ts`.

## Daily returns and empty days

Daily returns are grouped by **UTC** exit date. There is one row per date with
at least one exit. A date with no exit has no row: empty days are omitted, not
filled with a zero.

## Unresolved exits

An unresolved exit is counted with zero net (`counted_with_zero_net`). It stays
in the trade count and the concurrency path; it never contributes a guessed
value.

## Frozen matrix

| Cohort | Delay (s) | Sizing modes | Profile | Exit policy |
|---|---|---|---|---|
| A, B | 30 | `fixed_stake`, `fixed_fraction`, `risk_to_stop` | `frictionless` | `first_sell` |

The 30-second delay is one of the Stage 1 delays frozen in the sizing
registration. Ordering ties break on `(exit_ts, wallet, token_id)` and the
reported value column is `net_pnl_excl_fees_usd`.

## Fees

Fees are `null_not_available`. The tape carries no fee column, so no fee figure
is reported and none is invented.

## Change control

Any change to the capital basis, the metric definitions, the unresolved policy,
the tie-break, the value column or the matrix is a new registration with a new
canonical hash, never an edit to this file or its JSON.
