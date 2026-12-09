# Event-level hedging — pre-registration (2026-12-09)

> Written **before** the measurement runs. The machine-readable contract is
> [`copy_trade_event_hedging_preregistration_2026-12-09.json`](copy_trade_event_hedging_preregistration_2026-12-09.json);
> this page mirrors it in prose. The JSON is the frozen source of truth and its canonical
> SHA-256 is pinned by the runner and by F2-E3. This is a descriptive measurement of the
> followed wallet's book, not a profitability, tradeability or significance claim. No order was
> placed, no venue credential was used and no fund moved.

## Question

When a cohort wallet's copy signal fires on one outcome leg of a match, is that wallet's
*match-level* event book hedged? Concretely: at the moment of the signal, does the wallet hold
YES shares in at least two distinct outcome legs of the **same match** (`home`, `away`,
`draw`)? A wallet buying `home` YES while already holding `away` YES is expressing a view on
the match, not on one leg; a copier who mirrors only the fired leg inherits an unhedged
position the followed wallet does not actually have.

The existing wallet-inventory `hedge_effect` answers the *condition-level* question (YES and NO
of one condition). This phase answers the *match-level* question and does **not** re-report the
condition-level numbers as a new result.

## Data

- `var/research/copy_trade_panel.parquet` (`copy_trade_panel.v1`): one row per cohort-wallet
  BUY fill, 2024-08-13T19:19:00Z .. 2026-10-03T17:20:29Z, carrying
  `markout_bp_{5,15,30,60,300}s`, `token_settlement`, `settlement_known`, `shares`, `cost_usd`
  and `condition_id`. It has no `match_key`.
- `var/factors/trader_tape_events.parquet`: the event frame that maps `condition_id` →
  (`match_key`, `leg`) and provides the wallet's own fills, ordered by
  `(timestamp, log_index, tx_fingerprint)`.
- No chain ledger: the wallet chain fetch is incomplete, so no on-chain inventory is used.
- No network access. Nothing outside these two files is read.

## Universe

- **Unit:** one panel signal row — a cohort-wallet BUY fill at a specific instant.
- **Membership:** the union of membership variants exactly as built into the panel; no month
  filter and no variant filter. Cohort B is excluded: it is a fixed hindsight set, not a
  selector.
- Rows whose `condition_id` has no tape mapping are excluded and counted.

## Event identity

- `match_key` comes from the tape; a match has up to three legs `home`, `away`, `draw`, with one
  condition per leg, and the three legs never share a condition id.
- A row is mapped through `condition_id` → (`match_key`, `leg`).

## Book construction

- For each signal, the wallet's fills are replayed in `(timestamp, log_index, tx_fingerprint)`
  order using one `InventoryBook` per condition, with YES and NO tracked separately.
- **Strict-before:** only fills with an ordering key strictly before the signal's own key enter
  the book. The signal fill itself is not part of the book it is judged against.
- **Same-second ties:** a fill at the same second as the signal is not used; it is excluded and
  counted (`same_second_tie`). No partial-second invention, no interpolation.
- Sells clip to the held balance; unmatched sell shares are counted, never fabricated. A
  complement purchase (NO while holding YES) is not an exit: YES and NO balances are separate.
- Share size is `abs(signed_tokens)`, falling back to `cost_usd / exec_price` when the token
  count is absent.

## Hedge definition (exact)

A signal row is **event-hedged** when, at the signal instant, the wallet's YES share balance is
greater than `1e-9` in **at least 2 distinct legs** of the same `match_key`. Nothing else
qualifies: NO balances never count toward the threshold, and shares in different matches never
combine.

Per row the artifact records the diagnostics `legs_held`, `yes_legs`, `no_legs`,
`yes_share_total`, `no_share_total`.

## Outcomes

- **Primary:** `markout_bp_30s` (basis points), reported as the **mean**, with the unit of
  resampling being `condition_id`.
- **Secondary:** `settlement_pnl_usd = shares * token_settlement - cost_usd`, restricted to rows
  where `settlement_known` is true. Unresolved settlements are counted, not zeroed.
- An unreachable mark is excluded and counted, never filled forward.

## Estimation

One descriptive contrast (event-hedged vs not), computed by a percentile cluster bootstrap:
`n_boot = 1000`, `seed = 0`, `alpha = 0.05`, clusters on `condition_id`, no multiplicity
adjustment (there is a single primary contrast), and a minimum cell of `min_n = 30` — below
that the cell is `null`, never estimated.

There is no success threshold, no pass/fail verdict and no significance or profitability claim.
The registration fixes *what will be measured and how*, not what the answer must be. A
non-result is reported as a non-result.

## Tables

`event_hedge_mix`, `markout_by_event_hedge`, `settlement_by_event_hedge`, `missing_counts`,
`data_quality`.

## What this pre-registration does not do

- No chain-ledger reconciliation. The wallet chain fetch is incomplete; observed inventory is a
  lower bound on what the wallet held.
- No condition-level re-report. The wallet-inventory `hedge_effect` (YES/NO within one
  condition) is a different measurement and is not restated here.
- No book, spread, depth or book-walk cost claim: 2025 and earlier have no L2 book.
- No subgroup grid and no entry filter: one primary contrast, no month/league/price slicing, no
  selection rule derived from these numbers.

## Limitations (plain language)

- **Ledger.** There is no conversion, merge or transfer ledger, so the observed inventory is a
  lower bound: a wallet may hold more, in other forms, than the tape shows.
- **Naked sells.** The tape carries no conversion events, and 81.1% of sell USD is fill-level
  naked. A sell with no recorded buy has unknown cause; buys are never fabricated to explain it.
- **Book.** 2025 and earlier have no L2 book, so this phase cannot price spread, depth or a
  book walk.
- **Cohorts.** Cohort B is hindsight and not tradeable; the panel is a union of membership
  variants, not one curated list.
- **Lifecycle.** The phase may be `unknown` where `match_lifecycle` has no row; no nominal
  duration is substituted.
- **Inference.** One descriptive contrast, no grid, no subgroup search. A non-result is reported
  as a non-result.

## Artifacts

| Path | Content |
|---|---|
| `var/factors/copy_trade_event_hedging.json` | result document, schema `copy_trade_event_hedging_v1` |
| `var/factors/copy_trade_event_hedging_trades.parquet` | per-signal rows with hedge diagnostics and outcomes |
| `var/factors/copy_trade_event_hedging_note.md` | human-readable summary of the run |

Determinism: no wall-clock input except the git SHA; canonical JSON (sorted keys, no spaces,
`allow_nan` false); atomic temp-file + replace.

Reproduce with:

```bash
uv run python scripts/copy_trade_event_hedging.py \
  --registration docs/copy_trade_event_hedging_preregistration_2026-12-09.json
```

## Freezing rule

The JSON file is the frozen contract. Any semantic change — a new threshold, a different
cluster, a new outcome column — requires a **new file with a new date and a new digest**. This
file is never edited in place after the first measurement runs, and the runner records the
SHA-256 it read.
