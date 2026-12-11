# Full-delay two-stage risk sizer — results (2026-12-07)

> **Not re-measured (2026-12-11).** The re-run on code 0cbd4c6 stopped at the runner's frozen-input guard: the upstream entry-filter trade rows changed after the audit fixes (SHA-256 `6cfa4f8f…` vs pinned `d6802c45…`, 87,404 vs 85,057 published rows; F3-compare §9, §13). The figures below predate the audit fixes and may move. Re-measuring needs an amended registration with the new input hash (owner decision).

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
