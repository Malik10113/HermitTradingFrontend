# Event-level hedging — pre-registration v2 (2026-12-10)

> Written **before** any corrected number is quoted. The machine-readable contract is
> [`copy_trade_event_hedging_preregistration_v2_2026-12-10.json`](copy_trade_event_hedging_preregistration_v2_2026-12-10.json);
> this page mirrors it in prose. **The JSON is the frozen source of truth; a semantic edit needs a
> new file and a new digest.** This is a descriptive measurement of the followed wallet's book,
> not a profitability, tradeability or significance claim. No order was placed, no venue
> credential was used and no fund moved.

## Why a v2 exists

The v1 registration was frozen before its run and stayed on disk unchanged. A clean-context review
of that text found it did not state, unambiguously, any of the following:

- the **own-fill carve-out** in the same-second rule, although every panel unit *is* a BUY fill
  and so has a tape row in its own second;
- the **primary estimand** (a difference, or two separate arm intervals), while claiming a
  "single primary contrast";
- the **Cohort B exclusion mechanics**, although the panel builder unions those wallets;
- the **zero-evidence classification** for a mapped signal with no pre-signal fills;
- **which table each exclusion applies to**;
- the **minimum cluster floor**, which the runner applied without a registered rule;
- the **cluster unit** versus the match-level treatment; and
- it hard-coded a **naked-sell percentage** that no artifact key could reproduce.

v2 closes those gaps, supersedes v1, and is written before any corrected figure is produced. The
v1 JSON and note remain on disk unedited, as the document the first run executed against; a reader
comparing the two should treat v2 as the contract and v1 as history.

## Question

When a cohort wallet's copy signal fires on one outcome leg of a match, is that wallet's
*match-level* event book hedged? Concretely: at the signal instant, does the wallet hold YES shares
in at least two distinct outcome legs of the **same match** (`home`, `away`, `draw`)?

The wallet-inventory `hedge_effect` answers the *condition-level* question (YES and NO of one
condition). This phase answers the *match-level* question and does not re-report the condition-level
numbers as a new result.

## Data

| Input | Role |
|---|---|
| `var/research/copy_trade_panel.parquet` (`copy_trade_panel.v1`) | one row per cohort-wallet BUY fill, with `markout_bp_{5,15,30,60,300}s`, `token_settlement`, `settlement_known`, `shares`, `cost_usd`, `condition_id`; it has no `match_key` |
| `var/factors/trader_tape_events.parquet` | maps `condition_id` → (`match_key`, `leg`) and supplies the wallet's own fills |
| chain ledger | **not used** — the wallet chain fetch is incomplete |
| network | **none** |

Nothing outside those two files is read.

## Universe

- **Unit:** one panel signal row — a cohort-wallet BUY fill at a specific instant — after the
  exclusions below.
- **Cohort B is removed.** The panel builder deliberately unions the five wallets in
  `backend/data/copy_trade/model.py::COHORT_B_WALLETS`, and that union is why the first run could
  not match this document. This registration names the same five addresses, excludes every row of
  those wallets from every table and every arm, and counts them under `cohort_b`. The exclusion is
  a rule of this study, not a property of the panel.
- **Membership:** the union of membership variants as built into the panel, minus Cohort B; no
  month, variant or league filter.
- **Date bounds** (`2024-08-13T19:19:00Z` .. `2026-10-03T17:20:29Z`) **describe the frozen panel;
  they are not a filter.** A rebuilt panel with different bounds requires a new registration.
- Rows with a null wallet or null timestamp are excluded and counted (`invalid_signal_row`); rows
  whose `condition_id` has no tape mapping are excluded and counted (`unmapped_condition`).

## Event identity

- `match_key` and the leg come from the tape through `condition_id` → (`match_key`, `leg`); the legs
  are `home`, `away`, `draw`.
- **One condition per leg.** Two distinct `condition_id`s mapping to the same (`match_key`, `leg`)
  is a data defect, not a recording choice: the run **aborts** (`duplicate_condition_per_leg`)
  before any table is written. Share totals are never summed across a duplicate pair and never
  silently overwritten.

## Book construction

- The wallet's fills are replayed in `(timestamp, log_index, tx_fingerprint)` order, with
  `tx_fingerprint` compared as an unsigned 64-bit integer, into one `InventoryBook` per condition;
  YES and NO are tracked separately and a complement purchase is not an exit.
- **Strict-before:** only fills with an ordering key strictly before the signal's own key enter the
  book.
- **Own fill:** the signal's own tape fill is identified by
  (`condition_id`, `token_symbol`, `BUY`, `price`, `shares`, `cost_usd`) within a float tolerance
  (price `1e-9`, shares and cost `1e-6`) and is **never** counted as a tie. At most one event is
  removed per signal. If no event matches, every same-second event is a tie.
- **Same-second ties:** after that removal, any remaining fill in the signal's second makes a tie;
  the signal is excluded and counted (`same_second_tie`). No partial-second invention, no
  interpolation.
- **Shares:** `abs(signed_tokens)` when present and non-zero, otherwise `cost_usd / exec_price`;
  no imputation, and a row with neither is dropped and counted. Sells clip to the held balance;
  unmatched sell shares are counted, never fabricated.

## Hedge definition (exact)

A signal is **event-hedged** when, at the signal instant, the wallet's YES balance is greater than
`1e-9` in **at least 2 distinct legs** of the same `match_key`. NO balances never count toward the
threshold and shares in different matches never combine.

`legs_held` is a different count: it counts a leg when **either side** clears epsilon. A row can
therefore have `legs_held = 2` or `3` and still be **not event-hedged** — which is why the control
cell is labelled **"not event-hedged"**, never "single-leg".

Per row the artifact records `legs_held`, `yes_legs`, `no_legs`, `yes_share_total`,
`no_share_total`.

**Zero evidence.** A mapped signal with **no** strictly-before fills in its match
(`pre_signal_events == 0`) is not evidence of an unhedged book: it is excluded and counted under
`no_pre_signal_events`, never scored as unhedged.

## Eligibility and per-table scope

| Table | Population |
|---|---|
| `event_hedge_mix` (+ legs-held counts) | `book_eligible`: mapped, no same-second tie, `pre_signal_events > 0` |
| `markout_by_event_hedge` / `markout_difference` | `book_eligible` **and** a reachable 30 s mark |
| `settlement_by_event_hedge` | `book_eligible` **and** a known settlement; markout reachability is irrelevant |

`book_eligible` = mapped condition **and** no same-second tie **and** `pre_signal_events > 0`.

The scopes are deliberate: an unreachable mark removes a row from the markout tables only, and an
unresolved settlement removes a row from the settlement table only (counted, never zeroed). A row
excluded for a tie or for zero evidence leaves all three outcome populations. A row excluded for an
unmapped condition, an invalid signal row, an invalid event row or Cohort B membership leaves every
table. `missing_counts` and `data_quality` record the counters; each table's included rows plus its
exclusions reconcile to the population it declares.

**Precedence.** Rules are applied in the JSON's key order — unmapped condition, invalid signal row,
Cohort B, same-second tie, zero pre-signal events, unreachable mark, unresolved settlement, invalid
event row — and each row is counted once, under the first rule it fails.

## Outcomes and estimand

- **Primary:** `markout_bp_30s` in basis points, gross of fees and spread (defined by
  `copy_trade_panel.v1` from the signal timestamp plus 30 s; it is not a tradable return). The
  registered estimand is the **difference in means, event-hedged minus not event-hedged**, and both
  arm means are also reported.
- **Secondary:** `settlement_pnl_usd = shares * token_settlement - cost_usd`, aggregate **mean** in
  USD per signal, restricted to known settlements.

## Estimation

A percentile cluster bootstrap with `n_boot = 1000`, `seed = 0`, `alpha = 0.05`, and the cluster
key **`match_key`** — the treatment unit. Each estimate is computed only when its arm-and-outcome
cell has at least `min_n = 30` rows and at least `min_clusters = 2` clusters per arm; below either
floor the estimate is `null` with `insufficient_reason`. A single primary contrast means no
multiplicity adjustment. Every knob is **fixed by this registration**: a CLI override of
`n_boot`, `seed`, `alpha`, the cluster key or a floor rejects the run rather than changing the
estimate, and the artifact echoes the knobs actually used.

The interval's role is **descriptive**. `alpha` sets its width; it is not a hypothesis test and no
p-value, reject/accept verdict or success threshold exists.

Wallet-level dependence is real — one wallet recurs across matches and one match can contribute up
to three legs — and it is stated as a limitation rather than resampled.

## Missing-data vocabulary

| Term | Meaning |
|---|---|
| `excluded_and_counted` | the row leaves the populations that rule lists, and one counter is incremented |
| `counted_not_zeroed` | the row stays out of the estimate but its count is reported; no outcome value is invented |
| `dropped_and_counted` | removed while the event frame is read, counted under `null_match_key`, `invalid_price`, `invalid_shares` or `invalid_side`, and it can never appear in any table |

## Tables

`event_hedge_mix`, `markout_by_event_hedge`, `markout_difference`, `settlement_by_event_hedge`,
`missing_counts`, `data_quality`.

## Limitations (plain language)

- **Ledger.** There is no chain ledger, so transfers, merges and conversions are unobserved and the
  reconstructed book is a **lower bound**.
- **Naked sells.** The tape records no conversion, merge or CTF event. The measured naked-sell class
  and its denominators are registered in `docs/DATA_REGISTER.md` (the
  `tape.wallet_inventory_completeness` / `no_buy` class); this document quotes no percentage, and
  the run reports the figure for this sample under `data_quality`. A sell with no recorded buy has
  cause `unknown`; buys are never fabricated.
- **Book.** No L2 book exists for this data, so no spread, depth or book-walk cost claim is possible.
- **Cohorts.** Cohort B wallets are present in the panel builder because it unions them; this study
  removes them and counts them.
- **Universe.** The union of membership variants with no date filter; the registered bounds
  describe the frozen panel, and a rebuilt panel needs a new registration.
- **Cluster.** Clustering on `match_key` leaves repeated signals from one wallet dependent across
  clusters; the interval is descriptive, not a significance test.
- **Costs.** No fee, slippage, delay, sizing or capacity is applied. Nothing here is a causal or
  profitability claim.
- **Zero evidence.** A mapped signal with no pre-signal fills is excluded, not scored as unhedged.
- **Inference.** One descriptive contrast, no grid, no subgroup search. A non-result is reported as
  a non-result.

## Artifacts

| Path | Content |
|---|---|
| `var/factors/copy_trade_event_hedging_v2.json` | result document, schema `copy_trade_event_hedging_v2` |
| `var/factors/copy_trade_event_hedging_v2_trades.parquet` | per-signal rows with hedge diagnostics and outcomes |
| `var/factors/copy_trade_event_hedging_v2_note.md` | human-readable summary of the run |

Every artifact root carries `registration_digest` (the digest of this file as read, never a cached
value), `data_version` (panel and event frame, with builder version), `git_sha`, and `estimation`
(the registered knobs actually used).

Determinism: no wall-clock input except the git SHA; canonical JSON (sorted keys, no spaces,
`allow_nan` false); atomic temp-file + replace; rows written in `(match_key, timestamp, log_index,
tx_fingerprint)` order.

Reproduce with (shape; the runner's pinned digest must first be set to this file's canonical
SHA-256, which is a code change outside this document):

```bash
uv run python scripts/copy_trade_event_hedging.py \
  --registration docs/copy_trade_event_hedging_preregistration_v2_2026-12-10.json
```

## Freezing rule

The JSON file is the frozen contract: a new threshold, a different cluster, a new outcome column or
any other semantic change requires a **new file with a new date and a new digest**. The v1 file is
not edited in place, and the runner records the SHA-256 it read.
