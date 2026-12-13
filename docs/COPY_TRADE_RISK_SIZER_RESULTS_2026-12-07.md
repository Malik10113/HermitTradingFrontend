# Two-stage risk sizer — results (2026-12-07)

> **Current record: [Re-measured 2026-12-13 (v2 registration, registered missing-sigma rule)](#re-measured-2026-12-13-v2-registration-registered-missing-sigma-rule)** at the end of this document. The 2026-12-12 section and the 2026-12-07 sections above differ from it; see the notes in each section.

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

> **Superseded by [Re-measured 2026-12-13](#re-measured-2026-12-13-v2-registration-registered-missing-sigma-rule).** This run skipped insufficient-history signals in the Kelly, overlay and vol arms. The registration does not allow that (Erratum 2026-12-13). Do not cite these figures.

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

## Re-measured 2026-12-13 (v2 registration, registered missing-sigma rule)

> Historical simulation output. Not evidence of profitability and not a trading recommendation. This section is the current record. It replaces the 2026-12-12 section, which used a skip rule the registration does not allow (Erratum 2026-12-13 in `docs/COPY_TRADE_RISK_SIZER_PREREGISTRATION_V2_2026-12-11.md`).

Run on code `aaa8205279d795c120af9dd7bf3e0b27df773656` (`generated_from.code_version`) under the v2 registration. `registration_sha256` is `sha256:4b8263864d100043a972f2ca43a3eba6f36c6f5c5789fb28a7c8ae41d1041bbd`, the same as 2026-12-12.

Artifact: `var/rerun_1213/risk_sizer/copy_trade_risk_sizer.json` (SHA-256 `019b60bb05ab652ebd783ca63aacfd35fcc5c7e998a30a69b4ea056d752feb3f`); note `var/rerun_1213/risk_sizer/copy_trade_risk_sizer_note.md` (SHA-256 `aea095aef9dbc8769dace79187d11a31b65f8c616a03ff6167c01a07c109eb2a`).

Inputs, checked against the v2 pins (`inputs.*`): stage-1 trades `inputs.trades_sha256` `sha256:6cfa4f8f…` (the same file as 2026-12-12); event frame `inputs.event_frame_sha256` `sha256:9840adda…`; membership `inputs.membership_sha256` `sha256:b47d4999…`; factor data version `inputs.factor_data_version` `sha256:73c737dd…`.

**Missing sigma.** A signal with no measured sigma is not skipped. It is sized by every arm: overlay 1.0 for `kelly_risk_overlay`, base fraction 0.02 (overlay 1.0) for `vol_only`, no sigma term for `kelly_only`. `delays[d].skip_reasons` is absent from this artifact, so no signal is counted as `insufficient_history`. The count per delay is `delays[d].sigma_missing_overlay_defaulted`, in distinct `(wallet, token, second)` keys (`delays[d].sigma_missing_overlay_defaulted_unit`). `delays[d].overlay_diagnostics.missing_sigma` (rows) is unchanged from 2026-12-12. Scope of the counter: `sigma_missing_overlay_defaulted` counts only signals whose sigma is missing because of insufficient history. A signal with a measured sigma of exactly 0 (for example two equal prints) is also given the neutral overlay by `risk_overlay`, but is not in that counter; it is included in the `overlay_diagnostics.missing_sigma` row count. The number of zero-sigma signals is not reported separately (not available).

| Delay | `sigma_missing_overlay_defaulted` (distinct keys) | `overlay_diagnostics.missing_sigma` (rows) | `signals` | `q_diagnostics.mean_q` | `skip_reasons` |
|---:|---:|---:|---:|---:|---|
| 10 s | 132 | 1,973 | 5,104 | 0.522761 | absent |
| 30 s | 128 | 1,955 | 5,095 | 0.519838 | absent |

**Headline table, six out-of-sample months.** Source: `delays[d].arms[*].summary` (`n` = `n_trades` = `counters.filled`; `net_pnl_excl_fees_usd`; `total_return_pct`; `roi`; `max_drawdown_usd`; `turnover`). `Skipped no-edge` is `delays[d].arms[*].skipped_no_edge`. The 2026-12-12 column is `total_return_pct` from `var/rerun_1211b/risk_sizer/copy_trade_risk_sizer.json`, shown only to record the change. The published column is `total_return_pct` from `var/factors/copy_trade_risk_sizer.json` (2026-12-07, code `1a0fd8f`).

| Delay | Arm | n | Net USD | Return % | ROI % | Max DD USD | Turnover | Skipped no-edge | 12-12 Return % (superseded) | Published 12-07 Return % |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 10 s | `fixed_stake_1000` | 3,949 | -465.34 | -0.47 | -0.030 | 41,897.37 | 15.26x | 0 | -0.47 | +14.71 |
| 10 s | `fixed_fraction_2pct` | 3,609 | 2,593.05 | 2.59 | 0.132 | 65,660.21 | 19.62x | 0 | 2.59 | +12.15 |
| 10 s | `kelly_only` | 1,950 | -2,150.36 | -2.15 | -0.310 | 35,693.95 | 6.93x | 2,279 | -0.10 | -1.29 |
| 10 s | `kelly_risk_overlay` | 1,950 | -15,543.63 | -15.54 | -2.368 | 39,066.73 | 6.56x | 2,279 | -13.17 | -15.14 |
| 10 s | `vol_only` | 3,665 | 3,285.02 | 3.29 | 0.169 | 69,541.73 | 19.40x | 0 | -12.58 | +11.70 |
| 30 s | `fixed_stake_1000` | 3,952 | 25,421.66 | 25.42 | 1.651 | 32,506.46 | 15.40x | 0 | 25.42 | +27.93 |
| 30 s | `fixed_fraction_2pct` | 3,574 | 4,555.03 | 4.56 | 0.229 | 70,146.35 | 19.85x | 0 | 4.56 | +9.42 |
| 30 s | `kelly_only` | 1,906 | 1,128.32 | 1.13 | 0.159 | 46,668.24 | 7.08x | 2,318 | 2.41 | -2.80 |
| 30 s | `kelly_risk_overlay` | 1,906 | -25,908.87 | -25.91 | -3.934 | 58,766.26 | 6.59x | 2,318 | -24.48 | -30.75 |
| 30 s | `vol_only` | 3,631 | 1,034.88 | 1.03 | 0.053 | 69,656.57 | 19.49x | 0 | -6.48 | +16.16 |

**Return % and ROI %.** `Return %` is `total_return_pct` (net ÷ base 100,000 USD), the same definition as the 2026-12-07 tables. `ROI %` is `roi` × 100. Its denominator is not base capital, so `ROI %` is not comparable with `Return %`. `median_fraction`, `average_position_usd` and `turnover` are in the artifact per arm; they are not repeated here. `median_fraction` is `None` for the fixed arms (shown as not available).

**Change from 2026-12-12** (same keys; fixed arms are unchanged at both delays):

- 10 s `kelly_only`: net −101.75 → −2,150.36 USD. `kelly_risk_overlay`: −13,169.58 → −15,543.63 USD.
- 10 s `vol_only`: −12,580.40 → +3,285.02 USD (sign change).
- 30 s `kelly_only`: +2,411.36 → +1,128.32 USD (same sign). `kelly_risk_overlay`: −24,476.10 → −25,908.87 USD.
- 30 s `vol_only`: −6,482.56 → +1,034.88 USD (sign change).

**Why `n` changed (trade count).** The 2026-12-07 published `n` (1,983 at 10 s, fixed stake) is not comparable with the 2026-12-12 and 2026-12-13 `n` (3,949). Per arm, `summary.n` equals `summary.n_trades` and `counters.filled` in all three runs. The counts differ because the inputs and the code differ. At 10 s, `fixed_stake_1000`:

| Quantity | 2026-12-07 (published) | 2026-12-12 | 2026-12-13 |
|---|---:|---:|---:|
| `delays[0].arms[0].summary.n` = `counters.filled` | 1,983 | 3,949 | 3,949 |
| `delays[0].signals` | 5,000 | 5,104 | 5,104 |
| `delays[0].arms[0].counters.missed_close` | 6,843 | 732 | 732 |
| `delays[0].arms[0].counters.max_positions` | 2,180 | 323 | 323 |
| `delays[0].arms[0].counters.total_exposure_cap` | 470 | 0 | 0 |
| `delays[0].arms[0].counters.duplicate_position` | 366 | 831 | 831 |
| `delays[0].arms[0].counters.capacity_capped` | 1,564 | 3,201 | 3,201 |
| `delays[0].arms[0].summary.average_holding_seconds` | 460,776.26 | 35,045.71 | 35,045.71 |
| `inputs.trades_sha256` | `sha256:d6802c45…` | `sha256:6cfa4f8f…` | `sha256:6cfa4f8f…` |
| `generated_from.code_version` | `1a0fd8f` | `b0708df` | `aaa8205` |

The stage-1 trade file changed between 2026-12-07 and 2026-12-12 (`inputs.trades_sha256` `sha256:d6802c45…` → `sha256:6cfa4f8f…`; the row counts 85,057 and 87,404 are from the run notes, not artifact keys). The blocking counters and holding times moved with it. The code also changed (`1a0fd8f` → `b0708df` → `aaa8205`). The artifacts cannot separate the input change from the code change, and the registration pin refuses a control run on old inputs. So the 2026-12-07 → 2026-12-12 movement in `n` is recorded as a joint change, not attributed to either cause.

The 2026-12-12 → 2026-12-13 step keeps the trade file (same `trades_sha256`) and changes the code and the missing-sigma rule. The fixed-arm `n` stays unchanged (3,949 fixed stake and 3,609 fixed 2 % at 10 s), because fixed sizing does not use sigma. The Kelly and vol arms move (for example `kelly_only` at 10 s: 1,881 → 1,950; `vol_only` 3,595 → 3,665), because the rule now counts the signals with no sigma.

**Reading.** This is one six-month out-of-sample window, before fees.

- At 10 s, fixed stake (−0.47 %), Kelly-only (−2.15 %) and the overlay (−15.54 %) are negative. Fixed 2 % (+2.59 %) and vol-only (+3.29 %) are positive.
- At 30 s, fixed stake (+25.42 %), fixed 2 % (+4.56 %), Kelly-only (+1.13 %) and vol-only (+1.03 %) are positive. The overlay (−25.91 %) is negative.
- The overlay is the lowest return arm at both delays. Its `max_drawdown_usd` is 58,766.26 at 30 s.
- The 2026-12-07 statements are not reproduced at 10 s. Vol-only (+3.29 %) is above fixed stake (−0.47 %), not below it. Kelly-only (`max_drawdown_usd` 35,693.95) has a smaller drawdown than fixed stake (41,897.37). At 30 s, vol-only (+1.03 %) is below fixed stake (+25.42 %), and fixed stake has the smallest drawdown (32,506.46). The 2026-12-07 record stays as it was.
- No delay is selected as best.

No profitability, significance, effectiveness or tradeability claim is made. Fees are unavailable; every figure is before fees.
