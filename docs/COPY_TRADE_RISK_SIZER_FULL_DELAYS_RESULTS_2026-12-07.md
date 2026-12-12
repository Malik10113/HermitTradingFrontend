# Full-delay two-stage risk sizer — results (2026-12-07)

> **Re-measured 2026-12-12 under the v2 registration:** the figures differ from the sections below. See [Re-measured 2026-12-12 (v2 registration)](#re-measured-2026-12-12-v2-registration) at the end of this document. The sections above are the 2026-12-07 record.

> Historical simulation output. **Not evidence of profitability** and not a
> trading recommendation. No order was placed, no venue credential was used and
> no fund moved. Fees are unavailable; every figure is before fees.

Registration:
`docs/copy_trade_risk_sizer_full_delays_preregistration_2026-12-07.json`,
canonical SHA-256
`sha256:296c362820754c81b46d85c94fa6cc15afb64ecc10dbb7d20e74f8b82ff3d6a5`.
Artifact: `var/factors/copy_trade_risk_sizer_full_delays.json` (SHA-256
`fd70a82c04ea210a409e43d2346e167fba62e46fc3e521b4713108c00ff7c2fb`);
note: `var/factors/copy_trade_risk_sizer_full_delays_note.md` (SHA-256
`e7d233a917850495f14c7f3944384d2af5a6b9fe7fcda10f996254d220e7a9ad`).
Code version of the observed run: `63fb991fa73eff1efb71aa2230bd02bd5b47c460`.
Two reruns reproduced both files byte-for-byte.

## What changed from the two-delay study

Only the delay list. The Stage 1 (smoothed wallet win-rate fractional Kelly)
and Stage 2 (volatility × liquidity overlay at a fixed 60-minute horizon)
definitions, controls, execution and out-of-sample months are unchanged.
Every delay is reported; none is selected as best.

`0 s` and `1 s` are identical because the tape timestamps are whole seconds.

## Return by delay (six out-of-sample months)

| Delay | Fixed 1,000 | Fixed 2 % | Kelly only | Kelly + overlay | Vol-only |
|---:|---:|---:|---:|---:|---:|
| 0 s | +28.69 % | +23.34 % | +6.84 % | −14.82 % | +7.26 % |
| 1 s | +28.69 % | +23.34 % | +6.84 % | −14.82 % | +7.26 % |
| 5 s | +17.37 % | +3.13 % | −17.67 % | −30.89 % | +1.07 % |
| 10 s | +14.71 % | +12.15 % | −1.29 % | −15.14 % | +11.70 % |
| 15 s | +19.20 % | **+29.89 %** | +24.71 % | +3.96 % | +19.71 % |
| 20 s | +28.56 % | **+29.54 %** | +25.73 % | +14.86 % | +20.78 % |
| 30 s | +27.93 % | +9.42 % | −2.80 % | −30.75 % | +16.16 % |

Max drawdown (USD) by delay:

| Delay | Fixed 1,000 | Fixed 2 % | Kelly only | Kelly + overlay | Vol-only |
|---:|---:|---:|---:|---:|---:|
| 0 s | 21,649.69 | 23,735.20 | 43,305.37 | 59,303.95 | 31,623.16 |
| 5 s | 22,977.25 | 32,160.00 | 44,911.69 | 50,976.31 | 35,319.51 |
| 10 s | 22,219.64 | 18,823.68 | 44,018.25 | 46,711.99 | 28,719.76 |
| 15 s | 19,222.31 | 12,771.80 | 30,724.57 | 43,700.21 | 24,672.82 |
| 20 s | 15,470.57 | 15,896.47 | 42,323.30 | 43,697.29 | 20,029.97 |
| 30 s | 16,037.55 | 19,321.37 | 48,668.51 | 69,523.83 | 25,380.36 |

## What the full stack shows

- **The two-delay result understated the delay dependence.** Kelly-only is
  positive at 0/1 s, 15 s and 20 s (+6.84 %, +24.71 %, +25.73 %) and negative
  at 5, 10 and 30 s (−17.67 %, −1.29 %, −2.80 %). A two-delay study would have
  reported the wrong sign for some delays.
- **The risk overlay is not a general improvement.** It is negative at 0/1, 5,
  10 and 30 s; at 15 s and 20 s it is positive but below both fixed arms and
  below Kelly-only. It never has the smallest drawdown.
- **Fixed sizing is the only consistently positive family at every delay.**
  Fixed 1,000 USD is positive at all seven delays; fixed 2 % is positive at all
  seven and is the best arm at 15 s and 20 s. That is a descriptive statement
  about this six-month window, not a recommendation.
- **Vol-only is positive at every delay** but below fixed 1,000 USD at every
  delay except 0/1 s (roughly tied) and 15 s.
- **No delay is the winner.** The arm ordering changes with the delay: fixed
  stake wins at 0/1 and 10 s, fixed 2 % at 15/20 s, fixed stake at 30 s. That
  instability is the point; selecting a delay after seeing this table would be
  a new search.

No profitability, significance, effectiveness or tradeability claim is made.

## Limits

- Six out-of-sample months (2026-01…05, 08), one tape, before fees; realised
  equity only.
- `q` is a wallet win-rate proxy, not a calibrated settlement probability.
- The 60-minute horizon is fixed because the data has no scheduled-end source;
  it cancels in the prior-median ratio. Sigma is missing for part of the
  universe and the overlay is neutral there.
- The signal-notional cap is removed; this is a capacity assumption.
- No hypothesis test and no multiplicity correction; every delay is reported.

## Reproduce

```bash
uv run python scripts/copy_trade_risk_sizer.py \
  --registration docs/copy_trade_risk_sizer_full_delays_preregistration_2026-12-07.json \
  --output var/factors/copy_trade_risk_sizer_full_delays.json \
  --note var/factors/copy_trade_risk_sizer_full_delays_note.md
uv run pytest tests/data/test_copy_trade_risk_sizer.py -q
scripts/test_domains.sh --group risk-sizer
```

## Re-measured 2026-12-12 (v2 registration)

Run on code `b0708df2069296ac90ed4f50f0986ced5046a77e` under
`docs/copy_trade_risk_sizer_full_delays_preregistration_v2_2026-12-11.json`
(file SHA-256
`514022774e0129935f7b53eaf1bd38fa17608e593ce93d3168b534730bb9b5ac`; artifact
`registration_sha256` `sha256:8ea2bf2da47f956dc6a5fb23bfc24770059e8d91aa6e9521812112f3f1e9ba1f`).
The re-run was made under the amended registration decided on 2026-12-11.

Inputs, checked against the v2 pins: stage-1 trades
`inputs.trades_sha256` `sha256:6cfa4f8f…` (87,404 rows), event frame
`inputs.event_frame_sha256` `sha256:9840adda…`, membership
`inputs.membership_sha256` `sha256:b47d4999…`, factor data version
`inputs.factor_data_version` `sha256:73c737dd…`.

Artifact: `var/rerun_1211b/risk_sizer_full_delays/copy_trade_risk_sizer_full_delays.json`
(SHA-256 `69953cc864c80be58cf2cd1b79b66a0550796a8507b903deef5eac677e5a076e`);
note `var/rerun_1211b/risk_sizer_full_delays/copy_trade_risk_sizer_full_delays_note.md`
(SHA-256 `8e651e9080592137d275b1f79d08173dc59f35a0ce8d650ed628fb210b526ddd`).

**Sigma and skipped signals.** `sigma_logit` is None when the history is
insufficient. The sizer skips those signals as `insufficient_history`. The
count per delay is `delays[d].skip_reasons.insufficient_history`:

| Delay | 0 s | 1 s | 5 s | 10 s | 15 s | 20 s | 30 s |
|---|---:|---:|---:|---:|---:|---:|---:|
| Skipped `insufficient_history` | 150 | 150 | 148 | 147 | 141 | 141 | 140 |

Sigma-level `insufficient_history` is 3,618 at every delay
(`delays[*].sigma_reasons.insufficient_history`). Sigma missing, overlay `1.0`,
is 1,978 at 0 and 1 s, 1,978 at 5 s, 1,973 at 10 s, 1,964 at 15 s, 1,961 at
20 s and 1,955 at 30 s (`delays[d].overlay_diagnostics.missing_sigma`).

**Return by delay** (`delays[d].arms[*].summary`). `Return %` is
`total_return_pct` (net ÷ base 100,000 USD), the same definition as the
2026-12-07 table. `ROI %` is `roi` × 100 and is not comparable with
`Return %`. The published column is the 2026-12-07 table above.

| Delay | Arm | Published Return % | Re-measured Return % | n | Net USD | ROI % | Max DD | Skipped `insufficient_history` |
|---:|---|---:|---:|---:|---:|---:|---:|---:|
| 0 s | `fixed_stake_1000` | +28.69 | 7.75 | 3,967 | 7,750.24 | 0.512 | 48,618.77 | 150 |
| 0 s | `fixed_fraction_2pct` | +23.34 | 17.89 | 3,580 | 17,891.47 | 0.909 | 76,395.92 | 150 |
| 0 s | `kelly_only` | +6.84 | 13.19 | 1,894 | 13,190.01 | 1.908 | 45,522.27 | 150 |
| 0 s | `kelly_risk_overlay` | -14.82 | -4.58 | 1,894 | -4,577.14 | -0.694 | 51,828.10 | 150 |
| 0 s | `vol_only` | +7.26 | -2.67 | 3,610 | -2,674.68 | -0.140 | 76,763.58 | 150 |
| 1 s | `fixed_stake_1000` | +28.69 | 7.75 | 3,967 | 7,750.24 | 0.512 | 48,618.77 | 150 |
| 1 s | `fixed_fraction_2pct` | +23.34 | 17.89 | 3,580 | 17,891.47 | 0.909 | 76,395.92 | 150 |
| 1 s | `kelly_only` | +6.84 | 13.19 | 1,894 | 13,190.01 | 1.908 | 45,522.27 | 150 |
| 1 s | `kelly_risk_overlay` | -14.82 | -4.58 | 1,894 | -4,577.14 | -0.694 | 51,828.10 | 150 |
| 1 s | `vol_only` | +7.26 | -2.67 | 3,610 | -2,674.68 | -0.140 | 76,763.58 | 150 |
| 5 s | `fixed_stake_1000` | +17.37 | 4.02 | 3,964 | 4,020.57 | 0.264 | 40,062.32 | 148 |
| 5 s | `fixed_fraction_2pct` | +3.13 | 1.30 | 3,598 | 1,304.64 | 0.067 | 76,162.06 | 148 |
| 5 s | `kelly_only` | -17.67 | -24.79 | 1,904 | -24,788.70 | -3.843 | 46,499.23 | 148 |
| 5 s | `kelly_risk_overlay` | -30.89 | -31.60 | 1,904 | -31,604.15 | -5.093 | 51,512.27 | 148 |
| 5 s | `vol_only` | +1.07 | -8.04 | 3,592 | -8,041.26 | -0.419 | 80,029.69 | 148 |
| 10 s | `fixed_stake_1000` | +14.71 | -0.47 | 3,949 | -465.34 | -0.030 | 41,897.37 | 147 |
| 10 s | `fixed_fraction_2pct` | +12.15 | 2.59 | 3,609 | 2,593.05 | 0.132 | 65,660.21 | 147 |
| 10 s | `kelly_only` | -1.29 | -0.10 | 1,881 | -101.75 | -0.015 | 34,961.16 | 147 |
| 10 s | `kelly_risk_overlay` | -15.14 | -13.17 | 1,881 | -13,169.58 | -2.035 | 37,875.50 | 147 |
| 10 s | `vol_only` | +11.70 | -12.58 | 3,595 | -12,580.40 | -0.661 | 73,421.87 | 147 |
| 15 s | `fixed_stake_1000` | +19.20 | 8.60 | 3,952 | 8,600.66 | 0.564 | 37,475.46 | 141 |
| 15 s | `fixed_fraction_2pct` | +29.89 | 7.37 | 3,577 | 7,365.37 | 0.376 | 56,495.97 | 141 |
| 15 s | `kelly_only` | +24.71 | 14.78 | 1,852 | 14,784.32 | 2.118 | 31,746.08 | 141 |
| 15 s | `kelly_risk_overlay` | +3.96 | -0.44 | 1,852 | -440.91 | -0.066 | 36,695.54 | 141 |
| 15 s | `vol_only` | +19.71 | 11.74 | 3,547 | 11,735.24 | 0.606 | 56,133.48 | 141 |
| 20 s | `fixed_stake_1000` | +28.56 | 7.38 | 3,954 | 7,375.57 | 0.484 | 38,828.32 | 141 |
| 20 s | `fixed_fraction_2pct` | +29.54 | -9.39 | 3,643 | -9,389.53 | -0.486 | 80,864.50 | 141 |
| 20 s | `kelly_only` | +25.73 | 25.25 | 1,845 | 25,254.47 | 3.615 | 36,357.70 | 141 |
| 20 s | `kelly_risk_overlay` | +14.86 | 3.73 | 1,845 | 3,726.70 | 0.562 | 43,772.66 | 141 |
| 20 s | `vol_only` | +20.78 | -15.91 | 3,597 | -15,914.01 | -0.842 | 82,037.27 | 141 |
| 30 s | `fixed_stake_1000` | +27.93 | 25.42 | 3,952 | 25,421.66 | 1.651 | 32,506.46 | 140 |
| 30 s | `fixed_fraction_2pct` | +9.42 | 4.56 | 3,574 | 4,555.03 | 0.229 | 70,146.35 | 140 |
| 30 s | `kelly_only` | -2.80 | 2.41 | 1,840 | 2,411.36 | 0.346 | 45,801.39 | 140 |
| 30 s | `kelly_risk_overlay` | -30.75 | -24.48 | 1,840 | -24,476.10 | -3.774 | 56,795.72 | 140 |
| 30 s | `vol_only` | +16.16 | -6.48 | 3,548 | -6,482.56 | -0.335 | 74,678.58 | 140 |

Sign pattern in the re-measured figures (`Return %`, same arms):

- `fixed_stake_1000` is negative at 10 s (-0.47 %) and positive at the other
  six delays.
- `fixed_fraction_2pct` is negative at 20 s (-9.39 %) and positive at the other
  six delays.
- `kelly_only` is negative at 5 s (-24.79 %) and 10 s (-0.10 %) and positive at
  0, 1, 15, 20 and 30 s.
- `kelly_risk_overlay` is positive only at 20 s (+3.73 %).
- `vol_only` is positive only at 15 s (+11.74 %).

The 2026-12-07 statements in the sections above (fixed sizing positive at every
delay; the sign pattern of Kelly-only; the overlay negative at four delays) are
not reproduced by this run. They stay as the record. This is one six-month
out-of-sample window, before fees. No profitability, significance,
effectiveness or tradeability claim is made, and no delay is selected as best.
