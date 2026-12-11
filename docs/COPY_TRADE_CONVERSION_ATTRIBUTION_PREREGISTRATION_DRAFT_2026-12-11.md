# Conversion attribution — pre-registration (DRAFT — not registered; no run)

> **DRAFT — not registered; no run.** Parked by the owner on 2026-12-11. This file records what the study
> would need and what it would compute, so that a later registration can start from it. It is not a
> measurement and it makes no claim. Results, if ever produced, would be historical data-validity output
> only, not a profitability or tradeability statement.

## Status

- Parked. No registration hash, no artifact, no note. Nothing in `var/factors/` is produced by this draft.
- Activated only by a later decision of the owner and a separate registration file.

## Question (as drafted)

For full-set NegRisk `CONVERSION` rows in the wallet activity feed, how many can be expanded into explicit
YES/NO legs with unambiguous evidence, and how does the on-chain reconciliation change when the expanded
activity is replayed?

## Inputs it needs (absent)

| Input | Default path (script) | State |
|---|---|---|
| Activity feed | `var/onchain/activity.parquet` | **absent** in this worktree and in `/root/HermitTradingFrontend/var/onchain/` (only `.staging/`, `checkpoint.json`, `conditions.json`, `wallets_small_first.json` present) |
| Position snapshots | `var/onchain/snapshots.parquet` | **absent** (same directories) |
| Market structure | `DEFAULT_MARKETS` in `scripts/copy_trade_conversion_attribution.py:69` | not checked for this draft |

Producing `activity.parquet` and `snapshots.parquet` requires an on-chain fetch over the network. The owner
deferred that fetch. This draft does not start it, and `var/onchain/.staging/` is not used as a substitute
input.

## What the script would compute

Per `scripts/copy_trade_conversion_attribution.py` (module docstring):

1. Read the activity feed, the market structure (only the columns the event map needs) and the snapshots.
2. Turn each attributable `CONVERSION` row into explicit YES/NO legs with
   `backend/data/copy_trade/conversions.py` (`conversion_plan`, `:883`): the expanded activity, the legs and
   the count of near-identical duplicate conversion rows.
3. Summarise with `attribution_summary` (`:923`): counts by status (`attributed` / `unattributed`) and by
   reason, `n_conversions`, `n_attributed`, `n_unattributed`, `n_mint_legs`, shares attributed and
   unattributed, and `duplicate_conversion_rows`.
4. Replay the expanded activity through `backend/data/copy_trade/onchain.py` `reconcile` (`:737`, inputs
   `activity`, `snapshots`, `wallets`, `dates`) and report how the reconciliation changes.
5. Write one deterministic JSON artifact (schema string `copy_trade_conversion_attribution_artifact_v1`,
   attribution schema `ATTRIBUTION_SCHEMA` at `backend/data/copy_trade/conversions.py:88`, value
   `copy_trade_conversion_attribution_v1`) and a note rendered from it.

The default output would be `var/factors/copy_trade_conversion_attribution.json`. A partial burn
(`usdc_size != 0`), an ambiguous row or an unresolvable event stays `CONVERSION` and is counted with a
stable reason code. Nothing is guessed.

## Reason codes (as defined today, `backend/data/copy_trade/conversions.py`)

`event_unresolved`, `event_ambiguous`, `event_slug_condition_conflict`, `event_single_outcome`,
`missing_timestamp`, `invalid_size`, `no_no_balance` (`:118`), `ambiguous_no_balance`,
`insufficient_no_balance`, `usdc_nonzero_no_holdings`, `usdc_nonzero_not_exact`,
`usdc_nonzero_unique_exact_holdings` (flagged, still attributed).

### Open question (not a fix)

`_REASON_NO_BALANCE = "no_no_balance"` at `backend/data/copy_trade/conversions.py:118` has a string that
reads as a doubled `no`, while its constant name reads `NO_BALANCE`. The drafter has not changed it. Open
questions for the owner before any registration:

- Is the string intended as-is, or is it a typo for `no_balance`?
- Do any stored artifacts or consumers match on the literal string? If so, a rename changes the reason
  vocabulary and needs a migration note, not a silent edit.

## Parameters to be fixed before registration

Each needs an explicit owner value before any run. None is set here, and none is inferred from the code:

1. Event-slug to condition mapping rule used by `build_event_map` (ambiguity and conflict handling).
2. Holdings reference frame used for the NO-balance checks: the `(wallet, token_id, timestamp)` alignment
   and the timestamp tolerance (`_HOLDING_COLUMNS` contract).
3. Treatment of partial conversions (`usdc_size != 0`) and whether any `usdc_nonzero_*` reason is treated as
   attributed for the replay.
4. Reconciliation settings for `reconcile`: wallets, dates and the tolerance that counts a mismatch.
5. Wallet universe and date range for the replay.
6. Whether `n_mint_legs` is reported as a headline or as a diagnostic.
7. Output path and schema version for the artifact (`copy_trade_conversion_attribution_artifact_v1`
   versus a new version), so that a rerun cannot overwrite an earlier artifact silently.

## Limits stated now

- No on-chain data has been read. No number is produced or implied.
- Attribution is a data-validity question about the activity feed, not a strategy result.
- Reason codes describe why a conversion was not expanded; they are not measures of trading quality.
