# Event-level hedging — pre-registration v3 (2026-12-10)

> Written **before** any corrected number is quoted. The machine-readable contract is
> [`copy_trade_event_hedging_preregistration_v3_2026-12-10.json`](copy_trade_event_hedging_preregistration_v3_2026-12-10.json);
> this page mirrors it in prose. **The JSON is the frozen source of truth; a semantic edit needs a
> new file and a new digest.** This is a descriptive measurement of the followed wallet's book,
> not a profitability, tradeability or significance claim. No order was placed, no venue
> credential was used and no fund moved.

## Why a v3 exists

v2 was frozen and then executed; its numbers stand. A second clean-context review of the v2 text
found three prose defects that could make a reader reconcile the artifact against the contract
incorrectly. **None of them changes a rule, a population, a threshold, a cluster or a knob, and
none changes a measured number.** v3 is the v2 registration with those sentences corrected:

- **Share source (SEM2-01).** v2 routed a missing share amount into `invalid_signal_row` in one
  sentence and defined that counter as "null wallet or null timestamp" in another, and its
  "present and non-zero" wording did not match the event rule that drops a non-positive
  `signed_tokens` as `invalid_shares`. v3 states one rule that matches the code (below). The
  runner gained the matching signal-row exclusion; it moves no row on the frozen panel, where no
  `shares` value is null.
- **Settlement population (SEM2-02).** v2 left two readings of the settlement table's denominator
  open. v3 states one: the population is the book-eligible book, unresolved rows stay in `n` as
  `n_unresolved`, and the mean and total are over `n_resolved`.
- **Naked-sell reference (SEM2-03).** v2's prose promised a per-sample naked-sell figure under
  `data_quality`, which the run never emitted. v3 removes the promise: the class is documented in
  `docs/DATA_REGISTER.md` and is neither restated nor recomputed here.

Three minors are corrected in the same pass: the invalid-event counter list names all six counters
the reader emits (including `null_wallet` and `invalid_timestamp`), `determinism.row_order` names
the `signal_row` order the parquet actually carries, and each own-fill tolerance names its
`rel_tol` and the `abs_tol` floor.

v2 and v1 remain on disk unedited as the documents their runs executed against; a reader comparing
them should treat v3 as the contract and the earlier files as history.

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
- Rows with a null or empty wallet, a null timestamp, or an unresolvable own-share amount are
  excluded and counted (`invalid_signal_row`); rows whose `condition_id` has no tape mapping are
  excluded and counted (`unmapped_condition`).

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
  and is **never** counted as a tie. Each field is compared with `math.isclose`: a relative
  tolerance of `1e-9` on price and `1e-6` on shares and cost, and a shared absolute floor of
  `1e-12`. At most one event is removed per signal. If no event matches, every same-second event
  is a tie.
- **Same-second ties:** after that removal, any remaining fill in the signal's second makes a tie;
  the signal is excluded and counted (`same_second_tie`). No partial-second invention, no
  interpolation.
- **Shares.** The signal's own shares are `abs(signed_tokens)` when present, otherwise
  `cost_usd / exec_price` when both are finite and the price is inside `(0, 1)`; the panel carries
  that resolved value in `shares`. A signal whose own shares are null or non-finite is excluded
  from every table and arm and counted (`invalid_signal_row`). A tape event whose shares are
  non-finite or not strictly positive is dropped while the event frame is read and counted
  (`invalid_shares`). Nothing is imputed. Sells clip to the held balance; unmatched sell shares
  are counted, never fabricated.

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

The settlement table's denominator is the **book-eligible book**: an unresolved settlement stays in
that table's per-arm `n` as `n_unresolved` and is counted under `unresolved_settlement`, while
`total_pnl_usd` and `mean_pnl_usd` are computed over `n_resolved` only. An `n` in that table
therefore includes unresolved rows; the mean does not. The scopes are otherwise deliberate: an
unreachable mark removes a row from the markout tables only. A row excluded for a tie or for zero
evidence leaves all three outcome populations. A row excluded for an unmapped condition, an invalid
signal row, an invalid event row or Cohort B membership leaves every table. `missing_counts` and
`data_quality` record the counters; each table's included rows plus its exclusions reconcile to the
population it declares.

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
| `dropped_and_counted` | removed while the event frame is read, counted under `null_wallet`, `null_match_key`, `invalid_price`, `invalid_shares`, `invalid_side` or `invalid_timestamp` (in that drop order), and it can never appear in any table |

## Tables

`event_hedge_mix`, `markout_by_event_hedge`, `markout_difference`, `settlement_by_event_hedge`,
`missing_counts`, `data_quality`.

## Limitations (plain language)

- **Ledger.** There is no chain ledger, so transfers, merges and conversions are unobserved and the
  reconstructed book is a **lower bound**.
- **Naked sells.** The tape records no conversion, merge or CTF event. The measured naked-sell class
  and its denominators are documented in `docs/DATA_REGISTER.md` (the
  `tape.wallet_inventory_completeness` / `no_buy` class); this document neither restates nor
  recomputes that figure, and the run reports no per-sample naked-sell number. A sell with no
  recorded buy has cause `unknown`; buys are never fabricated.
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
| `var/factors/copy_trade_event_hedging_v3.json` | result document, schema `copy_trade_event_hedging_v3` |
| `var/factors/copy_trade_event_hedging_v3_trades.parquet` | per-signal rows with hedge diagnostics and outcomes |
| `var/factors/copy_trade_event_hedging_v3_note.md` | human-readable summary of the run |

Every artifact root carries `registration_digest` (the digest of this file as read, never a cached
value), `data_version` (panel and event frame, with builder version), `git_sha`, and `estimation`
(the registered knobs actually used).

Determinism: no wall-clock input except the git SHA; canonical JSON (sorted keys, no spaces,
`allow_nan` false); atomic temp-file + replace; rows written in ascending panel `signal_row` order,
the row identity the parquet carries.

Reproduce with (shape; the runner's pinned digest must first be set to this file's canonical
SHA-256, which is a code change outside this document):

```bash
uv run python scripts/copy_trade_event_hedging.py \
  --registration docs/copy_trade_event_hedging_preregistration_v3_2026-12-10.json
```

## Freezing rule

The JSON file is the frozen contract: a new threshold, a different cluster, a new outcome column or
any other semantic change requires a **new file with a new date and a new digest**. The v1 and v2
files are not edited in place, and the runner records the SHA-256 it read.
