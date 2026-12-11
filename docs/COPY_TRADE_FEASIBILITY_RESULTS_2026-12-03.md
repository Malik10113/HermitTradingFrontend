# Copy-trade feasibility — consistency cohort and hindsight top five (2026-12-03)

## Re-run 2026-12-11 (code 0cbd4c6)

Audit context: `docs/COPY_TRADE_AUDIT_2026-12-10.md` (fix status, batch 2).

Method: the same runner (`scripts/copy_trade_feasibility.py`) and the same tape, membership and panel inputs, factor data version `sha256:73c737dd…`, on code 0cbd4c6. Artifacts are under `var/rerun_1211/feasibility/`: `copy_trade_feasibility.json` (sha256 `7cecb4f22c89f503…`) and `copy_trade_feasibility_note.md`.

| Figure | Published | Re-run 2026-12-11 |
|---|---:|---:|
| Cohort A, 0s, Frictionless, net excl fees $ | -5,661.22 | -4,325.82 |
| Cohort A, 5min, Frictionless, net excl fees $ | -5,632.78 | -2,746.81 |
| Cohort B, 5min, Frictionless, net excl fees $ | 141.45 | -1,111.82 |
| Cohort B, 5min, Conservative, net excl fees $ | -126.61 | -1,419.40 |

Only these four headline cells were located by key path in the re-run. Other headline cells are not available.

Superseded statements (original body):

- `## Headline — 5-minute delay and next bar`, Cohort B table, row `5min | Frictionless`: net excl fees $ 141.45. Re-run: -1,111.82 (sign change).
- `## Headline — 5-minute delay and next bar`, Cohort B table, row `5min | Conservative`, and `## Delay ladder — Conservative`, Cohort B `5min`: -126.61. Re-run: -1,419.40.
- `## Headline — 5-minute delay and next bar`, Cohort A table, row `5min | Frictionless`: -5,632.78. Re-run: -2,746.81.
- `## Headline — 5-minute delay and next bar`, Cohort A table, row `0s | Frictionless`: -5,661.22. Re-run: -4,325.82.

Partial exits with unknown settlement: 0 (USD 0.00)

> Figures below are the original publication; where the table above differs, the re-run supersedes them.

> **Feasibility scoping result, not a verdict.** Nothing here is a profitability, significance, effectiveness or tradeability claim. Fees are **not available** in the tape and are never assumed zero; every net figure is `net_excl_fees`.

- Canonical preregistration hash: `sha256:f748187a3d97d6d6f50ea26caf667b4e0adc92e0803268be4da151c3235a4808`
- Preregistration: `docs/copy_trade_feasibility_preregistration_v2_2026-12-03.json`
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

## Data diagnostics

- Unusable BUY prints dropped: 10,698
- Unusable copied-wallet SELL legs dropped: 162
- Unusable means a price outside `(0, 1)`, a zero notional, or a token outside `{YES, NO}`. A dropped fill is never a zero-price fill.

## What was simulated

- **Cohort A** — the frozen Experiment C `consistency_primary` top-20 per decision month, copied only inside that month's forward window (7-day delay, Experiment C gap overrides).
- **Cohort B** — the five fixed wallets from the prior forward-PnL clustering analysis, 2025-04-01 … 2026-09-01. **Hindsight set, not a tradeable selector.**
- Signals are BUY fills. One copy position per `(wallet, market, token)`; later buys are skipped. A copied SELL closes the position; a sell with no copy position is a missed close, never a short.
- Delay ladder: 0 s (upper bound only), 30 s, 5 min, 1 h, next 1-minute bar open. The gate uses 5 min.
- Copy target = min($1,000, 5% × signal notional), reduced by remaining token/market/total caps and cash. Prints are walked up to 10 fills inside a 60-minute window.
- Fees: **not available** (the tape has no fee/rebate column). Book has no L2 coverage and resolves to Conservative with `reason: no_book_coverage`; every Book row carries `effective_profile=Conservative`, `fallback_reason=no_book_coverage` and `fallback_rate=1.0`.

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
| Filled | 10,636 |
| Missed (no print in window) | 1,579 |
| Skipped: duplicate position | 261,442 |
| Skipped: token cap | 0 |
| Skipped: market cap | 0 |
| Skipped: total exposure cap | 0 |
| Skipped: cash | 0 |
| Skipped: max concurrent positions | 10,888 |
| Skipped: copy target below $0.01 | 393 |
| Missed closes (sell in a signalled token with no position) | 2,079 |
| Unresolved / unpriced | 101 |
| Capacity-capped fills | 337 |

- Drop-largest-month mean monthly net ROI: `-0.0019`.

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
| Missed closes (sell in a signalled token with no position) | 53 |
| Unresolved / unpriced | 32 |
| Capacity-capped fills | 137 |

- Drop-largest-month mean monthly net ROI: `-0.0028`.

## Headline — 5-minute delay and next bar

### Cohort A

| Delay | Profile | Signals | Filled | Missed | Capacity-capped | Gross $ | Slip $ | Net excl fees $ | Net ROI | Cost bps | Max DD $ |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 0s | Frictionless | 284,938 | 10,954 | 974 | 3.16% | -5,661.22 | 0.00 | -5,661.22 | -0.0566 | 0.0000 | 7,906.99 |
| 0s | Optimistic | 284,938 | 10,954 | 974 | 3.16% | -5,661.22 | 0.00 | -5,661.22 | -0.0566 | 0.0000 | 7,906.99 |
| 0s | Conservative | 284,938 | 10,954 | 974 | 3.16% | -5,661.22 | 470.83 | -6,132.05 | -0.0613 | 25.9923 | 8,348.46 |
| 0s | Stress | 284,938 | 10,954 | 974 | 3.16% | -5,661.22 | 954.49 | -6,615.71 | -0.0662 | 52.5839 | 8,800.84 |
| 0s | Book | 284,938 | 10,954 | 974 | 3.16% | -5,661.22 | 470.83 | -6,132.05 | -0.0613 | 25.9923 | 8,348.46 |
| 5min | Frictionless | 284,938 | 10,636 | 1,579 | 3.17% | -5,632.78 | 0.00 | -5,632.78 | -0.0563 | 0.0000 | 7,477.74 |
| 5min | Optimistic | 284,938 | 10,636 | 1,579 | 3.17% | -5,632.78 | 0.00 | -5,632.78 | -0.0563 | 0.0000 | 7,477.74 |
| 5min | Conservative | 284,938 | 10,636 | 1,579 | 3.17% | -5,632.78 | 518.22 | -6,151.00 | -0.0615 | 26.3581 | 7,916.52 |
| 5min | Stress | 284,938 | 10,636 | 1,579 | 3.17% | -5,632.78 | 1,052.80 | -6,685.58 | -0.0669 | 53.4350 | 8,416.05 |
| 5min | Book | 284,938 | 10,636 | 1,579 | 3.17% | -5,632.78 | 518.22 | -6,151.00 | -0.0615 | 26.3581 | 7,916.52 |
| next_bar | Frictionless | 284,938 | 10,915 | 1,164 | 3.12% | -11,333.50 | 0.00 | -11,333.50 | -0.1133 | 0.0000 | 13,042.42 |
| next_bar | Optimistic | 284,938 | 10,915 | 1,164 | 3.12% | -11,333.50 | 0.00 | -11,333.50 | -0.1133 | 0.0000 | 13,042.42 |
| next_bar | Conservative | 284,938 | 10,915 | 1,164 | 3.12% | -11,333.50 | 513.72 | -11,847.22 | -0.1185 | 26.6647 | 13,527.72 |
| next_bar | Stress | 284,938 | 10,915 | 1,164 | 3.12% | -11,333.50 | 1,040.93 | -12,374.43 | -0.1237 | 53.9165 | 14,024.55 |
| next_bar | Book | 284,938 | 10,915 | 1,164 | 3.12% | -11,333.50 | 513.72 | -11,847.22 | -0.1185 | 26.6647 | 13,527.72 |

### Cohort B — hindsight set, not a tradeable selector

| Delay | Profile | Signals | Filled | Missed | Capacity-capped | Gross $ | Slip $ | Net excl fees $ | Net ROI | Cost bps | Max DD $ |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 0s | Frictionless | 60,177 | 1,595 | 215 | 9.66% | 866.18 | 0.00 | 866.18 | 0.0087 | 0.0000 | 6,226.05 |
| 0s | Optimistic | 60,177 | 1,595 | 215 | 9.66% | 866.18 | 0.00 | 866.18 | 0.0087 | 0.0000 | 6,226.05 |
| 0s | Conservative | 60,177 | 1,595 | 215 | 9.66% | 866.18 | 247.13 | 619.04 | 0.0062 | 25.3766 | 6,301.35 |
| 0s | Stress | 60,177 | 1,595 | 215 | 9.66% | 866.18 | 497.36 | 368.82 | 0.0037 | 50.9609 | 6,376.70 |
| 0s | Book | 60,177 | 1,595 | 215 | 9.66% | 866.18 | 247.13 | 619.04 | 0.0062 | 25.3766 | 6,301.35 |
| 5min | Frictionless | 60,177 | 1,558 | 357 | 8.79% | 141.45 | 0.00 | 141.45 | 0.0014 | 0.0000 | 5,364.96 |
| 5min | Optimistic | 60,177 | 1,558 | 357 | 8.79% | 141.45 | 0.00 | 141.45 | 0.0014 | 0.0000 | 5,364.96 |
| 5min | Conservative | 60,177 | 1,558 | 357 | 8.79% | 141.45 | 268.06 | -126.61 | -0.0013 | 24.6515 | 5,442.37 |
| 5min | Stress | 60,177 | 1,558 | 357 | 8.79% | 141.45 | 539.11 | -397.66 | -0.0040 | 49.4727 | 5,520.86 |
| 5min | Book | 60,177 | 1,558 | 357 | 8.79% | 141.45 | 268.06 | -126.61 | -0.0013 | 24.6515 | 5,442.37 |
| next_bar | Frictionless | 60,177 | 1,590 | 303 | 8.80% | -2,883.29 | 0.00 | -2,883.29 | -0.0288 | 0.0000 | 6,637.41 |
| next_bar | Optimistic | 60,177 | 1,590 | 303 | 8.80% | -2,883.29 | 0.00 | -2,883.29 | -0.0288 | 0.0000 | 6,637.41 |
| next_bar | Conservative | 60,177 | 1,590 | 303 | 8.80% | -2,883.29 | 262.71 | -3,146.00 | -0.0315 | 25.4186 | 6,711.91 |
| next_bar | Stress | 60,177 | 1,590 | 303 | 8.80% | -2,883.29 | 528.65 | -3,411.94 | -0.0341 | 51.0397 | 6,786.51 |
| next_bar | Book | 60,177 | 1,590 | 303 | 8.80% | -2,883.29 | 262.71 | -3,146.00 | -0.0315 | 25.4186 | 6,711.91 |

## Delay ladder — Conservative

| Cohort | Delay | Filled | Net excl fees $ | Net ROI | Capacity-capped | Mean delay move bps |
|---|---|---:|---:|---:|---:|---:|
| A | 0s | 10,954 | -6,132.05 | -0.0613 | 3.16% | 1,696.6788 |
| A | 30s | 10,911 | -9,099.46 | -0.0910 | 3.10% | 2,082.6137 |
| A | 5min | 10,636 | -6,151.00 | -0.0615 | 3.17% | 2,308.3223 |
| A | 1h | 9,264 | 1,428.02 | 0.0143 | 5.41% | 2,976.1830 |
| A | next_bar | 10,915 | -11,847.22 | -0.1185 | 3.12% | 2,036.6803 |
| B | 0s | 1,595 | 619.04 | 0.0062 | 9.66% | 7,500.5452 |
| B | 30s | 1,587 | 1,563.76 | 0.0156 | 9.01% | 8,325.9943 |
| B | 5min | 1,558 | -126.61 | -0.0013 | 8.79% | 9,339.3644 |
| B | 1h | 1,388 | 980.72 | 0.0098 | 14.91% | 9,238.5836 |
| B | next_bar | 1,590 | -3,146.00 | -0.0315 | 8.80% | 7,980.8702 |

## Monthly path — 5-minute delay

### Cohort A — Conservative

| Month | Closed | Gross $ | Slip $ | Net excl fees $ | Net ROI |
|---|---:|---:|---:|---:|---:|
| 2025-05 | 176 | -7.20 | 2.96 | -10.15 | -0.0001 |
| 2025-08 | 412 | -77.00 | 4.90 | -81.90 | -0.0008 |
| 2025-09 | 895 | 1,379.20 | 18.69 | 1,360.51 | 0.0136 |
| 2025-10 | 743 | -583.49 | 12.17 | -595.66 | -0.0060 |
| 2025-11 | 795 | -555.17 | 16.74 | -571.91 | -0.0057 |
| 2025-12 | 877 | -1,448.10 | 37.18 | -1,485.28 | -0.0149 |
| 2026-01 | 1220 | -3,851.11 | 56.54 | -3,907.65 | -0.0391 |
| 2026-02 | 1306 | 2,985.13 | 91.29 | 2,893.84 | 0.0289 |
| 2026-03 | 1141 | 564.99 | 80.52 | 484.46 | 0.0048 |
| 2026-04 | 1138 | 675.02 | 66.90 | 608.12 | 0.0061 |
| 2026-05 | 1068 | -3,767.67 | 87.56 | -3,855.23 | -0.0386 |
| 2026-08 | 96 | -60.55 | 10.98 | -71.53 | -0.0007 |
| 2026-09 | 668 | -886.83 | 31.81 | -918.64 | -0.0092 |

### Cohort A — Stress

| Month | Closed | Gross $ | Slip $ | Net excl fees $ | Net ROI |
|---|---:|---:|---:|---:|---:|
| 2025-05 | 176 | -7.20 | 6.05 | -13.24 | -0.0001 |
| 2025-08 | 412 | -77.00 | 10.17 | -87.17 | -0.0009 |
| 2025-09 | 895 | 1,379.20 | 38.57 | 1,340.63 | 0.0134 |
| 2025-10 | 743 | -583.49 | 25.14 | -608.63 | -0.0061 |
| 2025-11 | 795 | -555.17 | 34.20 | -589.37 | -0.0059 |
| 2025-12 | 877 | -1,448.10 | 75.12 | -1,523.21 | -0.0152 |
| 2026-01 | 1220 | -3,851.11 | 113.91 | -3,965.02 | -0.0396 |
| 2026-02 | 1306 | 2,985.13 | 184.83 | 2,800.30 | 0.0280 |
| 2026-03 | 1141 | 564.99 | 163.11 | 401.88 | 0.0040 |
| 2026-04 | 1138 | 675.02 | 136.13 | 538.89 | 0.0054 |
| 2026-05 | 1068 | -3,767.67 | 178.19 | -3,945.86 | -0.0395 |
| 2026-08 | 96 | -60.55 | 21.95 | -82.50 | -0.0008 |
| 2026-09 | 668 | -886.83 | 65.44 | -952.27 | -0.0095 |

Cohort A aggregate (Conservative, 5 min): n=13, mean=-0.4732 pp, sd=1.8663 pp, NW t=-1.0618, power=0.1040, MDE=1.5794 pp.

### Cohort B — Conservative (hindsight)

| Month | Closed | Gross $ | Slip $ | Net excl fees $ | Net ROI |
|---|---:|---:|---:|---:|---:|
| 2025-04 | 26 | -131.74 | 0.66 | -132.40 | -0.0013 |
| 2025-05 | 27 | 1.49 | 0.27 | 1.22 | 0.0000 |
| 2025-08 | 50 | -155.44 | 0.52 | -155.95 | -0.0016 |
| 2025-09 | 81 | 17.47 | 0.97 | 16.50 | 0.0002 |
| 2025-10 | 143 | -172.48 | 9.61 | -182.09 | -0.0018 |
| 2025-11 | 138 | -847.87 | 7.41 | -855.28 | -0.0086 |
| 2025-12 | 189 | -125.25 | 27.01 | -152.26 | -0.0015 |
| 2026-01 | 222 | 120.83 | 39.07 | 81.76 | 0.0008 |
| 2026-02 | 215 | 3,205.26 | 55.20 | 3,150.06 | 0.0315 |
| 2026-03 | 135 | -2,098.97 | 34.59 | -2,133.56 | -0.0213 |
| 2026-04 | 57 | -974.30 | 16.40 | -990.70 | -0.0099 |
| 2026-05 | 113 | 3,609.27 | 44.22 | 3,565.05 | 0.0357 |
| 2026-08 | 123 | -2,256.80 | 30.05 | -2,286.85 | -0.0229 |
| 2026-09 | 7 | -50.02 | 2.09 | -52.11 | -0.0005 |

### Cohort B — Stress (hindsight)

| Month | Closed | Gross $ | Slip $ | Net excl fees $ | Net ROI |
|---|---:|---:|---:|---:|---:|
| 2025-04 | 26 | -131.74 | 1.34 | -133.08 | -0.0013 |
| 2025-05 | 27 | 1.49 | 0.55 | 0.94 | 0.0000 |
| 2025-08 | 50 | -155.44 | 1.03 | -156.47 | -0.0016 |
| 2025-09 | 81 | 17.47 | 1.96 | 15.51 | 0.0002 |
| 2025-10 | 143 | -172.48 | 19.36 | -191.84 | -0.0019 |
| 2025-11 | 138 | -847.87 | 14.99 | -862.86 | -0.0086 |
| 2025-12 | 189 | -125.25 | 54.25 | -179.50 | -0.0018 |
| 2026-01 | 222 | 120.83 | 78.15 | 42.68 | 0.0004 |
| 2026-02 | 215 | 3,205.26 | 110.59 | 3,094.66 | 0.0309 |
| 2026-03 | 135 | -2,098.97 | 70.05 | -2,169.02 | -0.0217 |
| 2026-04 | 57 | -974.30 | 32.81 | -1,007.10 | -0.0101 |
| 2026-05 | 113 | 3,609.27 | 88.79 | 3,520.48 | 0.0352 |
| 2026-08 | 123 | -2,256.80 | 61.05 | -2,317.86 | -0.0232 |
| 2026-09 | 7 | -50.02 | 4.18 | -54.20 | -0.0005 |

Cohort B aggregate (Conservative, 5 min): n=14, mean=-0.0090 pp, sd=1.6228 pp, NW t=-0.0294, power=0.0308, MDE=1.3143 pp.

## Robustness cuts (5 min, Conservative)

| Cohort | Cut | Mean monthly net ROI |
|---|---|---:|
| A | drop_largest_month | -0.0019 |
| A | exclude_2026_01 | -0.0019 |
| A | exclude_2026_08 | -0.0051 |
| B | drop_largest_month | -0.0028 |
| B | exclude_2026_01 | -0.0002 |
| B | exclude_2026_08 | 0.0017 |

## Per-wallet contribution (5 min, Conservative, top 10 by absolute PnL)

| Cohort | Wallet | Net excl fees $ | Abs share |
|---|---|---:|---:|
| A | `0x2005d16a84ceefa912d4e380cd32e7ff827875ea` | 2,661.93 | 32.82% |
| A | `0x37e053beabee77acc15e641dfe8e395b2b2d024e` | -2,940.15 | 13.44% |
| A | `0xf68a281980f8c13828e84e147e3822381d6e5b1b` | -1,530.75 | 9.63% |
| A | `0x57cd939930fd119067ca9dc42b22b3e15708a0fb` | 814.07 | 6.93% |
| A | `0xc8b438e4a1c10643ea0ea3e59bcaadc73174f05d` | -301.19 | 3.72% |
| A | `0xd776f0a066fd3014ecfac89cfd414440982bffeb` | -4,125.22 | 3.65% |
| A | `0xdbb9b3616f733e19278d1ca6f3207a8344b5ed8d` | 130.14 | 3.56% |
| A | `0x18670d5a83b7b38d509398067c095d4c321992ca` | -284.01 | 2.92% |
| A | `0xf5198df69e13937a40d1c76d6f72d9aa067d906b` | -317.68 | 2.60% |
| A | `0x160bf4f27cdaaaed1408ccd1558ab30c210d4296` | 89.75 | 2.16% |
| B | `0x37e053beabee77acc15e641dfe8e395b2b2d024e` | -4,158.93 | 33.00% |
| B | `0x2c335066fe58fe9237c3d3dc7b275c2a034a0563` | 1,605.25 | 31.84% |
| B | `0xdc876e6873772d38716fda7f2452a78d426d7ab6` | 5,306.26 | 26.04% |
| B | `0x8b3234f9027f4e994e949df4b48b90ab79015950` | -2,824.13 | 8.67% |
| B | `0x71cd52a9bf9121cf8376ba13999468f5d659912d` | -55.06 | 0.46% |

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
