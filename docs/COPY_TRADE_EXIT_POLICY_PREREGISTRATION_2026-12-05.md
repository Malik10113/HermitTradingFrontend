# Copy-trade exit policies — frozen preregistration (2026-12-05)

> **Status: `frozen_before_run`.** This is a **research-only** registration. It
> does not claim profitability and contains no go-live decision. Cohort B is a
> hindsight set, not a tradeable selector. No live orders, no venue credentials,
> no fund movement. The study is a diagnostic historical simulation; it does
> **not** change the frozen execution engine.

- Canonical JSON: [`docs/copy_trade_exit_policy_preregistration_2026-12-05.json`](copy_trade_exit_policy_preregistration_2026-12-05.json)
- Canonical hash: `sha256:e03767e0dc1e413b6423ff29bba54e40686c0fc8f42bebe0a6fc51b4e177ee35`
- Schema: `copy_trade_exit_policy_preregistration_v1`
- Relationship: a **new** registration that reuses the cohorts, delays and
  execution profile of the Stage 2 wallet-inventory study. The Stage 2 files are
  not edited and remain authoritative for their own study.

## 1. Objective

Compare five frozen copy-trade exit policies on the same **signal universe**.
For each policy the study reports gross PnL, slippage and net PnL **excluding
fees**, the unresolved count, the win rate and the holding time. It is a
diagnostic historical simulation only: there is no profitability claim, no entry
filter, and Cohort B is never pooled with Cohort A.

### 1.1 Comparison basis

Each policy is applied to the same signals, but an exit frees a `(wallet,
token)` slot at a different time, so the per-policy **entry samples differ**
(`filled` and `max_positions` are not the same). Every policy's entry sample
(`signals`, `filled`, `duplicate_position`, `max_positions`,
`peak_open_positions`, `missed`) is reported.

The primary comparison is the **common-entry intersection** of
`(signal_ts, wallet, token_id)` across the five policies at each
`(cohort, delay)`; each policy's summary is also reported on that intersection.
The all-entry operational numbers are shown separately.

Residual caveat: entry fills can still differ because the shared print pool is
consumed in policy-specific order. The intersection removes the entry-selection
difference, not every liquidity interaction.

## 2. Cohorts

- **Cohort A** — the frozen Experiment C `consistency_primary` set per decision
  month, copied inside that month's 7-day-delayed forward window (2 months),
  with the Experiment C gap overrides (`2025-05 → 2025-08, 2025-09`;
  `2026-05 → 2026-08, 2026-09`).
- **Cohort B** — five fixed wallets over the same window. **Hindsight set, not a
  tradeable selector.** The five addresses are listed verbatim in the JSON.

## 3. Reference configuration

- Delays (seconds): `0, 1, 5, 10, 15, 20, 30` (from the Stage 2 registration).
- Execution profile: `conservative`; fill model `wallet_only`; sizing
  `fixed_stake`; position policy `permanent`.
- Fees: **unavailable** in the tape (`fees: null`, reason recorded). `net` is
  excluding fees; the tape has no fee column.
- Protective levels (stop loss / take profit) are absent because the fill model
  is `wallet_only`.

## 4. Exit policies

Exactly five policies, with these frozen ids:

| id | wallet_exit_policy | threshold | meaning |
|---|---|---|---|
| `any_sell_full` | `first_sell` | null | current control: first wallet sell, entire position |
| `reduce_50_full` | `reduction_full` | 0.5 | entire position at the crossing sell |
| `reduce_50_proportional` | `reduction_proportional` | 0.5 | sell the same cumulative fraction of the copy position as the wallet reduced |
| `reduce_100_full` | `reduction_full` | 1.0 | entire position at the 100 % crossing sell |
| `hold_to_settlement` | `hold_to_settlement` | null | wallet sells ignored |

`reduce_100_full` is registered explicitly because 100 % proportional is
identical to it; the same row is therefore **not run twice**.

## 5. Reduction definition (frozen verbatim)

- **denominator** = wallet same-side shares at the signal, including events with
  `timestamp <= signal_ts`, from the lower-bound inventory book;
- **numerator** = wallet same-side sell shares with
  `entry_fill_ts < timestamp <= window_end`;
- **share source** = `abs(cost_usd) / exec_price` for both sides (the engine's
  canonical event frame has no `signed_tokens`; using one source keeps numerator
  and denominator consistent);
- **cumulative fraction** = `min(cumulative sold, at_signal) / at_signal`, capped
  at 1.0;
- **trigger** = first sell print whose cumulative fraction reaches the threshold;
- a missing or zero signal-time holding means the threshold is never reached;
- a complement purchase is neither a reduction nor an exit;
- protective levels are absent in this study because the fill model is
  `wallet_only`.

## 6. Tables

`policy_summary`, `exit_mix`, `by_delay`, `reduction_fraction_at_trigger`,
`holding_time`, `cohort_b_hindsight`, `entry_sample`, `common_entry`. The
summary reports gross, slippage, net excluding fees, unresolved n, win rate and
holding seconds (mean and median over resolved trades only; unresolved rows are
counted, never timed).

**Caveat:** reductions in the 50–99 % bucket are reported separately; a threshold
crossing inside that bucket is not evidence of a clean exit signal.

## 7. Artifact paths

- JSON: `var/factors/copy_trade_exit_policy.json` (schema
  `copy_trade_exit_policy_v1`).
- Trades Parquet: `var/factors/copy_trade_exit_policy_trades.parquet`.
- Note: `var/factors/copy_trade_exit_policy_note.md`.

The runner records the data version at run time; it is deliberately not part of
this time-independent registration.

## 8. Determinism

No wall-clock inputs except the git SHA. Row order is frozen as cohort, delay
seconds, policy, signal timestamp, wallet, token id. Values are rounded to 6
decimal places. Artifact JSON is canonical (sorted keys, no spaces, `allow_nan`
false) and written atomically. The registration hash above is the pinned
identity of this document's canonical JSON.
