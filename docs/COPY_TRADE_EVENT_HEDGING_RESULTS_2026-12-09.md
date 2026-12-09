# Copy-trade event-level hedging — results (2026-12-09)

> Historical descriptive measurement only. This is **not evidence of profitability**, not a
> significance claim and not a trading recommendation. No order was placed, no venue credential
> was used and no fund moved.

- Registration (frozen before the run):
  `docs/copy_trade_event_hedging_preregistration_2026-12-09.json`
  (`sha256:323c5964cd9f05ab35c7e926a0487b1231943c5bcb208502ae4a27edc0cdcdcf`)
- Artifact: `var/factors/copy_trade_event_hedging.json` (generated, not committed),
  `_trades.parquet`, `_note.md`
- Data version: `sha256:a38035d29c8dae72b01ab798e21f7c39544c1e9409efde84f11c7642a1a3390e`
- Run at code `0c932cd`; runner wall clock 72 s, peak RSS 3.9 GiB.
- The registration was not edited after the run.

## Question and definition

At the moment a followed wallet's BUY fill becomes a copy signal, was that wallet's **match-level
event book** hedged? `event_hedged` is true when the wallet held YES shares above `1e-9` in at
least two distinct outcome legs (`home`, `away`, `draw`) of the same `match_key`, using only its
own fills strictly before the signal timestamp. Same-second events are excluded and counted. This
is match-level and is deliberately **not** a re-report of the condition-level `hedge_effect`
table in `copy_trade_wallet_inventory`.

The primary outcome is the copied fill's stored `markout_bp_30s`, with a percentile bootstrap
interval resampling whole `condition_id` clusters (1,000 draws, seed 0). The secondary outcome is
settlement PnL `shares * token_settlement - cost_usd` where settlement is known; unresolved rows
are counted, never zeroed.

## Coverage

| Item | Count |
|---|---:|
| Panel signal rows | 1,361,013 |
| Tape rows loaded for those wallets/matches | 2,005,854 |
| Event rows kept after validation | 2,005,848 |
| `(wallet, match)` groups | 57,313 |
| Signals in the primary table | 491,044 |
| Excluded: same-second tie | 478,833 |
| Excluded: unreachable 30 s markout | 391,136 |
| Unresolved settlement (secondary only) | 59 |
| Invalid event rows dropped | 6 |

The primary table covers 36.1% of panel signals. The two exclusions are structural: a wallet that
trades another leg of the same match in the same second has no unambiguous pre-signal book, and a
signal with no later print in the 30 s window has no markout. Neither is imputed.

## Event-hedge mix

| `event_hedged` | Signals |
|---|---:|
| no | 652,513 |
| yes | 708,500 |

| Legs held at the signal | Signals |
|---|---:|
| 0 | 75,704 |
| 1 | 359,096 |
| 2 | 190,942 |
| 3 | 735,271 |

## Primary: 30 s markout by pre-signal event-hedge state

| `event_hedged` | n | mean bp | 95% cluster CI | condition clusters |
|---|---:|---:|---|---:|
| no | 215,291 | +71.39 | [+53.77, +96.49] | 5,416 |
| yes | 275,753 | +132.88 | [+107.06, +162.70] | 5,027 |

The difference in means is +61.49 bp in this sample. The intervals do not overlap, but this is a
descriptive split of the same panel, not a pre-registered causal contrast: wallets that hold
multi-leg event books may differ in size, latency, league, phase and selection, and no covariate
adjustment was registered. It says that in this sample the copied fills of event-hedged wallets
had a higher 30 s markout than the copied fills of single-leg wallets; it does not say hedging
causes the difference or that either group is tradeable after costs.

## Secondary: settlement PnL by pre-signal event-hedge state

| `event_hedged` | n | resolved | unresolved | total USD | mean USD |
|---|---:|---:|---:|---:|---:|
| no | 652,513 | 652,464 | 49 | +11,577,192.10 | +17.74 |
| yes | 708,500 | 708,490 | 10 | +3,311,713.19 | +4.67 |

These are gross, settlement-only figures over every panel signal with a known outcome, not the
primary included set; they carry no fees, slippage, delay, sizing or capital constraint and are
dominated by a small number of large positions. They are reported because the registration
declares them, not as an edge claim.

## What this does not show

- No chain ledger: conversions, merges and transfers are unobserved, so the reconstructed book is
  a lower bound on what the wallet actually held. The tape also records 81.1% of sell USD as
  fill-level naked; a sell with no recorded buy has cause `unknown`.
- No book: 2025 and earlier have no L2 snapshots, so there is no spread, depth or book-walk claim.
- No costs beyond the stored markout: no fee regime, slippage, delay or capacity was applied.
- No grid, no subgroup search, no significance test beyond the registered interval, and no
  prospective holdout. The panel is a union of membership variants; Cohort B is hindsight.

## Correction before any result was quoted

The first run produced an empty primary table: the tie rule counted each signal's own tape fill as
an ambiguous same-second event, excluding 1,361,009 of 1,361,013 signals, and the
`event_rows_dropped` counter summed exclusions instead of invalid rows. Both were fixed in
`0c932cd` before any result was read or quoted, and the frozen registration was not changed. The
first run's settlement figures are superseded by the table above; its primary table contained no
measurable group.

## Reproduction

```bash
uv run python scripts/copy_trade_event_hedging.py \
  --registration docs/copy_trade_event_hedging_preregistration_2026-12-09.json
# writes var/factors/copy_trade_event_hedging{,.json,_trades.parquet,_note.md}
```
