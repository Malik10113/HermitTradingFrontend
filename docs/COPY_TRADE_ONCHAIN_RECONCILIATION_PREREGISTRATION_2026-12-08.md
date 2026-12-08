# On-chain inventory reconciliation — study plan and smoke result (2026-12-08)

> Data-validity study, not a strategy test: it asks whether the wallet inventories the
> copy-trade research divides by are real. **Nothing here is a profitability, significance,
> effectiveness or tradeability claim.** No order was placed, no venue credential was used and no
> fund moved.

Written **before** the full acquisition ran, so the acceptance conditions are fixed in advance.

## 1. The question

The programme review identifies 68.6% of wallet/token pairs selling more tokens than the tape
records them buying, ~2.3M naked sells excluded from the factor panel, and no recorded
conversions, merges or transfers. The external review's hypothesis is that the missing
acquisitions are inventory *transformations*, chiefly NegRisk `PositionsConverted` events,
rather than missing trades.

This study reconstructs each wallet's holdings from Polymarket's own activity feed — which
records every trade, split, merge, redemption and conversion with a `transaction_hash` — and
compares the reconstructed balance with Polymarket's end-of-day position snapshots. If the
reconstruction matches the checkpoints, the tape-missing inventory is explained and the
copy-trade inventories can be rebuilt on a sound basis. If it does not, the residual is the
honest measure of what is still missing.

## 2. Data

| Input | Source | Scope |
| --- | --- | --- |
| Activity feed | `https://data-api.polymarket.com/v2/activity?user=<proxy_wallet>&start=1` | every event type, full history, cursor pages of 1000 |
| Position checkpoints | `https://data-api.polymarket.com/v2/positions/snapshot?user=…&date=YYYY-MM-DD` | end of the UTC day, coarse grid: the 13 membership month ends from 2025-04 to 2026-08 |
| Selected wallets | union of every variant and month in `var/factors/walkforward_consistency.json` | 302 proxy wallets, deterministic sorted order |

Acquired by `scripts/fetch_wallet_inventory.py` into `var/onchain/` (`activity.parquet`,
`snapshots.parquet`, `manifest.json`, `checkpoint.json`). The manifest pins the wallet-list hash,
the date grid, the file hashes, the `/v2/status` freshness block, the fetch time and a
`data_version`; the dataset is registered in `docs/DATA_REGISTER.md`.

This is a **live service**, so the dataset is versioned by fetch, never by "the API". No test
touches the network.

## 3. Method (fixed in advance)

1. `onchain.normalise_activity`: canonical columns, exact-duplicate removal, deterministic sort.
2. `onchain.replay_balances`: `TRADE` signed by `side`, `SPLIT` positive, `MERGE` and `REDEEM`
   negative, per-type `math.fsum` components, `SHARE_EPSILON = 1e-9`.
3. `onchain.reconcile`: for each `(wallet, date)`, replay to the day end and full-outer-join the
   ledger with that day's snapshot rows on `(wallet, token_id)`; `residual = ledger − snapshot`.

Reported per checkpoint and in aggregate: matched tokens, one-sided tokens, `ledger_shares`,
`snapshot_shares`, signed and absolute residuals, `unexplained_fraction = abs_residual /
max(snapshot_shares, ε)`, the 50 worst tokens, and per-event-type contributions.

## 4. Acceptance and falsification

- **Explained** if the snapshot-weighted `unexplained_fraction` is small (the smoke run suggests
  sub-1%) **and** the residual is not dominated by a single event type. Then the ledger replaces
  the tape book for the wallets studied.
- **Partially explained** if the residual concentrates in a type the feed cannot attribute
  (`CONVERSION` rows carry no token id) or in wallet-to-wallet transfers, which the feed does not
  list at all. The residual size then becomes the headline number, not a footnote.
- **Not explained** if the residual is large and unstructured: the ledger is not trustworthy and
  the net-exposure work stays blocked.

No parameter is selected from the result; the wallet set, date grid, event mapping and epsilon are
fixed here.

## 5. Smoke run (3 wallets, 1 checkpoint) — as acquired

Purpose: prove the pipeline end to end before spending the full acquisition.

| Measure | Value |
| --- | --- |
| Wallets / checkpoints | 3 / 3 (2026-05-31) |
| Activity rows | 927,554 (`TRADE` 883,016; `REDEEM` 43,825; `SPLIT` 3; `MERGE` 1; rebates/rewards/yield 709) |
| Snapshot rows | 8,793 |
| Ledger shares vs snapshot shares | 19,839,230 vs 19,780,580 |
| Matched / ledger-only / snapshot-only tokens | 8,791 / 5,965 / 2 |
| Absolute residual | 81,012.75 shares |
| `unexplained_fraction` | **0.0041** (0.41%) |

The smoke run also found two defects that are now fixed and pinned by tests: the API rejects the
default urllib user agent with a 403, and the live snapshot row carries no wallet of its own (the
address is the request anchor), so unstamped rows were being dropped at assembly.

The large `ledger_only_tokens` count (5,965) is the one number that needs the full run before it
is interpreted: a token the ledger holds and the snapshot omits may be a resolved position the
snapshot does not list, or a real miss. The per-token residual table, not the count, decides.

## 6. What this does not cover

- **Wallet-to-wallet ERC-1155 transfers** are not in the activity feed (only pUSD `TIP` rows are).
  If the residual is concentrated in one-sided tokens, transfers are the first suspect and the next
  data source.
- **`CONVERSION` has no `token_id`**; the report counts those rows and excludes them from balances
  rather than guessing which outcome token arrived. If conversions dominate the residual, the legs
  must come from `/v2/activity/combos` or the NegRisk structure in `/v2/tokens`.
- **Snapshots are a point-in-time view** from Polymarket's indexer, not an independent chain read.
  A systematic indexer error would appear as agreement; only a chain checkpoint would catch it.
