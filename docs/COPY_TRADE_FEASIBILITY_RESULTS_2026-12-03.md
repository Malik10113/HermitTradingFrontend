# Copy-trade feasibility — consistency cohort and hindsight top five (2026-12-03)

> **Feasibility scoping result, not a verdict.** Nothing here is a profitability, significance, effectiveness or tradeability claim. Fees are **not available** in the tape and are never assumed zero; every net figure is `net_excl_fees`.

- Canonical preregistration hash: `sha256:587f773cb37c1e2d7514706d376b94718eeac07a29621fdb326e367c62769047`
- Preregistration: `docs/copy_trade_feasibility_preregistration_2026-12-03.json`
- Frozen before the run; a change is a new registration with a new hash.

## Data versions

| Item | Version |
|---|---|
| Tape event frame | `73c737dd…1ba3c2` |
| Membership panel | `044734f0…808c5a` |
| Membership artifact | `044734f0…808c5a` |
| Settlement file | `3e424f2d…d36aa9` |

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

**Cohort B — inconclusive** (hindsight set, not a tradeable selector)

| Check | Result |
|---|---|
| net_positive_conservative | pass |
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
| Filled | 10,634 |
| Missed (no print in window) | 1,580 |
| Skipped: duplicate position | 260,271 |
| Skipped: token cap | 0 |
| Skipped: market cap | 0 |
| Skipped: total exposure cap | 0 |
| Skipped: cash | 0 |
| Skipped: max concurrent positions | 12,061 |
| Skipped: copy target below $0.01 | 392 |
| Missed closes (sell with no position) | 116,640 |
| Unresolved / unpriced | 96 |
| Capacity-capped fills | 302 |

- Drop-largest-month mean monthly net ROI: `-0.0018`.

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
| Missed closes (sell with no position) | 8,793 |
| Unresolved / unpriced | 31 |
| Capacity-capped fills | 123 |

- Dropping the largest exit month flips the mean monthly net ROI negative (`-0.0031`), so the positive headline is not robust to one month.
- The sign flips between the 5-minute and next-bar delays (218.87 vs -3,617.96 USD under Conservative). That is a delay-sensitivity warning, not a stable edge.
- One positive wallet (`0xdc876e6873772d38716fda7f2452a78d426d7ab6`) contributes $4,571.60, more than the total net; other wallets offset it. The result is carried by one wallet.

## Headline — 5-minute delay and next bar

### Cohort A

| Delay | Profile | Signals | Filled | Missed | Capacity-capped | Gross $ | Slip $ | Net excl fees $ | Net ROI | Cost bps | Max DD $ |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 0s | Frictionless | 284,938 | 10,946 | 975 | 2.92% | -6,006.53 | 0.00 | -6,006.53 | -0.0601 | 0.0000 | 8,181.65 |
| 0s | Optimistic | 284,938 | 10,946 | 975 | 2.92% | -6,006.53 | 0.00 | -6,006.53 | -0.0601 | 0.0000 | 8,181.65 |
| 0s | Conservative | 284,938 | 10,946 | 975 | 2.92% | -6,006.53 | 494.90 | -6,501.42 | -0.0650 | 26.2646 | 8,646.99 |
| 0s | Stress | 284,938 | 10,946 | 975 | 2.92% | -6,006.53 | 1,003.20 | -7,009.73 | -0.0701 | 53.1311 | 9,123.82 |
| 0s | Book | 284,938 | 10,946 | 975 | 2.92% | -6,006.53 | 494.90 | -6,501.42 | -0.0650 | 26.2646 | 8,646.99 |
| 5min | Frictionless | 284,938 | 10,634 | 1,580 | 2.84% | -5,478.92 | 0.00 | -5,478.92 | -0.0548 | 0.0000 | 7,533.36 |
| 5min | Optimistic | 284,938 | 10,634 | 1,580 | 2.84% | -5,478.92 | 0.00 | -5,478.92 | -0.0548 | 0.0000 | 7,533.36 |
| 5min | Conservative | 284,938 | 10,634 | 1,580 | 2.84% | -5,478.92 | 534.38 | -6,013.30 | -0.0601 | 26.4665 | 7,774.40 |
| 5min | Stress | 284,938 | 10,634 | 1,580 | 2.84% | -5,478.92 | 1,085.12 | -6,564.05 | -0.0656 | 53.6302 | 8,290.09 |
| 5min | Book | 284,938 | 10,634 | 1,580 | 2.84% | -5,478.92 | 534.38 | -6,013.30 | -0.0601 | 26.4665 | 7,774.40 |
| next_bar | Frictionless | 284,938 | 10,911 | 1,164 | 2.80% | -10,051.83 | 0.00 | -10,051.83 | -0.1005 | 0.0000 | 11,693.57 |
| next_bar | Optimistic | 284,938 | 10,911 | 1,164 | 2.80% | -10,051.83 | 0.00 | -10,051.83 | -0.1005 | 0.0000 | 11,693.57 |
| next_bar | Conservative | 284,938 | 10,911 | 1,164 | 2.80% | -10,051.83 | 533.45 | -10,585.28 | -0.1059 | 26.7903 | 12,198.38 |
| next_bar | Stress | 284,938 | 10,911 | 1,164 | 2.80% | -10,051.83 | 1,081.14 | -11,132.97 | -0.1113 | 54.1819 | 12,715.47 |
| next_bar | Book | 284,938 | 10,911 | 1,164 | 2.80% | -10,051.83 | 533.45 | -10,585.28 | -0.1059 | 26.7903 | 12,198.38 |

### Cohort B — hindsight set, not a tradeable selector

| Delay | Profile | Signals | Filled | Missed | Capacity-capped | Gross $ | Slip $ | Net excl fees $ | Net ROI | Cost bps | Max DD $ |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 0s | Frictionless | 60,177 | 1,595 | 215 | 8.97% | 1,995.22 | 0.00 | 1,995.22 | 0.0200 | 0.0000 | 6,564.50 |
| 0s | Optimistic | 60,177 | 1,595 | 215 | 8.97% | 1,995.22 | 0.00 | 1,995.22 | 0.0200 | 0.0000 | 6,564.50 |
| 0s | Conservative | 60,177 | 1,595 | 215 | 8.97% | 1,995.22 | 261.02 | 1,734.20 | 0.0173 | 25.4252 | 6,642.35 |
| 0s | Stress | 60,177 | 1,595 | 215 | 8.97% | 1,995.22 | 525.25 | 1,469.97 | 0.0147 | 51.0531 | 6,720.26 |
| 0s | Book | 60,177 | 1,595 | 215 | 8.97% | 1,995.22 | 261.02 | 1,734.20 | 0.0173 | 25.4252 | 6,642.35 |
| 5min | Frictionless | 60,177 | 1,558 | 357 | 7.89% | 500.86 | 0.00 | 500.86 | 0.0050 | 0.0000 | 6,306.65 |
| 5min | Optimistic | 60,177 | 1,558 | 357 | 7.89% | 500.86 | 0.00 | 500.86 | 0.0050 | 0.0000 | 6,306.65 |
| 5min | Conservative | 60,177 | 1,558 | 357 | 7.89% | 500.86 | 281.99 | 218.87 | 0.0022 | 24.7255 | 6,389.16 |
| 5min | Stress | 60,177 | 1,558 | 357 | 7.89% | 500.86 | 567.02 | -66.16 | -0.0007 | 49.6114 | 6,472.76 |
| 5min | Book | 60,177 | 1,558 | 357 | 7.89% | 500.86 | 281.99 | 218.87 | 0.0022 | 24.7255 | 6,389.16 |
| next_bar | Frictionless | 60,177 | 1,590 | 303 | 7.86% | -3,342.29 | 0.00 | -3,342.29 | -0.0334 | 0.0000 | 7,689.43 |
| next_bar | Optimistic | 60,177 | 1,590 | 303 | 7.86% | -3,342.29 | 0.00 | -3,342.29 | -0.0334 | 0.0000 | 7,689.43 |
| next_bar | Conservative | 60,177 | 1,590 | 303 | 7.86% | -3,342.29 | 275.67 | -3,617.96 | -0.0362 | 25.4337 | 7,816.03 |
| next_bar | Stress | 60,177 | 1,590 | 303 | 7.86% | -3,342.29 | 554.64 | -3,896.92 | -0.0390 | 51.0599 | 7,942.98 |
| next_bar | Book | 60,177 | 1,590 | 303 | 7.86% | -3,342.29 | 275.67 | -3,617.96 | -0.0362 | 25.4337 | 7,816.03 |

## Delay ladder — Conservative

| Cohort | Delay | Filled | Net excl fees $ | Net ROI | Capacity-capped | Mean delay move bps |
|---|---|---:|---:|---:|---:|---:|
| A | 0s | 10,946 | -6,501.42 | -0.0650 | 2.92% | 1,699.0503 |
| A | 30s | 10,911 | -8,126.47 | -0.0813 | 2.77% | 2,082.8191 |
| A | 5min | 10,634 | -6,013.30 | -0.0601 | 2.84% | 2,325.8668 |
| A | 1h | 9,286 | 2,471.64 | 0.0247 | 5.01% | 2,988.5150 |
| A | next_bar | 10,911 | -10,585.28 | -0.1059 | 2.80% | 2,040.9622 |
| B | 0s | 1,595 | 1,734.20 | 0.0173 | 8.97% | 7,500.5452 |
| B | 30s | 1,587 | 682.43 | 0.0068 | 8.00% | 8,325.9943 |
| B | 5min | 1,558 | 218.87 | 0.0022 | 7.89% | 9,339.6465 |
| B | 1h | 1,388 | 1,906.31 | 0.0191 | 13.83% | 9,238.5836 |
| B | next_bar | 1,590 | -3,617.96 | -0.0362 | 7.86% | 7,980.8702 |

## Monthly path — 5-minute delay

### Cohort A — Conservative

| Month | Closed | Gross $ | Slip $ | Net excl fees $ | Net ROI |
|---|---:|---:|---:|---:|---:|
| 2025-05 | 176 | -7.20 | 2.96 | -10.15 | -0.0001 |
| 2025-08 | 412 | -77.00 | 4.90 | -81.90 | -0.0008 |
| 2025-09 | 890 | 1,358.72 | 18.49 | 1,340.23 | 0.0134 |
| 2025-10 | 745 | -600.26 | 12.22 | -612.48 | -0.0061 |
| 2025-11 | 795 | -557.17 | 16.73 | -573.90 | -0.0057 |
| 2025-12 | 879 | -1,460.57 | 37.69 | -1,498.25 | -0.0150 |
| 2026-01 | 1224 | -3,805.19 | 57.83 | -3,863.02 | -0.0386 |
| 2026-02 | 1304 | 2,491.21 | 92.03 | 2,399.18 | 0.0240 |
| 2026-03 | 1144 | 421.85 | 87.30 | 334.56 | 0.0033 |
| 2026-04 | 1138 | 941.65 | 69.22 | 872.43 | 0.0087 |
| 2026-05 | 1067 | -3,259.18 | 91.76 | -3,350.95 | -0.0335 |
| 2026-08 | 96 | -67.25 | 11.04 | -78.29 | -0.0008 |
| 2026-09 | 668 | -858.54 | 32.22 | -890.76 | -0.0089 |

### Cohort A — Stress

| Month | Closed | Gross $ | Slip $ | Net excl fees $ | Net ROI |
|---|---:|---:|---:|---:|---:|
| 2025-05 | 176 | -7.20 | 6.05 | -13.24 | -0.0001 |
| 2025-08 | 412 | -77.00 | 10.17 | -87.17 | -0.0009 |
| 2025-09 | 890 | 1,358.72 | 38.13 | 1,320.58 | 0.0132 |
| 2025-10 | 745 | -600.26 | 25.25 | -625.51 | -0.0063 |
| 2025-11 | 795 | -557.17 | 34.18 | -591.34 | -0.0059 |
| 2025-12 | 879 | -1,460.57 | 76.12 | -1,536.69 | -0.0154 |
| 2026-01 | 1224 | -3,805.19 | 116.33 | -3,921.52 | -0.0392 |
| 2026-02 | 1304 | 2,491.21 | 186.31 | 2,304.89 | 0.0230 |
| 2026-03 | 1144 | 421.85 | 176.67 | 245.18 | 0.0025 |
| 2026-04 | 1138 | 941.65 | 140.95 | 800.70 | 0.0080 |
| 2026-05 | 1067 | -3,259.18 | 186.61 | -3,445.79 | -0.0345 |
| 2026-08 | 96 | -67.25 | 22.08 | -89.33 | -0.0009 |
| 2026-09 | 668 | -858.54 | 66.26 | -924.80 | -0.0092 |

Cohort A aggregate (Conservative, 5 min): n=13, mean=-0.4626 pp, sd=1.7212 pp, NW t=-1.1308, power=0.1140, MDE=1.4567 pp.

### Cohort B — Conservative (hindsight)

| Month | Closed | Gross $ | Slip $ | Net excl fees $ | Net ROI |
|---|---:|---:|---:|---:|---:|
| 2025-04 | 26 | -131.74 | 0.66 | -132.40 | -0.0013 |
| 2025-05 | 27 | 1.49 | 0.27 | 1.22 | 0.0000 |
| 2025-08 | 50 | -155.44 | 0.52 | -155.95 | -0.0016 |
| 2025-09 | 81 | 17.47 | 0.97 | 16.50 | 0.0002 |
| 2025-10 | 143 | -177.58 | 9.62 | -187.20 | -0.0019 |
| 2025-11 | 138 | -847.79 | 7.47 | -855.26 | -0.0086 |
| 2025-12 | 189 | -99.56 | 27.39 | -126.95 | -0.0013 |
| 2026-01 | 222 | -83.56 | 40.17 | -123.73 | -0.0012 |
| 2026-02 | 214 | 2,180.88 | 57.34 | 2,123.54 | 0.0212 |
| 2026-03 | 135 | -2,283.21 | 35.71 | -2,318.91 | -0.0232 |
| 2026-04 | 58 | -934.03 | 18.25 | -952.28 | -0.0095 |
| 2026-05 | 113 | 4,269.34 | 46.09 | 4,223.25 | 0.0422 |
| 2026-08 | 124 | -1,205.39 | 35.44 | -1,240.83 | -0.0124 |
| 2026-09 | 7 | -50.02 | 2.09 | -52.11 | -0.0005 |

### Cohort B — Stress (hindsight)

| Month | Closed | Gross $ | Slip $ | Net excl fees $ | Net ROI |
|---|---:|---:|---:|---:|---:|
| 2025-04 | 26 | -131.74 | 1.34 | -133.08 | -0.0013 |
| 2025-05 | 27 | 1.49 | 0.55 | 0.94 | 0.0000 |
| 2025-08 | 50 | -155.44 | 1.03 | -156.47 | -0.0016 |
| 2025-09 | 81 | 17.47 | 1.96 | 15.51 | 0.0002 |
| 2025-10 | 143 | -177.58 | 19.38 | -196.96 | -0.0020 |
| 2025-11 | 138 | -847.79 | 15.12 | -862.91 | -0.0086 |
| 2025-12 | 189 | -99.56 | 55.02 | -154.58 | -0.0015 |
| 2026-01 | 222 | -83.56 | 80.36 | -163.92 | -0.0016 |
| 2026-02 | 214 | 2,180.88 | 114.89 | 2,065.99 | 0.0207 |
| 2026-03 | 135 | -2,283.21 | 72.28 | -2,355.49 | -0.0236 |
| 2026-04 | 58 | -934.03 | 36.50 | -970.53 | -0.0097 |
| 2026-05 | 113 | 4,269.34 | 92.58 | 4,176.76 | 0.0418 |
| 2026-08 | 124 | -1,205.39 | 71.84 | -1,277.23 | -0.0128 |
| 2026-09 | 7 | -50.02 | 4.18 | -54.20 | -0.0005 |

Cohort B aggregate (Conservative, 5 min): n=14, mean=0.0156 pp, sd=1.5444 pp, NW t=0.0501, power=0.0309, MDE=1.2509 pp.

## Robustness cuts (5 min, Conservative)

| Cohort | Cut | Mean monthly net ROI |
|---|---|---:|
| A | drop_largest_month | -0.0018 |
| A | exclude_2026_01 | -0.0018 |
| A | exclude_2026_08 | -0.0049 |
| B | drop_largest_month | -0.0031 |
| B | exclude_2026_01 | 0.0003 |
| B | exclude_2026_08 | 0.0011 |

## Per-wallet contribution (5 min, Conservative, top 10 by absolute PnL)

| Cohort | Wallet | Net excl fees $ | Abs share |
|---|---|---:|---:|
| A | `0x2005d16a84ceefa912d4e380cd32e7ff827875ea` | 2,161.66 | 32.81% |
| A | `0x37e053beabee77acc15e641dfe8e395b2b2d024e` | -2,779.36 | 13.69% |
| A | `0xf68a281980f8c13828e84e147e3822381d6e5b1b` | -1,751.52 | 9.39% |
| A | `0x57cd939930fd119067ca9dc42b22b3e15708a0fb` | 1,290.08 | 7.22% |
| A | `0xd776f0a066fd3014ecfac89cfd414440982bffeb` | -3,893.90 | 3.80% |
| A | `0xc8b438e4a1c10643ea0ea3e59bcaadc73174f05d` | -309.68 | 3.66% |
| A | `0xdbb9b3616f733e19278d1ca6f3207a8344b5ed8d` | 129.00 | 3.49% |
| A | `0x18670d5a83b7b38d509398067c095d4c321992ca` | -259.92 | 2.88% |
| A | `0xf5198df69e13937a40d1c76d6f72d9aa067d906b` | -235.75 | 2.63% |
| A | `0x160bf4f27cdaaaed1408ccd1558ab30c210d4296` | 82.98 | 2.14% |
| B | `0x37e053beabee77acc15e641dfe8e395b2b2d024e` | -2,785.53 | 33.53% |
| B | `0x2c335066fe58fe9237c3d3dc7b275c2a034a0563` | 1,236.53 | 31.72% |
| B | `0xdc876e6873772d38716fda7f2452a78d426d7ab6` | 4,571.60 | 25.94% |
| B | `0x8b3234f9027f4e994e949df4b48b90ab79015950` | -2,748.67 | 8.38% |
| B | `0x71cd52a9bf9121cf8376ba13999468f5d659912d` | -55.06 | 0.44% |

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
