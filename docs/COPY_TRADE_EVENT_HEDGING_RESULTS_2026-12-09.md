# Copy-trade event-level hedging — results (2026-12-09)

> Historical descriptive measurement only. This is **not evidence of profitability**, not a
> significance claim and not a trading recommendation. No order was placed, no venue credential
> was used and no fund moved.

- Registration (v3, frozen before the corrected run):
  `docs/copy_trade_event_hedging_preregistration_v3_2026-12-10.json`
  (`sha256:2ba12c8febc957504d083f5bb7d6479d4acf271b769853a82c092de79f8c3822`);
  v1 and v2 are kept unchanged at their dated paths.
- Artifact: `var/factors/copy_trade_event_hedging_v3.json` (generated, not committed),
  `_v3_trades.parquet`, `_v3_note.md`; the v1 and v2 artifacts remain under `var/` and are
  superseded.
- Data version: `sha256:42193e003686cb115dffe9cd1e07b35ae2ba1ec3fe835ed40b56902618db1213`
- Run at code `9c65afd`; runner wall clock 42 s, peak RSS 3.5 GiB.

## Question and definition

At the moment a followed wallet's BUY fill becomes a copy signal, was that wallet's **match-level
event book** hedged? `event_hedged` is true when the wallet held YES shares above `1e-9` in at
least two distinct outcome legs (`home`, `away`, `draw`) of the same `match_key`, using only its
own fills strictly before the signal timestamp. The signal's own fill is identified by its
economic tuple and is never counted as a same-second tie; any other same-second fill by the wallet
in the same match makes the signal's pre-book ambiguous and excludes the signal. This is
match-level and is deliberately **not** a re-report of the condition-level `hedge_effect` table in
`copy_trade_wallet_inventory`.

The primary estimand is the **difference in means** of the copied fill's stored `markout_bp_30s`,
event-hedged minus not event-hedged, with a percentile bootstrap resampling whole `match_key`
clusters (1,000 draws, seed 0). Arm means are reported alongside. The secondary outcome is
settlement PnL `shares * token_settlement - cost_usd` over the same eligible book, where settlement
is known; unresolved rows are counted, never zeroed.

Eligibility (v3): the signal must map to a `match_key`, have no same-second other fill, and have at
least one pre-signal fill. The primary table additionally needs a reachable 30 s markout; the
settlement table needs a known settlement but not a reachable mark. Cohort B wallets are excluded
from every table.

## Coverage

| Item | Count |
|---|---:|
| Panel signal rows | 1,361,013 |
| Excluded: Cohort B wallet | 67,489 |
| Invalid signal rows | 0 |
| Mapped signals | 1,293,524 |
| Excluded: same-second tie | 461,709 |
| Excluded: zero pre-signal fills | 38,292 |
| Eligible book (`book_eligible`) | 793,523 |
| Excluded from primary: unreachable 30 s markout | 345,974 |
| Primary table n | 447,549 |
| Settlement table n (includes unresolved) | 793,523 |
| Settlement resolved / unresolved | 793,481 / 42 |
| Invalid event rows dropped | 6 |

The primary table covers 32.9% of panel signals. The exclusions are structural: a wallet that
trades another leg of the same match in the same second has no unambiguous pre-signal book; a
mapped signal with no strictly earlier fill has no observed book; and a signal with no later print
in the 30 s window has no markout. None is imputed, and the mix table is over the eligible book,
not the raw panel.

## Event-hedge mix (eligible book)

| `event_hedged` | Signals |
|---|---:|
| no | 377,950 |
| yes | 415,573 |

| Legs held at the signal | Signals |
|---|---:|
| 0 | 8,532 |
| 1 | 222,753 |
| 2 | 126,949 |
| 3 | 435,289 |

`event_hedged = false` is **not** "single-leg": a book can hold two or three legs and still fail
the YES-in-two-legs test (for example, NO positions or one YES leg). The comparator is named
"not event-hedged" throughout.

## Primary: 30 s markout by pre-signal event-hedge state

| `event_hedged` | n | mean bp | 95% match-cluster CI | match clusters |
|---|---:|---:|---|---:|
| no | 172,791 | +66.71 | [+45.07, +93.59] | 1,920 |
| yes | 274,758 | +133.34 | [+106.22, +162.93] | 1,836 |

**Difference (hedged minus not): +66.62 bp, 95% CI [+28.68, +103.54].**

The interval excludes zero in this sample. It is still descriptive: the contrast is one registered
split of the same panel, not a causal estimate. Wallets that hold multi-leg event books may differ
in size, latency, league, phase, membership variant and selection, and no covariate adjustment was
registered. The cluster is the match, so repeated signals from the same wallet remain dependent;
the interval is not a significance test.

## Secondary: settlement PnL by pre-signal event-hedge state

| `event_hedged` | n | resolved | unresolved | total USD | mean USD |
|---|---:|---:|---:|---:|---:|
| no | 377,950 | 377,915 | 35 | +4,449,841.36 | +11.77 |
| yes | 415,573 | 415,566 | 7 | +1,306,331.82 | +3.14 |

These are gross, settlement-only figures over the eligible book, with no fees, slippage, delay,
sizing or capital constraint and a small number of large positions. They are reported because the
registration declares them, not as an edge claim.

## What this does not show

- No chain ledger: conversions, merges and transfers are unobserved, so the reconstructed book is
  a lower bound on what the wallet actually held. The tape's naked-sell class is documented in
  `docs/DATA_REGISTER.md`; a sell with no recorded buy has cause `unknown` and buys are never
  fabricated.
- No book: 2025 and earlier have no L2 snapshots, so there is no spread, depth or book-walk claim.
- No costs beyond the stored markout: no fee regime, slippage, delay or capacity was applied.
- No grid, no subgroup search, no causal claim, and no prospective holdout. Cohort B is excluded
  here; the panel is otherwise a union of membership variants.
- The 30 s markout is the stored panel construction (first print strictly after the fill as the
  anchor, last print at or before 30 s), not a new mark.

## Registration history and corrections

1. The v1 registration was frozen before the first run. The first run produced an empty primary
   table because the tie rule counted each signal's own tape fill as an ambiguous same-second
   event (1,361,009 of 1,361,013 signals), and `event_rows_dropped` summed exclusions instead of
   invalid rows. Both were fixed in `0c932cd`.
2. A clean-context review then found v1 under-specified: the own-fill carve-out, the primary
   estimand, Cohort B mechanics, zero-evidence classification, per-table exclusion scope, the
   cluster unit and the cluster floor. The reviewer also found that `event_hedged = false` had
   been described as "single-leg", which it is not. v2 was written in `afa5c7d` **before any
   corrected number was quoted**, keeps v1 unchanged, and changes the specification (difference
   estimand, match clustering, Cohort B exclusion, zero-evidence exclusion, per-table scopes).
3. A second review found three prose inconsistencies in v2 (share-source counter, settlement
   population, naked-sell reference). v3 in `9c65afd` corrects only those words and the
   null-share signal exclusion; the measurement semantics and every number below are unchanged
   from the v2 run. The v1 and v2 artifacts remain under `var/` and are not used here.
4. The fee re-score guard (F1G-001) was rerun on real inputs in the same session; its artifact is
   schema 4 with zero identity and stored-slippage mismatches and a 9.1e-13 maximum residual.

## Reproduction

```bash
uv run python scripts/copy_trade_event_hedging.py
# pins docs/copy_trade_event_hedging_preregistration_v3_2026-12-10.json
# writes var/factors/copy_trade_event_hedging_v3{,.json,_trades.parquet,_note.md}
```
