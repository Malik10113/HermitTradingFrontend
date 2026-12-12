# Two-stage risk sizer — results (2026-12-07)

> **Re-measured 2026-12-12 under the v2 registration:** the figures differ from the sections below. See [Re-measured 2026-12-12 (v2 registration)](#re-measured-2026-12-12-v2-registration) at the end of this document. The sections above are the 2026-12-07 record.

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

## Re-measured 2026-12-12 (v2 registration)

Run on code `b0708df2069296ac90ed4f50f0986ced5046a77e` under
`docs/copy_trade_risk_sizer_preregistration_v2_2026-12-11.json` (file SHA-256
`e4032409fadabbf17df84ae0e59424ae336f6c709f92d821200ccc3b5cd32062`; artifact
`registration_sha256` `sha256:4b8263864d100043a972f2ca43a3eba6f36c6f5c5789fb28a7c8ae41d1041bbd`).
The re-run was made under the amended registration decided on 2026-12-11.

Inputs, checked against the v2 pins:

- stage-1 trades `inputs.trades_sha256` `sha256:6cfa4f8f…`, 87,404 rows;
- event frame `inputs.event_frame_sha256` `sha256:9840adda…`;
- membership `inputs.membership_sha256` `sha256:b47d4999…`;
- factor data version `inputs.factor_data_version` `sha256:73c737dd…`.

Artifact: `var/rerun_1211b/risk_sizer/copy_trade_risk_sizer.json` (SHA-256
`d39f08f0694c6cba136946db264e1e8ebc19e8d8f10ce68866472dbcef089d29`); note
`var/rerun_1211b/risk_sizer/copy_trade_risk_sizer_note.md` (SHA-256
`aa458ffa01b8801dbfa28374300db621554b9051037117e97e3f66edf780ce10`).

**Sigma and skipped signals.** `sigma_logit` is None when the history is
insufficient. The sizer skips those signals as `insufficient_history`.

- Signals skipped as `insufficient_history`: 147 at 10 s
  (`delays[0].skip_reasons.insufficient_history`) and 140 at 30 s
  (`delays[1].skip_reasons.insufficient_history`).
- Sigma-level `insufficient_history`: 3,618 at both delays
  (`delays[*].sigma_reasons.insufficient_history`).
- Sigma missing, overlay `1.0`: 1,973 at 10 s
  (`delays[0].overlay_diagnostics.missing_sigma`) and 1,955 at 30 s
  (`delays[1].overlay_diagnostics.missing_sigma`).
- Mean `q`: 0.522761 at 10 s (`delays[0].q_diagnostics.mean_q`) and 0.519838
  at 30 s (`delays[1].q_diagnostics.mean_q`).

**Trading result, six out-of-sample months** (`delays[d].arms[*].summary`).
`Return %` is `total_return_pct` (net ÷ base 100,000 USD), the same definition
as the 2026-12-07 tables. `ROI %` is `roi` × 100. Its denominator is not base
capital, so it is not comparable with `Return %`. `Median fraction` is `None`
for the fixed arms and is shown as not available.

| Delay | Arm | n | Net USD | Return % | ROI % | Max DD | Turnover | Avg position | Median fraction | Skipped no-edge |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 10 s | `fixed_stake_1000` | 3,949 | -465.34 | -0.47 | -0.030 | 41,897.37 | 15.26× | 386.43 | not available | 0 |
| 10 s | `fixed_fraction_2pct` | 3,609 | 2,593.05 | 2.59 | 0.132 | 65,660.21 | 19.62× | 543.52 | not available | 0 |
| 10 s | `kelly_only` | 1,881 | -101.75 | -0.10 | -0.015 | 34,961.16 | 6.84× | 363.75 | 0.0235 | 2,216 |
| 10 s | `kelly_risk_overlay` | 1,881 | -13,169.58 | -13.17 | -2.035 | 37,875.50 | 6.47× | 344.11 | 0.0151 | 2,216 |
| 10 s | `vol_only` | 3,595 | -12,580.40 | -12.58 | -0.661 | 73,421.87 | 19.02× | 529.07 | 0.0183 | 0 |
| 30 s | `fixed_stake_1000` | 3,952 | 25,421.66 | 25.42 | 1.651 | 32,506.46 | 15.40× | 389.56 | not available | 0 |
| 30 s | `fixed_fraction_2pct` | 3,574 | 4,555.03 | 4.56 | 0.229 | 70,146.35 | 19.85× | 555.48 | not available | 0 |
| 30 s | `kelly_only` | 1,840 | 2,411.36 | 2.41 | 0.346 | 45,801.39 | 6.98× | 379.18 | 0.0230 | 2,256 |
| 30 s | `kelly_risk_overlay` | 1,840 | -24,476.10 | -24.48 | -3.774 | 56,795.72 | 6.49× | 352.46 | 0.0145 | 2,256 |
| 30 s | `vol_only` | 3,548 | -6,482.56 | -6.48 | -0.335 | 74,678.58 | 19.32× | 544.62 | 0.0183 | 0 |

**Changes from the 2026-12-07 figures** (same keys as above):

- 10 s `fixed_stake_1000`: net +14,709.70 → -465.34 USD; return +14.71 % →
  -0.47 %; max drawdown 22,219.64 → 41,897.37 USD.
- 30 s `fixed_stake_1000`: net +27,926.01 → +25,421.66 USD.
- `fixed_fraction_2pct`: 10 s +12,145.31 → +2,593.05 USD; 30 s +9,421.36 →
  +4,555.03 USD.
- `kelly_only`: 10 s -1,291.03 → -101.75 USD; 30 s -2,801.40 → +2,411.36 USD
  (sign change).
- `kelly_risk_overlay`: 10 s -15,139.18 → -13,169.58 USD; 30 s -30,753.70 →
  -24,476.10 USD.
- `vol_only`: 10 s +11,704.31 → -12,580.40 USD and 30 s +16,164.63 →
  -6,482.56 USD (sign change at both delays).
- Published `n` (1,983 at 10 s fixed stake) has no artifact key. The artifact
  `summary.n` is 3,949 for the same arm, so the counts are not comparable.

The 2026-12-07 statements in the sections above are not reproduced by this run.
They stay as the record. This is one six-month out-of-sample window, before
fees. No profitability, significance, effectiveness or tradeability claim is
made, and no delay is selected as best.
