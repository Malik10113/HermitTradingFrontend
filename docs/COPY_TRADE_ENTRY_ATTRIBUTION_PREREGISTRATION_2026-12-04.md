# Copy-trade entry attribution — frozen preregistration (2026-12-04)

> **Status: `frozen_before_run`.** This is a **research-only** registration. It
> does not claim profitability and contains no go-live decision. Cohort B is a
> hindsight set, not a tradeable selector. No live orders, no venue credentials,
> no fund movement.

- Canonical JSON: [`docs/copy_trade_entry_attribution_preregistration_2026-12-04.json`](copy_trade_entry_attribution_preregistration_2026-12-04.json)
- Canonical hash: `sha256:c8190d4a3b76670aa5da68262bd3304f64a5f746a9efbc12f2c38fc735ff3206`
- Schema: `copy_trade_entry_attribution_preregistration_v1`
- Relationship: a **new** registration. The volatility/trend and sizing/SLTP
  registrations are not edited and remain authoritative for their own studies.

## 1. Objective

Descriptively attribute copied entries trade by trade, separating late-entry
cost from wallet selection, with expanding-window wallet performance and no
future leakage.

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
- Fees: **unavailable** in the tape (`fees: null`, reason recorded). Net is
  `gross_pnl_usd - slippage_cost_usd`; it is not a fee-inclusive figure.
- Entry features: signal price, copy-entry VWAP and raw VWAP, `deterioration_bps`,
  logit change (clamp `1e-6`), wallet signal size, trailing-60-minute token
  volume, size-to-volume, prior buys in the same token, `is_addition`. The
  trailing-volume window is `signal_ts-3600 <= t < signal_ts` — no print at or
  after the signal.

## 4. Expanding-window wallet history

Wallet outcome availability is **`resolved_ts <= signal_ts`**: only lots whose
settlement was already observed at the signal enter the history. The window is
expanding from the wallet's first resolved lot, with no fixed lookback. Minimum
`min_settled_lots = 20`; shrinkage `n*roi/(n+shrink_lots)` with
`shrink_lots = 20.0`, target `0.0`. `settled_lots < min_settled_lots` yields
`insufficient_history`. Metrics frozen in the JSON: `settlement_roi`,
`settlement_roi_shrunk`, `brier`, `calibration_error` (buckets 0.0–1.0 in 0.2
steps), `avg_holding_seconds`, `sell_edge_per_share`. `avg_holding_seconds` is
the mean `first_sell_ts - buy_ts` over lots with a strictly later sell and
`null` when no lot was sold; no holding value is derived from `resolved_ts`.

## 5. Scheduled match end — explicitly unavailable

No scheduled match-end source exists. Only observed `actual_end_utc` /
`resolved_ts` are available, and those are future information at trade time.
Therefore `time_to_scheduled_end_s` is pre-registered as **`null`** with reason
**`no_scheduled_end_source`**. No nominal 90-minute duration is ever
substituted. Observed end timestamps are labels only and never feature values.

## 6. No-leakage checklist

- [x] Wallet history uses only `resolved_ts <= signal_ts`; expanding window.
- [x] Trailing volume stops before `signal_ts` (`t < signal_ts`).
- [x] `actual_end_utc` and `resolved_ts` are labels, never features: the current
      trade's observed end/resolution is never a feature, past lots are gated
      only by `resolved_ts <= signal_ts`, and holding uses the first sell only.
- [x] `time_to_scheduled_end_s` is `null`; no invented duration.
- [x] Fees stay `null`; unresolved positions are counted and excluded, never zeroed.
- [x] No ML model; descriptive tables only.

## 7. Tables

`exit_mix`, `exit_legs`, `deterioration_deciles`, `entry_price_buckets`,
`wallet_history_buckets`, `by_league`, `by_wallet`, `by_delay`,
`market_concentration`, `feature_availability`, `time_to_scheduled_end`.

## 8. Deciles and buckets

- **Deciles:** 10 buckets, stable rank on finite values, ties by original index,
  lowest bucket `1`.
- **Entry-price bucket edges:** `0.0, 0.1, 0.25, 0.5, 0.75, 0.9, 1.0`.
- **Wallet-ROI buckets:** edges `-1.0, 0.0, 0.1, 0.25, 1e9`, labels
  `negative`, `0-10pct`, `10-25pct`, `ge25pct`, with `insufficient_history`
  reported separately.

## 9. Missing data

Scheduled match end: not available (`time_to_scheduled_end_s` stays null).
Fees: not available (`fees_usd` stays null). Unresolved positions: counted,
excluded from PnL and win rate, never zeroed. They keep a deterioration decile
and contribute to counts and feature means. `exit_mix` is by primary exit kind;
`exit_legs` decomposes raw gross wallet-sell and settlement legs so a partial
exit's settlement remainder is recoverable.

## 10. Determinism

No wall-clock inputs except the git SHA. Row order is frozen as cohort,
delay, signal timestamp, wallet, token. Artifact JSON is canonical (sorted keys,
no spaces, `allow_nan` false) and written atomically. The registration hash above
is the pinned identity of this document's canonical JSON.
