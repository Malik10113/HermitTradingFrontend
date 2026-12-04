# Copy-trade price-band / latency study — frozen preregistration (2026-12-04)

> **Status: frozen before the reported run.** This is a research variant, not a
> correction to the v2 feasibility registration. It does not claim
> profitability, significance, effectiveness or tradeability. Cohort B is a
> hindsight set, not a selector.

- Canonical JSON: [`docs/copy_trade_price_band_preregistration_2026-12-04.json`](copy_trade_price_band_preregistration_2026-12-04.json)
- Canonical hash: `sha256:e071f0cfed9fb12de345f958fc6b01d29c025947632b39433e7c14aeea656bc4`
- Schema: `copy_trade_price_band_preregistration_v1`
- Relationship: post-v2 variant requested by the owner; v2 remains the
  feasibility registration and is not edited.

## 1. Question

Does a price band around the copied wallet’s own fill, combined with a
**0–30 second** delay ladder and monthly threshold selection, change the copy
result for either cohort?

The earlier ladder used `0s, 30s, 5min, 1h, next bar`. The owner considers
1 minute and longer stale for this analysis. This study does **not** use those
delays and is a separate registration.

## 2. Cohorts

Unchanged from v2:

- **Cohort A** — the frozen Experiment C `consistency_primary` top-20 per
  decision month, copied inside that month’s 7-day-delayed forward window with
  the Experiment C gap overrides.
- **Cohort B** — the five fixed wallets, `2025-04-01 … 2026-09-01`.
  **Hindsight set, not a tradeable selector.**

## 3. Delays

`0s, 1s, 5s, 10s, 15s, 20s, 30s`. No 1-minute, 1-hour or next-bar delay.
A copy may first trade at `signal_ts + delay`; the print must also be strictly
after `signal_ts`. Search window remains 60 minutes.

## 4. Price band

A candidate print is eligible only when:

```
abs(print_price - reference_price) <= band
```

- Entry reference: the copied wallet’s own BUY fill price.
- Exit reference: the copied wallet’s own SELL fill price.
- Out-of-band prints are skipped and are **not** consumed; the walk continues
  inside the 60-minute window.
- No in-band print is a miss for an entry, and a missed exit for an exit (the
  position is held to settlement).

Frozen thresholds, in absolute probability units:

| Label | Band |
|---|---:|
| none | no filter |
| 0.25¢ | 0.0025 |
| 0.5¢ | 0.005 |
| 1¢ | 0.01 |
| 2¢ | 0.02 |
| 5¢ | 0.05 |
| 10¢ | 0.10 |

## 5. Selection

All selection uses **Conservative** net PnL. A band is eligible only if the
selection window has at least **10 closed trades**. If none is eligible, the
fallback is **no filter**.

| Mode | Selection rule |
|---|---|
| `rolling_1m` | Month `m` uses the band with the highest Conservative net in month `m-1`. |
| `expanding` | Month `m` uses the band with the highest cumulative Conservative net over all months strictly before `m`. |
| `full_sample` | One band with the highest total Conservative net over the whole sample, applied to every month. **In-sample upper bound, not a selector.** |

`rolling_1m` and `expanding` are point-in-time. `full_sample` is explicitly
in-sample and must never be presented as a tradeable result. Ties prefer less
filtering: no band first, then the widest band.

## 6. Profiles, fees and exits

- Primary profile: **Conservative** (10 bps, minimum absolute 0.001).
- Also reported: **Frictionless** (upper bound) and **Stress** (25 bps,
  minimum absolute 0.002).
- Fees are **not available** in the tape and are never assumed zero. Every net
  figure is `net_excl_fees`.
- Exits, settlement, missed closes, shared print liquidity, caps and one
  position per token are unchanged from v2. A mirrored sell with no in-band
  print is a missed exit held to settlement.

## 7. Output

Per fixed band and per selection mode:

- signals, filled, missed, capacity-capped fraction;
- gross, slippage, net excluding fees, ROI on the $100,000 paper bankroll,
  cost in bps, turnover, max drawdown;
- top-wallet and top-month absolute concentration;
- monthly path, selected-band counts and the month-by-month selection path;
- aggregate mean/sd/Newey–West t/power/MDE where the monthly series supports it.

Every threshold and every delay is reported, not only the best. There is no
feasibility gate in this variant; it is a selection study.

## 8. Change control

Any change to delays, thresholds, selection modes, minimum trades, cohorts,
fill model or exits is a new registration with a new canonical hash, never an
edit. `full_sample` is an in-sample upper bound; it is not evidence that a band
choice would have been available in real time.
