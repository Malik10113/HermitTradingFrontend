# Copy-trade entry filters — frozen preregistration (2026-12-06)

> **Status: `frozen`.** This is a **research-only** registration for a Stage 3
> diagnostic. It tests pre-signal entry filters one at a time. It makes no
> profitability claim, contains no go-live decision and changes no execution
> engine. Cohort B is a hindsight set and is reported full-sample only.

- Canonical JSON: [`docs/copy_trade_entry_filter_preregistration_2026-12-06.json`](copy_trade_entry_filter_preregistration_2026-12-06.json)
- Canonical hash: `sha256:be0d9f5d9055c06df03db7f13ce1e41e83ebf56c3eb2f6b05db8928d5a6d5ae3`
- Schema: `copy_trade_entry_filter_preregistration_v1`
- Contracts: `backend/data/copy_trade/entry_filter_contracts.py`

## 1. Purpose

Stage 3 asks a single diagnostic question: given the Stage 1 attribution sample
(85,057 rows), does restricting entries to one pre-signal band change the
per-trade outcome distribution? Each filter family is tested **one band at a
time**, never combined, and every number reported is a historical simulation
over stored data. Nothing here says a band "works" or should be traded.

The value column is `net_pnl_excl_fees_usd`. Fees are **null, not available**:
the tape has no fee column, so `net` is gross minus recorded slippage and never
includes a fee estimate.

## 2. Filter grid

| Family | Field | Bands |
|---|---|---|
| `price_band` | `signal_price` | `p000_010` [0.0, 0.1) · `p010_025` [0.1, 0.25) · `p025_050` [0.25, 0.5) · `p050_075` [0.5, 0.75) · `p075_090` [0.75, 0.9) · `p090_100` [0.9, 1.0] |
| `wallet_roi` | `wallet_settlement_roi` | `roi_le_m20` (-inf, -0.2) · `roi_m20_000` [-0.2, 0.0) · `roi_000_020` [0.0, 0.2) · `roi_020_050` [0.2, 0.5) · `roi_gt_050` [0.5, +inf) |

### 2.1 Band-boundary rule

Membership is frozen as `low <= x < high`. A `low` of `null` means `-inf`; a
`high` of `null` means `+inf`. The final price band `p090_100` is the one
exception on the right edge: it includes `x == 1.0` so a resolved certainty
price is never dropped by the grid.

### 2.2 Missing-data rule

- Unknown feature value → the row is **excluded** (`unknown_feature: exclude`).
- `wallet_insufficient_history == true` (273 rows) → the row is always
  `insufficient_history` and **excluded** from `wallet_roi` bands.
- Unresolved outcome → the row is **counted, not zeroed**
  (`unresolved_outcome: counted_not_zeroed`); an unresolved trade never enters
  a band's net as a fake `0`.

## 3. Leakage rule

Only `signal_price` and `wallet_settlement_roi` may be filtered on. Both are
known at or before the decision instant. **Never filter on
`entry_price_bucket` or `copy_entry_vwap`**: those are post-delay information
and using them would condition entry on the price the copy actually achieved.

## 4. Estimation modes and cohorts

- Modes are `expanding` and `full_sample`; `expanding` is primary.
- **Cohort A** (`decision_month` present) permits `expanding` and
  `full_sample`.
- **Cohort B** (`decision_month == "all"`, five fixed wallets) permits
  `full_sample` **only**. It is a hindsight set with no per-month decision
  point, so an expanding window would be a fabricated timestamp, not a
  selector. It is never pooled with Cohort A.

### 4.1 Selection rule

A band spec is eligible for decision month `m` in the `expanding` mode **only
if** the months strictly before `m` had `n >= 10` closed trades
(`min_selection_trades`) **and** cumulative net `> 0`
(`prior_expanding_net_positive`). Otherwise the month falls back to the
unfiltered rows for that cohort, delay and month. `full_sample` picks the band
with the highest total net and applies it everywhere; it is an in-sample upper
bound, not a selector.

Delays are `0, 1, 5, 10, 15, 20, 30` seconds.

## 5. Inference

- **Cluster unit:** `condition_id`. Every interval is clustered by the market,
  because trades inside one condition share an outcome and are not independent.
- **Bootstrap:** 1,000 resamples, seed `0`, alpha `0.05`, evaluated at the
  30-second delay.
- **Multiplicity:** Holm correction over the
  `family_x_cohort_x_delay` family.
- **Paired test:** Newey–West paired t with lag `0`, against the baseline
  `all_rows_same_cohort_delay_month` — the same cohort, delay and month,
  unfiltered.

## 6. What this registration is not

No profitability claim; no combined filter; no fee estimate; no live trading;
no change to the frozen execution engine. A band that looks positive here is a
hypothesis for later pre-registration, not a result.
