# Two-stage risk sizer — results (2026-12-07)

> **Not re-measured (2026-12-11).** The re-run on code 0cbd4c6 stopped at the runner's frozen-input guard: the upstream entry-filter trade rows changed after the audit fixes (SHA-256 `6cfa4f8f…` vs pinned `d6802c45…`, 87,404 vs 85,057 published rows; F3-compare §9, §12). The figures below predate the audit fixes and may move. Re-measuring needs an amended registration with the new input hash (owner decision).

> Historical simulation output. **Not evidence of profitability** and not a
> trading recommendation. No order was placed, no venue credential was used and
> no fund moved. Fees are unavailable; every figure is before fees.

Registration: `docs/copy_trade_risk_sizer_preregistration_2026-12-07.json`,
canonical SHA-256
`sha256:20ea837ce06c22b0fe93d626377d1e02bd253e096f061fb73cec81b1e5c176ce`.
Artifact: `var/factors/copy_trade_risk_sizer.json` (SHA-256
`6b31a080e41add66852b4ff6c25f6357071140369e1091925bf45fb8b8c6c57c`);
note: `var/factors/copy_trade_risk_sizer_note.md` (SHA-256
`949d4e2aa4e1cd2fe59f1f72ba0b3626bd6a7515199fef321dde42e1ce1f552e`).
Code version of the observed run: `1a0fd8f434126f4593e2aaea23a3c8f4f28f93b5`.
Two reruns reproduced both files byte-for-byte.

**Data-coverage correction before the accepted run.** The first dry run showed
`time_to_scheduled_end_s` is null for every one of the 85,057 rows
(`time_to_scheduled_end_reason = no_scheduled_end_source`), so the time
component of the overlay was inert. The registration was corrected to a fixed
**60-minute risk horizon** with a **volatility × liquidity** overlay and no
invented time-to-end. The fixed horizon cancels in the prior-median ratio, so
the overlay is effectively relative inverse volatility × liquidity.

## Stage 1 — wallet-calibrated fractional Kelly

`q` is the wallet's prior win rate in the same price bucket, smoothed in two
levels:

```
pooled_rate = (pooled_wins + 10 × p) / (pooled_n + 10)
q           = (wins + 20 × pooled_rate) / (n + 20)
fraction    = 0.25 × max(0, (q − p) / (1 − p))
```

Diagnostics on the out-of-sample universes:

| Delay | Mean q | q ≤ price | No wallet history | Mean wallet n |
|---:|---:|---:|---:|---:|
| 10 s | 0.5226 | 52.2 % | 5.1 % | 201.8 |
| 30 s | 0.5193 | 54.3 % | 5.1 % | 204.9 |

So the Kelly stage skipped 2,252 signals at 10 s and 2,349 at 30 s: it judged
more than half the universe to have no edge.

## Stage 2 — risk overlay

`move = sigma_price × sqrt(60)`, scaled against the prior-month median move,
times a liquidity factor in `[0.5, 1.0]`. Sigma was missing for **1,944 of
5,000** signals at 10 s and 1,932 at 30 s; those use overlay `1.0` and are
counted.

## Trading result on the six out-of-sample months

### 10 s

| Arm | n | Net USD | Return | Max DD | Turnover | Avg position | Median fraction | Skipped no-edge |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `fixed_stake_1000` | 1,983 | 14,709.70 | 14.71 % | 22,219.64 | 7.81× | 393.98 | — | 0 |
| `fixed_fraction_2pct` | 1,657 | 12,145.31 | 12.15 % | 18,823.68 | 8.82× | 532.30 | — | 0 |
| `kelly_only` | 1,560 | −1,291.03 | −1.29 % | 44,018.25 | 5.64× | 361.29 | 2.40 % | 2,252 |
| `kelly_risk_overlay` | 1,579 | −15,139.18 | −15.14 % | 46,711.99 | 5.47× | 346.44 | 1.54 % | 2,252 |
| `vol_only` | 1,799 | 11,704.31 | 11.70 % | 28,719.76 | 8.95× | 497.60 | 1.54 % | 0 |

### 30 s

| Arm | n | Net USD | Return | Max DD | Turnover | Avg position | Median fraction | Skipped no-edge |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `fixed_stake_1000` | 2,005 | 27,926.01 | 27.93 % | 16,037.55 | 7.99× | 398.72 | — | 0 |
| `fixed_fraction_2pct` | 1,690 | 9,421.36 | 9.42 % | 19,321.37 | 8.96× | 530.35 | — | 0 |
| `kelly_only` | 1,633 | −2,801.40 | −2.80 % | 48,668.51 | 6.04× | 369.64 | 2.35 % | 2,349 |
| `kelly_risk_overlay` | 1,620 | −30,753.70 | −30.75 % | 69,523.83 | 5.70× | 351.58 | 1.48 % | 2,349 |
| `vol_only` | 1,776 | 16,164.63 | 16.16 % | 25,380.36 | 9.01× | 507.24 | 1.54 % | 0 |

## What this says

- **The fractional-Kelly stage loses money and roughly doubles drawdown**
  relative to fixed sizing. Its wallet win-rate proxy does not separate
  profitable from unprofitable signals in this period; skipping the half it
  calls “no edge” does not leave a better half.
- **The risk overlay makes Kelly worse, not better.** At 10 s it moves
  −1.29 % to −15.14 %; at 30 s −2.80 % to −30.75 %, with drawdown up to
  69,523.83. Scaling a negative-edge book by inverse volatility can concentrate
  exposure in the wrong trades; it is not a fix for a bad baseline.
- **The simple volatility-only control is also below fixed stake** at both
  delays (11.70 % / 16.16 %), though it keeps a smaller drawdown than Kelly.
- **Fixed stake is the least bad arm in this window** (+14.71 % / +27.93 %),
  with the smallest drawdowns. This is one six-month out-of-sample period on
  one tape, before fees; it is not a general result and not a recommendation.
- **Sigma is missing for ~39 % of signals.** The overlay is neutral there, so
  its effect is measured on the covered subset only.

No profitability, significance, effectiveness or tradeability claim is made.

## Limits

- Six out-of-sample months (2026-01…05, 08), one tape, one venue, before fees.
- `q` is a wallet win-rate proxy, not a calibrated settlement probability; the
  two-level smoothing is fixed before the run.
- The 60-minute horizon is fixed because the data has no scheduled-end source;
  the horizon cancels in the prior-median ratio.
- The signal-notional cap is removed; this is a capacity assumption, not a
  measured improvement.
- Equity is realised only; open positions are never marked.
- One two-stage design and four controls; no hypothesis test or multiplicity
  correction.

## Reproduce

```bash
uv run python scripts/copy_trade_risk_sizer.py
uv run python scripts/copy_trade_risk_sizer.py --note-only
uv run pytest tests/data/test_copy_trade_risk_sizer.py -q
scripts/test_domains.sh --group risk-sizer
```

The runner pins the registration, the Stage 1 trade-row file, the membership
data version and the factor data version, and fails closed on a mismatch.

## Full-delay follow-up

`docs/COPY_TRADE_RISK_SIZER_FULL_DELAYS_RESULTS_2026-12-07.md` repeats the same
design at **0, 1, 5, 10, 15, 20 and 30 s** under a new registration. The
two-delay result was not representative: Kelly-only is positive at 0/1, 15 and
20 s and negative at 5, 10 and 30 s; the overlay is negative at four delays and
never has the smallest drawdown. Fixed sizing is the only family positive at
every delay. No delay is selected as best.
