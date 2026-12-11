# Copy-trade price-band / 0–30 second study (2026-12-04)

## Re-run 2026-12-11 (code 0cbd4c6)

Audit context: `docs/COPY_TRADE_AUDIT_2026-12-10.md` (fix status, batch 2).

Method: the same runner (`scripts/copy_trade_price_band.py`) and the same tape, membership and panel inputs, factor data version `sha256:73c737dd…`, on code 0cbd4c6. Artifacts are under `var/rerun_1211/price_band/`: `copy_trade_price_band.json` (sha256 `0d2f5fb932da7497…`) and `copy_trade_price_band_note.md`.

| Figure | Published | Re-run 2026-12-11 |
|---|---:|---|
| Cohort A, 0s, rolling 1m net excl fees $ (Summary) | -9,203.88 | -7,902.50 (`cohorts/A/selection[1]/net_pnl_excl_fees_usd`) |
| Cohort B, 0s, best fixed band net excl fees $ (Summary) | 1,967.84 | 2,146.99 (`cohorts/B/fixed[10]/net_pnl_excl_fees_usd`, band 0.0100) |
| Other Summary rows and Fixed-band rows | not stated (not re-run) | not available (not located by key path) |

A heuristic screen (F3-compare §2) finds 197 of 572 table figures absent from the re-run artifact (34 %); this is not a per-figure verdict.

Superseded statements (original body): none listed. The re-run values for the Summary and Fragility statements were not located by key path, so no statement is confirmed as superseded.

Partial exits with unknown settlement: 0 (USD 0.00)

> Figures below are the original publication; where the table above differs, the re-run supersedes them.

> **Research variant, not a verdict.** Not a profitability, significance, effectiveness or tradeability claim. Fees are **not available** in the tape and are never assumed zero; every net figure is `net_excl_fees`. Cohort B is a hindsight set, not a selector.

- Canonical preregistration hash: `sha256:e071f0cfed9fb12de345f958fc6b01d29c025947632b39433e7c14aeea656bc4`
- Preregistration: `docs/copy_trade_price_band_preregistration_2026-12-04.json`
- This is a separate study from the v2 feasibility registration; v2 is not edited.

## Design

- Delays: `0s`, `1s`, `5s`, `10s`, `15s`, `20s`, `30s`.
- Price bands: `none`, `0.0025`, `0.0050`, `0.0100`, `0.0200`, `0.0500`, `0.1000`.
- A print is eligible only when `abs(print_price - reference_price) <= band`. Entry reference is the copied wallet's BUY fill; exit reference is its SELL fill. Out-of-band prints are skipped, not consumed.
- Selection uses Conservative net. `rolling_1m` picks the prior month's best band; `expanding` uses all prior months; `full_sample` is the in-sample upper bound over the whole sample.
- At least 10 closed trades are required to select a band; otherwise the fallback is no filter.
- The tape timestamp is whole seconds, so the 0 s and 1 s buckets are identical.

## Summary — Conservative

| Cohort | Delay | Rolling 1m net | Expanding net | Full-sample net | Best fixed band | Fixed net |
|---|---|---:|---:|---:|---|---:|
| A | 0s | -9203.88 | -7526.50 | -5146.06 | 0.1000 | -5146.06 |
| A | 1s | -9203.88 | -7526.50 | -5146.06 | 0.1000 | -5146.06 |
| A | 5s | -10079.23 | -10107.01 | -8683.01 | 0.1000 | -8683.01 |
| A | 10s | -10498.14 | -11534.92 | -9631.55 | 0.0050 | -9631.55 |
| A | 15s | -7359.43 | -6856.09 | -6481.40 | 0.0025 | -6481.40 |
| A | 20s | -7710.01 | -6668.85 | -5243.83 | 0.0025 | -5243.83 |
| A | 30s | -7455.00 | -7424.73 | -6547.22 | 0.0025 | -6547.22 |
| B | 0s | -1092.64 | -2178.25 | 1967.84 | 0.0100 | 1967.84 |
| B | 1s | -1092.64 | -2178.25 | 1967.84 | 0.0100 | 1967.84 |
| B | 5s | -2604.54 | -1458.93 | 1158.72 | 0.0100 | 1158.72 |
| B | 10s | -4438.35 | -3859.63 | -2125.20 | 0.0100 | -2125.20 |
| B | 15s | -3921.47 | -3037.61 | -1150.86 | 0.0100 | -1150.86 |
| B | 20s | -2312.93 | -1999.43 | 120.14 | 0.0100 | 120.14 |
| B | 30s | 1880.49 | 2303.18 | 3564.91 | 0.0100 | 3564.91 |

Each row uses that delay's own selection. The fixed-band column is the best fixed band at that delay, not a selection rule.

## Fragility

- Cohort A is negative under every rolling, expanding and full-sample result at every delay. The band does not rescue the consistency cohort.
- Cohort B's rolling result is positive only at 30 s; every delay from 0 s to 20 s is negative. The full-sample positive is in-sample.
- Cohort B 30 s rolling net is carried by `2026-05` (+$7,560.37), which is larger than the total net.

## Fixed-band sensitivity at 30 s — Conservative

| Cohort | Band | Filled | Net excl fees | ROI | Cost bps | Max DD |
|---|---|---:|---:|---:|---:|---:|
| A | none | 10,911 | -9,099.46 | -0.0910 | 26.4673 | 11,206.92 |
| A | 0.0025 | 9,149 | -6,547.22 | -0.0655 | 24.5323 | 8,785.45 |
| A | 0.0050 | 9,168 | -6,671.98 | -0.0667 | 24.6197 | 8,904.35 |
| A | 0.0100 | 9,365 | -7,221.88 | -0.0722 | 24.8343 | 9,317.56 |
| A | 0.0200 | 9,920 | -9,409.97 | -0.0941 | 25.5803 | 11,104.13 |
| A | 0.0500 | 10,386 | -10,967.88 | -0.1097 | 25.9496 | 12,774.01 |
| A | 0.1000 | 10,630 | -8,504.12 | -0.0850 | 26.1757 | 10,391.82 |
| B | none | 1,587 | 1,563.76 | 0.0156 | 25.5367 | 6,297.05 |
| B | 0.0025 | 1,354 | 1,622.66 | 0.0162 | 25.2942 | 5,258.70 |
| B | 0.0050 | 1,354 | 1,622.63 | 0.0162 | 25.2942 | 5,258.73 |
| B | 0.0100 | 1,380 | 3,564.91 | 0.0356 | 25.4014 | 5,345.07 |
| B | 0.0200 | 1,470 | 1,794.66 | 0.0179 | 25.8272 | 6,633.99 |
| B | 0.0500 | 1,509 | 1,549.43 | 0.0155 | 25.6304 | 6,330.86 |
| B | 0.1000 | 1,528 | 1,510.24 | 0.0151 | 25.5630 | 6,322.56 |

## Selected-band counts — rolling 1m at 30 s

| Cohort | Profile | Band | Months selected |
|---|---|---|---:|
| A | Conservative | 0.0025 | 2 |
| A | Conservative | 0.0050 | 5 |
| A | Conservative | 0.0100 | 1 |
| A | Conservative | 0.0200 | 1 |
| A | Conservative | none | 4 |
| A | Stress | 0.0025 | 2 |
| A | Stress | 0.0050 | 5 |
| A | Stress | 0.0100 | 1 |
| A | Stress | 0.0200 | 1 |
| A | Stress | none | 4 |
| B | Conservative | 0.0050 | 2 |
| B | Conservative | 0.0100 | 2 |
| B | Conservative | 0.0200 | 3 |
| B | Conservative | 0.0500 | 1 |
| B | Conservative | 0.1000 | 1 |
| B | Conservative | none | 5 |
| B | Stress | 0.0050 | 2 |
| B | Stress | 0.0100 | 2 |
| B | Stress | 0.0200 | 3 |
| B | Stress | 0.0500 | 1 |
| B | Stress | 0.1000 | 1 |
| B | Stress | none | 5 |

## Monthly path — rolling 1m at 30 s

### Cohort A — Conservative

| Month | Closed | Gross | Slip | Net excl fees | ROI |
|---|---:|---:|---:|---:|---:|
| 2025-05 | 184 | 128.66 | 3.25 | 125.41 | 0.0013 |
| 2025-08 | 438 | -77.99 | 5.09 | -83.07 | -0.0008 |
| 2025-09 | 646 | 1,249.63 | 12.58 | 1,237.05 | 0.0124 |
| 2025-10 | 776 | -653.87 | 11.96 | -665.83 | -0.0067 |
| 2025-11 | 617 | -214.37 | 10.48 | -224.85 | -0.0022 |
| 2025-12 | 803 | -416.22 | 43.51 | -459.72 | -0.0046 |
| 2026-01 | 1092 | -1,635.01 | 47.09 | -1,682.11 | -0.0168 |
| 2026-02 | 1177 | 411.31 | 72.30 | 339.00 | 0.0034 |
| 2026-03 | 1110 | -208.77 | 68.79 | -277.56 | -0.0028 |
| 2026-04 | 1087 | 1,194.06 | 53.29 | 1,140.77 | 0.0114 |
| 2026-05 | 1016 | -5,757.87 | 67.53 | -5,825.40 | -0.0583 |
| 2026-08 | 99 | -99.11 | 11.46 | -110.58 | -0.0011 |
| 2026-09 | 624 | -943.76 | 24.36 | -968.11 | -0.0097 |

### Cohort A — Stress

| Month | Closed | Gross | Slip | Net excl fees | ROI |
|---|---:|---:|---:|---:|---:|
| 2025-05 | 184 | 128.66 | 6.68 | 121.98 | 0.0012 |
| 2025-08 | 438 | -77.99 | 10.60 | -88.58 | -0.0009 |
| 2025-09 | 646 | 1,249.63 | 25.84 | 1,223.78 | 0.0122 |
| 2025-10 | 776 | -653.87 | 24.77 | -678.63 | -0.0068 |
| 2025-11 | 617 | -214.37 | 21.43 | -235.80 | -0.0024 |
| 2025-12 | 803 | -416.22 | 87.91 | -504.13 | -0.0050 |
| 2026-01 | 1092 | -1,635.01 | 94.58 | -1,729.59 | -0.0173 |
| 2026-02 | 1177 | 411.31 | 145.75 | 265.56 | 0.0027 |
| 2026-03 | 1110 | -208.77 | 138.71 | -347.48 | -0.0035 |
| 2026-04 | 1087 | 1,194.06 | 108.42 | 1,085.64 | 0.0109 |
| 2026-05 | 1016 | -5,757.87 | 136.25 | -5,894.12 | -0.0589 |
| 2026-08 | 99 | -99.11 | 22.93 | -122.04 | -0.0012 |
| 2026-09 | 624 | -943.76 | 50.08 | -993.84 | -0.0099 |

### Cohort B — Conservative (hindsight)

| Month | Closed | Gross | Slip | Net excl fees | ROI |
|---|---:|---:|---:|---:|---:|
| 2025-04 | 27 | -127.03 | 0.78 | -127.81 | -0.0013 |
| 2025-05 | 16 | 26.80 | 0.13 | 26.67 | 0.0003 |
| 2025-08 | 52 | -161.21 | 0.63 | -161.85 | -0.0016 |
| 2025-09 | 72 | 4.33 | 0.82 | 3.51 | 0.0000 |
| 2025-10 | 113 | -688.13 | 10.05 | -698.17 | -0.0070 |
| 2025-11 | 145 | -1,279.45 | 9.55 | -1,289.00 | -0.0129 |
| 2025-12 | 185 | 170.17 | 29.11 | 141.06 | 0.0014 |
| 2026-01 | 217 | -227.43 | 34.03 | -261.46 | -0.0026 |
| 2026-02 | 210 | 966.15 | 52.24 | 913.90 | 0.0091 |
| 2026-03 | 130 | -1,835.96 | 27.46 | -1,863.42 | -0.0186 |
| 2026-04 | 57 | 269.23 | 9.04 | 260.19 | 0.0026 |
| 2026-05 | 112 | 7,604.46 | 44.09 | 7,560.37 | 0.0756 |
| 2026-08 | 125 | -2,536.95 | 35.40 | -2,572.35 | -0.0257 |
| 2026-09 | 7 | -50.66 | 0.47 | -51.13 | -0.0005 |

### Cohort B — Stress (hindsight)

| Month | Closed | Gross | Slip | Net excl fees | ROI |
|---|---:|---:|---:|---:|---:|
| 2025-04 | 27 | -127.03 | 1.60 | -128.63 | -0.0013 |
| 2025-05 | 16 | 26.80 | 0.26 | 26.54 | 0.0003 |
| 2025-08 | 52 | -161.21 | 1.27 | -162.48 | -0.0016 |
| 2025-09 | 72 | 4.33 | 1.65 | 2.68 | 0.0000 |
| 2025-10 | 113 | -688.13 | 19.95 | -708.08 | -0.0071 |
| 2025-11 | 145 | -1,279.45 | 19.27 | -1,298.73 | -0.0130 |
| 2025-12 | 185 | 170.17 | 58.34 | 111.82 | 0.0011 |
| 2026-01 | 217 | -227.43 | 68.07 | -295.50 | -0.0030 |
| 2026-02 | 210 | 966.15 | 104.70 | 861.45 | 0.0086 |
| 2026-03 | 130 | -1,835.96 | 55.33 | -1,891.29 | -0.0189 |
| 2026-04 | 57 | 269.23 | 18.28 | 250.95 | 0.0025 |
| 2026-05 | 112 | 7,604.46 | 88.80 | 7,515.67 | 0.0752 |
| 2026-08 | 125 | -2,536.95 | 72.38 | -2,609.33 | -0.0261 |
| 2026-09 | 7 | -50.66 | 0.95 | -51.61 | -0.0005 |

## Per-wallet contribution — rolling 1m, Conservative

| Cohort | Wallet | Net excl fees | Abs share |
|---|---|---:|---:|
| A | `0x2005d16a84ceefa912d4e380cd32e7ff827875ea` | 218.78 | 33.47% |
| A | `0x37e053beabee77acc15e641dfe8e395b2b2d024e` | -1,229.15 | 12.90% |
| A | `0xf68a281980f8c13828e84e147e3822381d6e5b1b` | -1,529.11 | 9.57% |
| A | `0x57cd939930fd119067ca9dc42b22b3e15708a0fb` | -1,421.19 | 8.45% |
| A | `0xc8b438e4a1c10643ea0ea3e59bcaadc73174f05d` | -20.45 | 4.37% |
| A | `0xdbb9b3616f733e19278d1ca6f3207a8344b5ed8d` | 239.13 | 3.48% |
| A | `0xd776f0a066fd3014ecfac89cfd414440982bffeb` | -3,673.77 | 3.37% |
| A | `0x18670d5a83b7b38d509398067c095d4c321992ca` | -103.93 | 2.85% |
| A | `0x160bf4f27cdaaaed1408ccd1558ab30c210d4296` | -37.32 | 2.40% |
| A | `0xf5198df69e13937a40d1c76d6f72d9aa067d906b` | -508.68 | 2.39% |
| B | `0x37e053beabee77acc15e641dfe8e395b2b2d024e` | -797.37 | 36.71% |
| B | `0x2c335066fe58fe9237c3d3dc7b275c2a034a0563` | 1,588.92 | 32.39% |
| B | `0xdc876e6873772d38716fda7f2452a78d426d7ab6` | 2,787.91 | 23.61% |
| B | `0x8b3234f9027f4e994e949df4b48b90ab79015950` | -1,692.82 | 6.93% |
| B | `0x71cd52a9bf9121cf8376ba13999468f5d659912d` | -6.14 | 0.36% |

## What this does not say

- It does not say either cohort is profitable, significant, effective, working or tradeable.
- `full_sample` is an in-sample upper bound; it is not a selector that was available in real time.
- Cohort B was selected using full-period forward PnL. It is a descriptive probe, not a selector.
- Fees are unavailable; net figures exclude fees. The 0 s cut still pays the next observed print, not the copied wallet's own price.
- A price band is not a live limit order; it only skips observed prints outside the band and can leave the signal unfilled.

## Reproduce

```bash
uv run python scripts/copy_trade_price_band.py
```
