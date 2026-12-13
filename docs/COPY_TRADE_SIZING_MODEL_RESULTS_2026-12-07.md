# Expanding-window ridge sizing model — results (2026-12-07)

> **Re-measured 2026-12-12 under the v2 registration:** see [Re-measured 2026-12-12 (v2 registration)](#re-measured-2026-12-12-v2-registration) at the end of this document. The body below is the 2026-12-07 record and is kept unchanged.

> Historical simulation output. **Not evidence of profitability** and not a
> trading recommendation. No order was placed, no venue credential was used and
> no fund moved. Fees are unavailable and every figure is before fees.

Registration: `docs/copy_trade_sizing_model_preregistration_2026-12-07.json`,
canonical SHA-256
`sha256:878f8a930b02941576e9ae22b6faca5cf0ea3f0813d330420ab98679cb9788e3`.
Written before the implementation and run. Artifact:
`var/factors/copy_trade_sizing_model.json` (SHA-256
`bbd3dc5bc2726f0c1d83cf700f0d65ba96723e41e1f700840cfa4643d6f2e6c1`);
note: `var/factors/copy_trade_sizing_model_note.md` (SHA-256
`75308d8bb7081785d35fdb5d8b85a7ae140a075a16d07cafe37336ec61b62197`).
Code version of the observed run: `f13c53fad3f55a693dfbd624d6013fcf718ef00b`.
Two reruns reproduced both files byte-for-byte.

## What was tested

A ridge model predicts the per-dollar trade return from point-in-time market
conditions, is refit each month on strictly prior months, and maps the
prediction to a bankroll fraction:

```
z = (prediction - training mean) / training sd
fraction = clip(0.02 * exp(0.5 z), 0.005, 0.05)
```

Features: trailing 60-minute sigma, trailing 60-minute token volume, signal
size to volume, time to scheduled end, logit signal price, wallet settlement
ROI, wallet Brier score, prior buys in the token, and missing flags. The **5 %
signal-notional cap was removed entirely**; bankroll, token, market,
total-open and concurrency caps remained.

The first six decision months are training only. The model produced
out-of-sample predictions for six months, **2026-01, 02, 03, 04, 05 and 08**;
the 5,000/4,993-signal universes are the Stage 1 signals in those months.
Controls: fixed 1,000 USD, fixed 2 % of bankroll, and a volatility-only rule.
Only those out-of-sample months were replayed, with a fresh 100,000 USD at the
start.

## Model diagnostics

> Superseded for the v2 registration by [Re-measured 2026-12-12](#re-measured-2026-12-12-v2-registration). The tables below are the 2026-12-07 v1 record.

| Delay | Out-of-sample R² | MAE (per USD) | Test rows |
|---:|---:|---:|---:|
| 10 s | **−0.0090** | 0.788309 | 4,140 |
| 30 s | **−0.0115** | 0.793903 | 4,139 |

A negative R² means the model predicts the held-out per-dollar return worse
than the training mean. The coefficients are small and unstable across months:
the logit price coefficient stays around +0.084 to +0.088 and the Brier
coefficient around +0.048 to +0.050, while wallet ROI moves from +0.013 to
−0.002 and sigma from −0.030 to −0.022. The time-to-end coefficient is zero in
every month.

## Trading result on the out-of-sample months

> Superseded for the v2 registration by [Re-measured 2026-12-12](#re-measured-2026-12-12-v2-registration). The v1 replay covered six months (2026-01 to 08); v2 covers five (2026-02 to 08), so the totals are not comparable.

### 10 s

| Arm | n | Net USD | Return | Max DD | Turnover | Avg position | Peak util. |
|---|---:|---:|---:|---:|---:|---:|---:|
| `fixed_stake_1000` | 1,983 | 14,709.70 | 14.71 % | 22,219.64 | 7.81× | 393.98 | 47.90 % |
| `fixed_fraction_2pct` | 1,657 | 12,145.31 | 12.15 % | 18,823.68 | 8.82× | 532.30 | 55.01 % |
| `vol_only` | 1,678 | 353.58 | 0.35 % | 30,842.03 | 8.67× | 516.79 | 56.34 % |
| `ridge_model` | 1,586 | 8,884.37 | 8.88 % | 18,110.14 | 9.02× | 568.82 | 56.06 % |

### 30 s

| Arm | n | Net USD | Return | Max DD | Turnover | Avg position | Peak util. |
|---|---:|---:|---:|---:|---:|---:|---:|
| `fixed_stake_1000` | 2,005 | 27,926.01 | 27.93 % | 16,037.55 | 7.99× | 398.72 | 49.62 % |
| `fixed_fraction_2pct` | 1,690 | 9,421.36 | 9.42 % | 19,321.37 | 8.96× | 530.35 | 53.15 % |
| `vol_only` | 1,715 | 6,188.98 | 6.19 % | 26,499.92 | 8.89× | 518.08 | 55.19 % |
| `ridge_model` | 1,621 | −2,359.89 | −2.36 % | 15,243.92 | 9.08× | 560.14 | 57.02 % |

## What this says

> Superseded for v2: at 10 s the ordering of the ridge and fixed-stake arms reverses on the v2 replay; see [Re-measured 2026-12-12](#re-measured-2026-12-12-v2-registration).

- **The learned model has no out-of-sample predictive power on this target.**
  R² is negative at both delays. Its sizing is therefore driven by noise, and
  it underperforms both fixed stake and fixed fraction: +8.88 % vs +14.71 % at
  10 s, and −2.36 % vs +27.93 % at 30 s.
- **The volatility-only rule also underperforms fixed stake** (+0.35 % and
  +6.19 %), despite a drawdown reduction at 30 s.
- **Removing the signal-notional cap changes the capacity picture by ~20×.**
  Average positions are 394–569 USD instead of ~19 USD, and turnover is 7.8–9.1×
  base instead of ~1.7×. The fixed-stake arm finished positive in this window,
  but that is one six-month out-of-sample period on one tape, before fees; it is
  not a general result and not a recommendation.
- **More model complexity is not justified by this test.** The model's negative
  R² is the honest headline: market conditions did not predict per-dollar
  returns well enough to improve sizing here.

No profitability, significance, effectiveness or tradeability claim is made.

## Limits

> Superseded for v2: the v2 replay has five out-of-sample months (2026-02 to 08); see [Evaluation months and comparability](#evaluation-months-and-comparability-2026-12-13).

- Six out-of-sample months (2026-01…05, 08), one tape, one venue, before fees.
- Equity is realised only; open positions are never marked.
- The signal-notional cap removal is a capacity assumption, not a measured
  improvement; the other caps still bind, and average positions are well below
  the 1,000 USD stake because of partial fills and absolute caps.
- `time_to_scheduled_end` is a scheduled-time condition, not a lifecycle phase;
  the tape has no per-signal phase column.
- One model family, one feature set, one mapping. A negative result here does
  not prove that no sizing model could work, only that this one does not
  generalise on this data.
- A missing sigma is imputed from the training median with a flag; it is never
  filled from a future print.

## Reproduce

```bash
uv run python scripts/copy_trade_sizing_model.py
uv run python scripts/copy_trade_sizing_model.py --note-only
uv run pytest tests/data/test_copy_trade_sizing_model.py -q
scripts/test_domains.sh --group sizing-model
```

The runner pins the registration hash, the Stage 1 trade-row file, the
membership data version and the factor data version, and fails closed on a
mismatch. The note is rendered from the artifact only.

## Re-measured 2026-12-12 (v2 registration)

> Historical simulation output. **Not evidence of profitability** and not a
> trading recommendation. No order was placed, no venue credential was used and
> no fund moved. Fees are not available (`fees` = `null_not_available`) and
> every figure is before fees.

Registration: `docs/copy_trade_sizing_model_preregistration_v2_2026-12-11.json`,
file SHA-256 `sha256:364be6de…` (artifact `registration_sha256`
`sha256:e8a0dc16…`). Amended on 2026-12-11 under the owner's decision to
re-measure on the post-fix inputs. Run at code `b0708df`
(`generated_from.code_version`).

Inputs, from the artifact `inputs` block:

- Stage-1 trades `inputs.trades_sha256` `sha256:6cfa4f8f…` (checked against
  the v2 pin before the run; 87,404 rows, per the RUN-B log)
- Event frame `inputs.event_frame_sha256` `sha256:9840adda…`
- Membership `inputs.membership_sha256` `sha256:b47d4999…`
- Factor data version `inputs.factor_data_version` `sha256:73c737dd…`

Artifact: `var/rerun_1211b/sizing_model/copy_trade_sizing_model.json`, SHA-256
`0731c112…`; note SHA-256 `dfb5ece4…`. Command:

```bash
uv run python scripts/copy_trade_sizing_model.py \
  --registration docs/copy_trade_sizing_model_preregistration_v2_2026-12-11.json \
  --trades var/rerun_1211b/entry_attribution/copy_trade_entry_attribution_trades.parquet \
  --event-frame var/factors/trader_tape_events.parquet \
  --membership var/factors/walkforward_consistency.json \
  --output var/rerun_1211b/sizing_model/copy_trade_sizing_model.json \
  --note var/rerun_1211b/sizing_model/copy_trade_sizing_model_note.md
```

### Model diagnostics (v2)

Out-of-sample months (`delays[*].oos_months`): 2026-02, 2026-03, 2026-04,
2026-05 and 2026-08. That is five months; the 2026-12-07 run replayed six and
included 2026-01. The cause is the settlement filter; see
[Evaluation months and comparability](#evaluation-months-and-comparability-2026-12-13).

| Delay | Out-of-sample R² | MAE (per USD) | Test rows | Signals | 2026-12-07 R² / MAE |
|---:|---:|---:|---:|---:|---:|
| 10 s | `delays[0].model.oos_r2` **−0.008393** | `oos_mae` 0.836627 | `n_test` 3,175 | `delays[0].signals` 3,801 | −0.0090 / 0.788309 |
| 30 s | `delays[1].model.oos_r2` **−0.010473** | `oos_mae` 0.836593 | `n_test` 3,171 | `delays[1].signals` 3,794 | −0.0115 / 0.793903 |

R² stays negative at both delays, so the headline in the 2026-12-07 section
still holds on this run: the model does not beat the training mean out of
sample.

### Trading result (v2)

Keys: `delays[d].arms[arm].summary.{n, net_pnl_excl_fees_usd, roi,
max_drawdown_usd, turnover}`, where `arm` is the arm id. `roi` is the summed
net over summed entry cost (`backend/data/copy_trade/stop_policy.py:334`), not
a share of the 100,000 USD bankroll. The 2026-12-07 `Return` column is net over
the 100,000 USD base, so the `roi` values below are not comparable to it.

#### 10 s

| Arm | n | Net USD | Net USD 2026-12-07 | `roi` (raw) | Max DD USD | Turnover |
|---|---:|---:|---:|---:|---:|---:|
| `fixed_stake_1000` | 3,052 | −16,317.91 | 14,709.70 | −0.014454 | 41,897.37 | 11.289809 |
| `fixed_fraction_2pct` | 2,933 | −23,157.89 | 12,145.31 | −0.016461 | 64,570.88 | 14.068305 |
| `vol_only` | 2,956 | −36,147.52 | 353.58 | −0.026384 | 68,232.13 | 13.700413 |
| `ridge_model` | 2,809 | −7,854.40 | 8,884.37 | −0.005201 | 59,464.33 | 15.102338 |

#### 30 s

| Arm | n | Net USD | Net USD 2026-12-07 | `roi` (raw) | Max DD USD | Turnover |
|---|---:|---:|---:|---:|---:|---:|
| `fixed_stake_1000` | 3,052 | +8,066.35 | 27,926.01 | 0.006975 | 32,506.46 | 11.564224 |
| `fixed_fraction_2pct` | 2,865 | −14,171.89 | 9,421.36 | −0.009645 | 67,766.80 | 14.693516 |
| `vol_only` | 2,888 | −17,972.33 | 6,188.98 | −0.012334 | 67,212.36 | 14.571265 |
| `ridge_model` | 2,732 | −10,917.03 | −2,359.89 | −0.007041 | 72,210.27 | 15.505519 |

What changed from 2026-12-07:

- At 10 s all four arms are negative in v2. The ridge arm (−7,854.40 USD) is
  above fixed stake (−16,317.91 USD), which reverses the ordering in the
  2026-12-07 table. The 2026-12-07 statement that the fixed-stake arm finished
  positive at 10 s does not hold in v2.
- At 30 s only `fixed_stake_1000` is positive (+8,066.35 USD). The ridge arm
  (−10,917.03 USD) is below it.
- These are one five-month replay on one tape, before fees. They are not
  evidence that any arm is better or worse, and the negative R² still applies.

### Sigma exclusion

`inputs.sigma_reasons.insufficient_history` = 3,618 sigma values are set to
`None` and left out of the sigma map because the trailing history is
insufficient. `inputs.sigma_reasons.missing_tau` = 281,320 is a separate reason
key. The artifact has no signal-level key for these exclusions, so the number
of signals or trades affected is not available.

### Missing-sigma handling (owner decision 2026-12-13: unchanged)

Rows with a missing sigma are median-imputed as model features, with the
`sigma_missing` flag set to 1 (`backend/data/copy_trade/sizing_model.py:145`;
imputation in `_matrix` and `_medians`, lines 165-188). The volatility-only
control instead gives such rows `base_fraction` (`sizing_model.py:396-397`).
This is the registered model design. The owner decided on 2026-12-13 to keep
it; changing it would need a new registration and a re-run. The median is
taken from training months only, and the flag lets the model treat these rows
separately, so the imputed value is a model input, not a reported figure.

### Evaluation months and comparability (2026-12-13)

> Historical simulation output. Not evidence of profitability and not a trading recommendation. Fees are not available; every figure is before fees.

The v1 replay (2026-12-07) evaluates six months, 2026-01 to 2026-08
(`delays[*].oos_months` in `var/factors/copy_trade_sizing_model.json`). The v2
replay evaluates five, 2026-02 to 2026-08 (`delays[*].oos_months` in
`var/rerun_1211b/sizing_model/copy_trade_sizing_model.json`). **The two
sections are not directly comparable**: the 2026-12-12 totals are not a
like-for-like update of the 2026-12-07 six-month totals.

Cause, from `docs/COPY_TRADE_SIZING_MODEL_PREREGISTRATION_V2_2026-12-11.md`,
"Erratum 2026-12-13" (lines 41-58):

- A month is skipped when it has fewer than 6 prior months or fewer than 5,000
  training rows (`backend/data/copy_trade/sizing_model.py:290-302`). Training
  rows are prior-month trades that had settled before the test month started
  (`_settled_before`, `sizing_model.py:78-87`). Commit `ba84c6a` (2026-12-10)
  added that settlement filter.
- Cohort A, 10 s: 2026-01 has 6,668 prior-month rows, of which 4,065 settled
  before 2026-01 started. It is therefore skipped. The v1 run trained 2026-01
  on 6,418 rows, including trades that had not settled by the start of the
  month.
- Owner decision, 2026-12-13: keep the settlement filter. The registration JSON
  is unchanged (its digest is pinned); the erratum records the difference.

**Published v1 figures restricted to 2026-02..08.** The v1 artifact has per-month
values at `delays[d].arms[i].summary.monthly_path` (keys 2026-01 to 2026-08,
USD net, before fees). A total over 2026-02..08 is not an artifact key, so it
is **not available**; the per-month values are shown instead. The v2 values use
the same key in `var/rerun_1213/sizing_model/copy_trade_sizing_model.json`.
Cells are `v1 published / v2`, rounded to cents:

| Delay | Arm | 2026-02 | 2026-03 | 2026-04 | 2026-05 | 2026-08 |
|---:|---|---:|---:|---:|---:|---:|
| 10 s | `fixed_stake_1000` | 15,259.22 / 5,088.31 | 2,339.73 / −1,190.42 | −2,708.55 / −13,956.13 | −7,709.91 / −8,714.86 | −2,118.10 / 2,455.19 |
| 10 s | `fixed_fraction_2pct` | 8,220.56 / 14,967.87 | 4,234.78 / −6,677.98 | −4,438.01 / −24,184.70 | −15,446.31 / −13,272.22 | 4,818.99 / 6,009.14 |
| 10 s | `vol_only` | 7,903.44 / 8,383.47 | 1,420.59 / −3,563.99 | −4,948.57 / −23,596.95 | −20,008.28 / −18,540.21 | 1,896.05 / 1,170.17 |
| 10 s | `ridge_model` | 9,147.38 / 21,139.49 | 3,458.08 / 1,453.52 | −2,917.20 / −24,011.67 | −16,435.46 / −17,667.31 | 7,691.04 / 11,231.57 |
| 30 s | `fixed_stake_1000` | 13,872.29 / 10,175.02 | 7,429.37 / 11,698.57 | −789.00 / −12,286.33 | −8,121.39 / −9,126.34 | 2,208.56 / 7,605.42 |
| 30 s | `fixed_fraction_2pct` | 3,025.63 / 19,057.09 | 7,800.11 / −5,565.73 | −4,489.20 / −20,551.94 | −14,487.62 / −14,125.27 | −87.70 / 7,013.96 |
| 30 s | `vol_only` | 12,119.88 / 13,822.41 | 1,077.77 / −4,472.09 | −4,013.69 / −22,535.20 | −15,640.99 / −16,551.11 | 4,154.26 / 11,763.65 |
| 30 s | `ridge_model` | 3,571.36 / 31,127.00 | 7,599.19 / −11,970.61 | −3,462.92 / −21,054.09 | −14,332.91 / −17,179.81 | 3,583.84 / 8,160.49 |

The month-level differences are not attributable to the settlement filter
alone. The `fixed_stake_1000` arm takes no model input, so its changes come from
the trade input and code. The v1 trade input is
`inputs.trades_sha256` `sha256:d6802c45…` (`var/factors/copy_trade_entry_attribution_trades.parquet`,
85,057 rows, per RUN-C); the v2 input is `sha256:6cfa4f8f…` (87,404 rows). The
code also changed, from `generated_from.code_version` `f13c53fa…` (v1) to
`b0708df2…` (v2). The erratum states that neither the sigma change (`a0f2628`)
nor the larger input causes the 2026-01 skip; the settlement filter does.

### 2026-12-13 rerun (sizing model)

Command as in the 2026-12-12 section, with `--output
var/rerun_1213/sizing_model/copy_trade_sizing_model.json` and `--note
var/rerun_1213/sizing_model/copy_trade_sizing_model_note.md`. The run used code
`aaa8205` (`generated_from.code_version`). The registration digest is unchanged
(`registration_sha256` `sha256:e8a0dc16…`). Artifact SHA-256 `92dacf18…`; note
SHA-256 `7f5d4dd6…`.

The 2026-12-13 artifact reproduces the 2026-12-12 figures exactly. A leaf-by-leaf
comparison against `var/rerun_1211b/sizing_model/copy_trade_sizing_model.json`
finds four differing leaves and no others. Those four are
`generated_from.code_version` (`b0708df2…` → `aaa8205…`) and the three
`inputs.{trades,event_frame,membership}_path` strings, which the 2026-12-12
artifact did not record and the 2026-12-13 artifact records as run-worktree
paths. Model fields, `summary`, `counters` and `monthly_path` are identical,
including `delays[0].model.oos_r2` −0.008393, `delays[1].model.oos_r2`
−0.010473, and `delays[0].arms[0].summary.net_pnl_excl_fees_usd`
−16,317.908817.
