# Copy-trade feasibility — consistency cohort and hindsight top five (2026-12-03)

> **Feasibility scoping result, not a verdict.** Nothing here is a profitability, significance, effectiveness or tradeability claim. Fees are **not available** in the tape and are never assumed zero; every net figure is `net_excl_fees`.

- Canonical preregistration hash: `sha256:353546a8bfef63323f8f85202d8500ed0bc65e04cdaa3c9f9a9a5741aeae366f`
- Preregistration: `docs/copy_trade_feasibility_preregistration_2026-12-03.json`
- Frozen before the run; a change is a new registration with a new hash.

## Data versions

| Item | Version |
|---|---|
| Tape event frame | `73c737dd…1ba3c2` |
| Membership panel | `044734f0…808c5a` |
| Membership artifact | `044734f0…808c5a` |

The membership panel and the current tape are different versions (`membership_panel_match=True`, `tape_vs_membership_versions_differ=True`). Cohort A membership is taken frozen from Experiment C and is never recomputed; fills always come from the current tape. The mismatch is reported, not hidden.

Event frame: 15,582,910 rows = 2 × 7,791,455 tape fills. Settlement: `/root/HermitTradingFrontend/var/settlement/settlement.parquet`.

## What was simulated

- **Cohort A** — the frozen Experiment C `consistency_primary` top-20 per decision month, copied only inside that month's forward window (7-day delay, Experiment C gap overrides).
- **Cohort B** — the five fixed wallets from the prior forward-PnL clustering analysis, 2025-04-01 … 2026-09-01. **Hindsight set, not a tradeable selector.**
- Signals are BUY fills. One copy position per `(wallet, market, token)`; later buys are skipped. A copied SELL closes the position; a sell with no copy position is a missed close, never a short.
- Delay ladder: 0 s (upper bound only), 30 s, 5 min, 1 h, next 1-minute bar open. The gate uses 5 min.
- Copy target = min($1,000, 5% × signal notional), reduced by remaining token/market/total caps and cash. Prints are walked up to 10 fills inside a 60-minute window.
- Fees: **not available** (the tape has no fee/rebate column). Book has no L2 coverage and resolves to Conservative with `reason: no_book_coverage`.

## Gate

**Cohort A — not_feasible_under_assumptions**

| Check | Result |
|---|---|
| net_positive_conservative | fail |
| net_positive_stress | fail |
| capacity | pass |
| wallet_concentration | pass |
| month_concentration | pass |
| enough_months | pass |
| enough_signals | pass |

**Cohort B — not_feasible_under_assumptions** (hindsight set, not a tradeable selector)

| Check | Result |
|---|---|
| net_positive_conservative | fail |
| net_positive_stress | fail |
| capacity | pass |
| wallet_concentration | pass |
| month_concentration | pass |
| enough_months | pass |
| enough_signals | pass |

## Fragility and signal disposition

The gate is mechanical. Read it beside these cuts, not instead of them.

### Cohort A

| Disposition | Count |
|---|---:|
| Signals | 284,938 |
| Filled | 10,813 |
| Missed (no print in window) | 1,576 |
| Skipped: duplicate position | 262,800 |
| Skipped: token cap | 0 |
| Skipped: market cap | 0 |
| Skipped: total exposure cap | 0 |
| Skipped: cash | 0 |
| Skipped: max concurrent positions | 9,356 |
| Skipped: copy target below $0.01 | 393 |
| Unresolved / unpriced | 113 |
| Capacity-capped fills | 345 |

- Drop-largest-month mean monthly net ROI: `-0.0026`.

### Cohort B — hindsight set, not a tradeable selector

| Disposition | Count |
|---|---:|
| Signals | 60,177 |
| Filled | 1,558 |
| Missed (no print in window) | 357 |
| Skipped: duplicate position | 58,195 |
| Skipped: token cap | 0 |
| Skipped: market cap | 0 |
| Skipped: total exposure cap | 0 |
| Skipped: cash | 0 |
| Skipped: max concurrent positions | 0 |
| Skipped: copy target below $0.01 | 67 |
| Unresolved / unpriced | 36 |
| Capacity-capped fills | 136 |

- Drop-largest-month mean monthly net ROI: `-0.0035`.

## Headline — 5-minute delay and next bar

### Cohort A

| Delay | Profile | Signals | Filled | Missed | Capacity-capped | Gross $ | Slip $ | Net excl fees $ | Net ROI | Cost bps | Max DD $ |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 0s | Frictionless | 284,938 | 10,969 | 966 | 3.25% | -5,692.17 | 0.00 | -5,692.17 | -0.0569 | 0.0000 | 7,824.49 |
| 0s | Optimistic | 284,938 | 10,969 | 966 | 3.25% | -5,692.17 | 0.00 | -5,692.17 | -0.0569 | 0.0000 | 7,824.49 |
| 0s | Conservative | 284,938 | 10,969 | 966 | 3.25% | -5,692.17 | 469.40 | -6,161.58 | -0.0616 | 26.0174 | 8,263.80 |
| 0s | Stress | 284,938 | 10,969 | 966 | 3.25% | -5,692.17 | 951.76 | -6,643.93 | -0.0664 | 52.6446 | 8,714.12 |
| 0s | Book | 284,938 | 10,969 | 966 | 3.25% | -5,692.17 | 469.40 | -6,161.58 | -0.0616 | 26.0174 | 8,263.80 |
| 5min | Frictionless | 284,938 | 10,813 | 1,576 | 3.19% | -6,611.29 | 0.00 | -6,611.29 | -0.0661 | 0.0000 | 8,033.66 |
| 5min | Optimistic | 284,938 | 10,813 | 1,576 | 3.19% | -6,611.29 | 0.00 | -6,611.29 | -0.0661 | 0.0000 | 8,033.66 |
| 5min | Conservative | 284,938 | 10,813 | 1,576 | 3.19% | -6,611.29 | 534.70 | -7,145.99 | -0.0715 | 27.0500 | 8,530.57 |
| 5min | Stress | 284,938 | 10,813 | 1,576 | 3.19% | -6,611.29 | 1,086.19 | -7,697.48 | -0.0770 | 54.8333 | 9,041.94 |
| 5min | Book | 284,938 | 10,813 | 1,576 | 3.19% | -6,611.29 | 534.70 | -7,145.99 | -0.0715 | 27.0500 | 8,530.57 |
| next_bar | Frictionless | 284,938 | 10,940 | 1,162 | 3.17% | -11,728.90 | 0.00 | -11,728.90 | -0.1173 | 0.0000 | 13,291.50 |
| next_bar | Optimistic | 284,938 | 10,940 | 1,162 | 3.17% | -11,728.90 | 0.00 | -11,728.90 | -0.1173 | 0.0000 | 13,291.50 |
| next_bar | Conservative | 284,938 | 10,940 | 1,162 | 3.17% | -11,728.90 | 515.31 | -12,244.21 | -0.1224 | 26.6647 | 13,777.19 |
| next_bar | Stress | 284,938 | 10,940 | 1,162 | 3.17% | -11,728.90 | 1,044.44 | -12,773.34 | -0.1277 | 53.9317 | 14,274.68 |
| next_bar | Book | 284,938 | 10,940 | 1,162 | 3.17% | -11,728.90 | 515.31 | -12,244.21 | -0.1224 | 26.6647 | 13,777.19 |

### Cohort B — hindsight set, not a tradeable selector

| Delay | Profile | Signals | Filled | Missed | Capacity-capped | Gross $ | Slip $ | Net excl fees $ | Net ROI | Cost bps | Max DD $ |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 0s | Frictionless | 60,177 | 1,595 | 215 | 9.72% | 662.28 | 0.00 | 662.28 | 0.0066 | 0.0000 | 6,043.62 |
| 0s | Optimistic | 60,177 | 1,595 | 215 | 9.72% | 662.28 | 0.00 | 662.28 | 0.0066 | 0.0000 | 6,043.62 |
| 0s | Conservative | 60,177 | 1,595 | 215 | 9.72% | 662.28 | 244.28 | 418.00 | 0.0042 | 25.3084 | 6,118.12 |
| 0s | Stress | 60,177 | 1,595 | 215 | 9.72% | 662.28 | 491.65 | 170.63 | 0.0017 | 50.8274 | 6,192.68 |
| 0s | Book | 60,177 | 1,595 | 215 | 9.72% | 662.28 | 244.28 | 418.00 | 0.0042 | 25.3084 | 6,118.12 |
| 5min | Frictionless | 60,177 | 1,558 | 357 | 8.73% | -1,090.59 | 0.00 | -1,090.59 | -0.0109 | 0.0000 | 4,982.10 |
| 5min | Optimistic | 60,177 | 1,558 | 357 | 8.73% | -1,090.59 | 0.00 | -1,090.59 | -0.0109 | 0.0000 | 4,982.10 |
| 5min | Conservative | 60,177 | 1,558 | 357 | 8.73% | -1,090.59 | 276.24 | -1,366.83 | -0.0137 | 25.6250 | 5,059.02 |
| 5min | Stress | 60,177 | 1,558 | 357 | 8.73% | -1,090.59 | 555.51 | -1,646.09 | -0.0165 | 51.4208 | 5,166.67 |
| 5min | Book | 60,177 | 1,558 | 357 | 8.73% | -1,090.59 | 276.24 | -1,366.83 | -0.0137 | 25.6250 | 5,059.02 |
| next_bar | Frictionless | 60,177 | 1,590 | 303 | 8.80% | -4,498.24 | 0.00 | -4,498.24 | -0.0450 | 0.0000 | 6,458.35 |
| next_bar | Optimistic | 60,177 | 1,590 | 303 | 8.80% | -4,498.24 | 0.00 | -4,498.24 | -0.0450 | 0.0000 | 6,458.35 |
| next_bar | Conservative | 60,177 | 1,590 | 303 | 8.80% | -4,498.24 | 263.69 | -4,761.94 | -0.0476 | 25.6012 | 6,532.57 |
| next_bar | Stress | 60,177 | 1,590 | 303 | 8.80% | -4,498.24 | 530.64 | -5,028.88 | -0.0503 | 51.4065 | 6,606.89 |
| next_bar | Book | 60,177 | 1,590 | 303 | 8.80% | -4,498.24 | 263.69 | -4,761.94 | -0.0476 | 25.6012 | 6,532.57 |

## Delay ladder — Conservative

| Cohort | Delay | Filled | Net excl fees $ | Net ROI | Capacity-capped | Mean delay move bps |
|---|---|---:|---:|---:|---:|---:|
| A | 0s | 10,969 | -6,161.58 | -0.0616 | 3.25% | 1,697.5729 |
| A | 30s | 10,938 | -9,230.79 | -0.0923 | 3.20% | 2,076.1706 |
| A | 5min | 10,813 | -7,145.99 | -0.0715 | 3.19% | 2,329.9985 |
| A | 1h | 9,883 | -16.70 | -0.0002 | 5.47% | 3,018.7207 |
| A | next_bar | 10,940 | -12,244.21 | -0.1224 | 3.17% | 2,040.8254 |
| B | 0s | 1,595 | 418.00 | 0.0042 | 9.72% | 7,500.8208 |
| B | 30s | 1,587 | -762.02 | -0.0076 | 9.01% | 8,325.9943 |
| B | 5min | 1,558 | -1,366.83 | -0.0137 | 8.73% | 9,339.3644 |
| B | 1h | 1,388 | 2,911.14 | 0.0291 | 14.99% | 9,238.2860 |
| B | next_bar | 1,590 | -4,761.94 | -0.0476 | 8.80% | 7,981.2633 |

## Monthly path — 5-minute delay

### Cohort A — Conservative

| Month | Closed | Gross $ | Slip $ | Net excl fees $ | Net ROI |
|---|---:|---:|---:|---:|---:|
| 2025-05 | 177 | 46.32 | 3.54 | 42.78 | 0.0004 |
| 2025-08 | 421 | -84.71 | 5.40 | -90.10 | -0.0009 |
| 2025-09 | 915 | 986.13 | 21.36 | 964.78 | 0.0096 |
| 2025-10 | 761 | -605.24 | 13.33 | -618.57 | -0.0062 |
| 2025-11 | 834 | -527.39 | 18.34 | -545.73 | -0.0055 |
| 2025-12 | 871 | -1,427.15 | 38.21 | -1,465.36 | -0.0147 |
| 2026-01 | 1267 | -3,487.84 | 56.43 | -3,544.26 | -0.0354 |
| 2026-02 | 1330 | 2,597.14 | 92.97 | 2,504.17 | 0.0250 |
| 2026-03 | 1138 | -310.93 | 84.30 | -395.23 | -0.0040 |
| 2026-04 | 1139 | 911.33 | 68.08 | 843.25 | 0.0084 |
| 2026-05 | 1074 | -3,897.35 | 88.84 | -3,986.19 | -0.0399 |
| 2026-08 | 96 | -60.59 | 10.98 | -71.56 | -0.0007 |
| 2026-09 | 677 | -751.03 | 32.92 | -783.94 | -0.0078 |

### Cohort A — Stress

| Month | Closed | Gross $ | Slip $ | Net excl fees $ | Net ROI |
|---|---:|---:|---:|---:|---:|
| 2025-05 | 177 | 46.32 | 7.24 | 39.08 | 0.0004 |
| 2025-08 | 421 | -84.71 | 11.21 | -95.92 | -0.0010 |
| 2025-09 | 915 | 986.13 | 44.15 | 941.98 | 0.0094 |
| 2025-10 | 761 | -605.24 | 27.61 | -632.85 | -0.0063 |
| 2025-11 | 834 | -527.39 | 37.50 | -564.89 | -0.0056 |
| 2025-12 | 871 | -1,427.15 | 77.19 | -1,504.34 | -0.0150 |
| 2026-01 | 1267 | -3,487.84 | 113.64 | -3,601.48 | -0.0360 |
| 2026-02 | 1330 | 2,597.14 | 188.20 | 2,408.94 | 0.0241 |
| 2026-03 | 1138 | -310.93 | 170.67 | -481.60 | -0.0048 |
| 2026-04 | 1139 | 911.33 | 138.39 | 772.94 | 0.0077 |
| 2026-05 | 1074 | -3,897.35 | 180.79 | -4,078.13 | -0.0408 |
| 2026-08 | 96 | -60.59 | 21.95 | -82.54 | -0.0008 |
| 2026-09 | 677 | -751.03 | 67.65 | -818.67 | -0.0082 |

Cohort A aggregate (Conservative, 5 min): n=13, mean=-0.5497 pp, sd=1.7332 pp, NW t=-1.4393, power=0.1507, MDE=1.4669 pp.

### Cohort B — Conservative (hindsight)

| Month | Closed | Gross $ | Slip $ | Net excl fees $ | Net ROI |
|---|---:|---:|---:|---:|---:|
| 2025-04 | 26 | -152.42 | 0.76 | -153.18 | -0.0015 |
| 2025-05 | 27 | -22.05 | 0.33 | -22.38 | -0.0002 |
| 2025-08 | 51 | -159.14 | 0.54 | -159.68 | -0.0016 |
| 2025-09 | 80 | 14.20 | 1.03 | 13.17 | 0.0001 |
| 2025-10 | 143 | -718.19 | 11.30 | -729.49 | -0.0073 |
| 2025-11 | 143 | -793.35 | 7.77 | -801.13 | -0.0080 |
| 2025-12 | 184 | -10.95 | 28.17 | -39.12 | -0.0004 |
| 2026-01 | 222 | -13.39 | 40.71 | -54.10 | -0.0005 |
| 2026-02 | 215 | 3,242.26 | 55.25 | 3,187.01 | 0.0319 |
| 2026-03 | 133 | -2,057.56 | 33.78 | -2,091.34 | -0.0209 |
| 2026-04 | 57 | -808.65 | 17.03 | -825.68 | -0.0083 |
| 2026-05 | 113 | 3,049.04 | 48.87 | 3,000.16 | 0.0300 |
| 2026-08 | 121 | -2,610.36 | 28.61 | -2,638.97 | -0.0264 |
| 2026-09 | 7 | -50.02 | 2.09 | -52.11 | -0.0005 |

### Cohort B — Stress (hindsight)

| Month | Closed | Gross $ | Slip $ | Net excl fees $ | Net ROI |
|---|---:|---:|---:|---:|---:|
| 2025-04 | 26 | -152.42 | 1.56 | -153.97 | -0.0015 |
| 2025-05 | 27 | -22.05 | 0.66 | -22.71 | -0.0002 |
| 2025-08 | 51 | -159.14 | 1.08 | -160.22 | -0.0016 |
| 2025-09 | 80 | 14.20 | 2.08 | 12.12 | 0.0001 |
| 2025-10 | 143 | -718.19 | 22.74 | -740.93 | -0.0074 |
| 2025-11 | 143 | -793.35 | 15.72 | -809.07 | -0.0081 |
| 2025-12 | 184 | -10.95 | 56.58 | -67.53 | -0.0007 |
| 2026-01 | 222 | -13.39 | 81.45 | -94.84 | -0.0009 |
| 2026-02 | 215 | 3,242.26 | 110.70 | 3,131.56 | 0.0313 |
| 2026-03 | 133 | -2,057.56 | 68.43 | -2,125.99 | -0.0213 |
| 2026-04 | 57 | -808.65 | 34.06 | -842.71 | -0.0084 |
| 2026-05 | 113 | 3,049.04 | 98.11 | 2,950.93 | 0.0295 |
| 2026-08 | 121 | -2,610.36 | 58.17 | -2,668.53 | -0.0267 |
| 2026-09 | 7 | -50.02 | 4.18 | -54.20 | -0.0005 |

Cohort B aggregate (Conservative, 5 min): n=14, mean=-0.0976 pp, sd=1.5757 pp, NW t=-0.3277, power=0.0353, MDE=1.2762 pp.

## Robustness cuts (5 min, Conservative)

| Cohort | Cut | Mean monthly net ROI |
|---|---|---:|
| A | drop_largest_month | -0.0026 |
| A | exclude_2026_01 | -0.0030 |
| A | exclude_2026_08 | -0.0059 |
| B | drop_largest_month | -0.0035 |
| B | exclude_2026_01 | -0.0010 |
| B | exclude_2026_08 | 0.0010 |

## Per-wallet contribution (5 min, Conservative, top 10 by absolute PnL)

| Cohort | Wallet | Net excl fees $ | Abs share |
|---|---|---:|---:|
| A | `0x2005d16a84ceefa912d4e380cd32e7ff827875ea` | 2,583.22 | 33.62% |
| A | `0x37e053beabee77acc15e641dfe8e395b2b2d024e` | -2,944.03 | 13.56% |
| A | `0xf68a281980f8c13828e84e147e3822381d6e5b1b` | -2,469.81 | 8.67% |
| A | `0x57cd939930fd119067ca9dc42b22b3e15708a0fb` | 814.07 | 7.17% |
| A | `0xd776f0a066fd3014ecfac89cfd414440982bffeb` | -4,125.22 | 3.78% |
| A | `0xdbb9b3616f733e19278d1ca6f3207a8344b5ed8d` | 217.42 | 3.61% |
| A | `0xc8b438e4a1c10643ea0ea3e59bcaadc73174f05d` | -639.53 | 3.52% |
| A | `0x18670d5a83b7b38d509398067c095d4c321992ca` | -279.21 | 2.93% |
| A | `0xf5198df69e13937a40d1c76d6f72d9aa067d906b` | -336.42 | 2.70% |
| A | `0x160bf4f27cdaaaed1408ccd1558ab30c210d4296` | 89.75 | 2.24% |
| B | `0x37e053beabee77acc15e641dfe8e395b2b2d024e` | -3,647.04 | 34.14% |
| B | `0x2c335066fe58fe9237c3d3dc7b275c2a034a0563` | -785.13 | 31.25% |
| B | `0xdc876e6873772d38716fda7f2452a78d426d7ab6` | 5,308.74 | 27.88% |
| B | `0x8b3234f9027f4e994e949df4b48b90ab79015950` | -2,193.39 | 6.51% |
| B | `0x71cd52a9bf9121cf8376ba13999468f5d659912d` | -50.01 | 0.21% |

## What this does not say

- It does not say either cohort is profitable, significant, effective, working or tradeable.
- Cohort B was selected using full-period forward PnL. It is a descriptive feasibility probe, not a selector.
- The tape has no fees. Net figures exclude fees; Frictionless is only a labelled upper bound.
- Capacity is modelled from observed prints, not from a live order book. Partial exits whose remainder cannot be priced are excluded and counted.
- The tape has no bid/ask. The copy fill for both a buy and a sell is the next observed print, so sell proceeds are optimistic relative to a fill-and-kill bid walk; Conservative and Stress add only the declared slippage.
- The one-position-per-token rule is strict: a later buy in a token already seen is a duplicate skip even after the first position closes.

## Reproduce

```bash
uv run python scripts/copy_trade_feasibility.py
```
