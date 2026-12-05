# Copy-trade wallet inventory — frozen preregistration (2026-12-05)

> **Status: `frozen_before_run`.** This is a **research-only** registration. It
> does not claim profitability and contains no go-live decision. Cohort B is a
> hindsight set, not a tradeable selector. No live orders, no venue credentials,
> no fund movement. The study is diagnostic and does **not** change the frozen
> execution engine.

- Canonical JSON: [`docs/copy_trade_wallet_inventory_preregistration_2026-12-05.json`](copy_trade_wallet_inventory_preregistration_2026-12-05.json)
- Canonical hash: `sha256:cbe54c13ad5ea09114f90fc77fc78adfb9a668b41e1f2e4c918956105e6582c9`
- Schema: `copy_trade_wallet_inventory_preregistration_v1`
- Relationship: a **new** registration. The entry-attribution, volatility/trend
  and sizing/SLTP registrations are not edited and remain authoritative for
  their own studies.

## 1. Objective

Diagnostic inventory accounting per wallet and binary market: distinguish adds,
reductions, closes, hedges and reversals, and measure copy PnL by what the
followed wallet actually did after the signal. The model tracks YES/NO
inventory rather than individual transactions; a complement purchase is a
**hedge**, not an exit.

## 2. Cohorts

- **Cohort A** — the frozen Experiment C `consistency_primary` set per decision
  month, copied inside that month's 7-day-delayed forward window (2 months),
  with the Experiment C gap overrides (`2025-05 → 2025-08, 2025-09`;
  `2026-05 → 2026-08, 2026-09`).
- **Cohort B** — five fixed wallets over the same window. **Hindsight set, not a
  tradeable selector.** The five addresses are listed verbatim in the JSON.

## 3. Reference configuration

- Delays (seconds): `0, 1, 5, 10, 15, 20, 30`.
- Execution profile: `conservative`; fill model `wallet_only`; sizing
  `fixed_stake`; position policy `permanent`.
- Fees: **unavailable** in the tape (`fees: null`, reason recorded). `net` is
  excluding fees; the tape has no fee column.

## 4. Inventory accounting rules

- **Unit:** shares per token side (YES and NO tracked separately).
- **Share source:** `abs(signed_tokens)` when > 0, else `token_amount`, else
  `abs(cost_usd)/exec_price`.
- **Price:** `exec_price`; **notional:** `abs(cost_usd)`.
- **Average cost:** a running weighted average per side; sells reduce at the
  running average.
- **Unmatched sells:** if a side holds fewer shares than the sale, sell the held
  shares and add the excess to `unmatched_sell_shares`. Share balances are
  never driven negative.
- **Ordering:** `timestamp`, `log_index`, `tx_fingerprint`, `token_symbol`,
  `side`, `shares`, `exec_price`.
- **Complement policy:** a complement purchase is a **hedge and never an exit**.
- **Derived:** `net_shares = yes - no`; `gross_shares = yes + no`;
  `hedge_ratio = min(yes,no)/max(yes,no)` when both sides are held else `null`;
  `realized_pnl_usd = sum(sold_shares*(sell_price - running_average_cost))`.

## 5. Same-second policy

Signal-time state includes **all** events with `timestamp <= signal_ts`.
Post-signal behaviour uses `signal_ts < timestamp <= window_end`.

## 6. No-future-leakage statement

Signal features (`yes_shares`, `no_shares`, `net_shares`, `gross_shares`,
`hedge_ratio`, `realized_pnl_usd`) are computed from inventory after the signal
buy and from past events only (`timestamp <= signal_ts`). The post-signal
behaviour label is **diagnostic only** and never an entry filter in this study.

## 7. Behaviour classes and priority

Classes: `reversed`, `closed`, `reduced`, `hedged`, `added`, `no_action`.
Primary priority is applied in that order.

- `closed` — same-side shares after the window are `<= 0` while the signal-side
  holding was `> 0`.
- `reduced` — some same-side shares were sold but the position did not close.
- `hedged` — the complement was bought and no same-side shares were sold.
- `added` — more same-side shares were bought and nothing was sold or hedged.
- `reversed` — net YES-NO exposure changes sign.
- `no_action` — none of the above.

`reduction_fraction = min(same-side shares sold, same-side shares at the signal) / same-side shares at the signal`, capped at 1; the raw sold amount stays in `same_side_sold`.

## 8. Reduction buckets

Edges `0.0, 0.000001, 0.25, 0.5, 0.99, 1000000.0`; labels `no_reduction`,
`0-25pct`, `25-50pct`, `50-99pct`, `100pct_or_more`. Rows without a signal-side
holding report `no_signal_side_holding`.

## 9. Tables

`behaviour_mix`, `pnl_by_behaviour`, `reduction_buckets`, `inventory_at_signal`,
`hedge_effect`, `by_delay`, `feature_availability`, `unmatched_sells`.

## 10. Artifact paths

- JSON: `var/factors/copy_trade_wallet_inventory.json` (schema
  `copy_trade_wallet_inventory_v1`).
- Trades Parquet: `var/factors/copy_trade_wallet_inventory_trades.parquet`.
- Note: `var/factors/copy_trade_wallet_inventory_note.md`.

## 11. Determinism

No wall-clock inputs except the git SHA. Row order is frozen as cohort, delay,
signal timestamp, wallet, token. Artifact JSON is canonical (sorted keys, no
spaces, `allow_nan` false) and written atomically. The registration hash above
is the pinned identity of this document's canonical JSON.
