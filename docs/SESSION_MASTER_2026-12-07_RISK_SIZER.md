# Session master — 2026-12-07 two-stage risk sizer

## Goal

Replace the failed return-prediction model with a risk-based sizer: fractional
Kelly from a wallet-calibrated probability as Stage 1, then a volatility and
liquidity risk overlay as Stage 2. The 5 % signal-notional cap stays removed.

## Gate

One indivisible atom: the registration, module, runner, artifact and note form
one study. Fewer than two independently mergeable atoms, so no worktree
dispatch. `defer` was not active; implemented directly.

## Finding

**The risk-based sizer loses, and the overlay makes it worse.**

| 10 s arm | Return | Max DD |
|---|---:|---:|
| Fixed 1,000 USD | +14.71 % | 22,219.64 |
| Fixed 2 % | +12.15 % | 18,823.68 |
| Vol-only | +11.70 % | 28,719.76 |
| Kelly only | −1.29 % | 44,018.25 |
| Kelly + overlay | −15.14 % | 46,711.99 |

| 30 s arm | Return | Max DD |
|---|---:|---:|
| Fixed 1,000 USD | +27.93 % | 16,037.55 |
| Fixed 2 % | +9.42 % | 19,321.37 |
| Vol-only | +16.16 % | 25,380.36 |
| Kelly only | −2.80 % | 48,668.51 |
| Kelly + overlay | −30.75 % | 69,523.83 |

The Kelly stage skipped 2,252 / 2,349 signals as no-edge and still lost. Mean
`q` was ~0.52; 52–54 % of signals had `q <= price`. The overlay scaled a
negative-edge book and concentrated exposure in the wrong trades.

## Data-coverage correction

The first dry run showed `time_to_scheduled_end_s` is null for **all 85,057**
rows (`no_scheduled_end_source`). The registration was corrected before the
accepted run to a fixed 60-minute risk horizon and a volatility × liquidity
overlay, with no invented time-to-end. The fixed horizon cancels in the
prior-median ratio, so it does not affect the fractions.

Sigma was missing for ~39 % of signals (1,944 / 1,932); those use overlay 1.0
and are counted.

## Shipped

| Path | Role |
| --- | --- |
| `docs/copy_trade_risk_sizer_preregistration_2026-12-07.json` | frozen registration, `sha256:20ea837c…76ce` |
| `docs/COPY_TRADE_RISK_SIZER_PREREGISTRATION_2026-12-07.md` | Stage 1/2 definitions, fixed horizon, limits |
| `backend/data/copy_trade/risk_sizer.py` | hierarchical q, fractional Kelly, overlay |
| `scripts/copy_trade_risk_sizer.py` | pinned runner + note |
| `tests/data/test_copy_trade_risk_sizer.py` | 10 offline tests |
| `tests/groups.json` | new `risk-sizer` group |
| `docs/COPY_TRADE_RISK_SIZER_RESULTS_2026-12-07.md` | results |

## Decisions

| Decision | Why | Rejected |
| --- | --- | --- |
| Hierarchical q: wallet → pool → price | Small samples are pulled to the pool, thin pools to price | Raw wallet win rate or simple price shrinkage |
| 0.25 × Kelly | Fractional Kelly bound; fixed before the run | Full Kelly |
| Skip when q <= price | Kelly says no bet; honest | Flooring every signal to a minimum |
| Fixed 60-minute horizon, no time term | The data has no scheduled-end source | Inventing time-to-end |
| Keep cap removal | Same capacity assumption as the prior sizing study | Restoring the 5 % cap mid-study |
| Report beside fixed/vol controls | Isolates the two-stage design | Only Kelly vs overlay |

## Measured

- `--group risk-sizer` 10 passed.
- Real run exit 0; artifact `6b31a080…c57c`, note `949d4e2a…552e`; reruns
  byte-identical.
- q: mean ~0.52, no-wallet-history 5.1 %, mean wallet n ~202.
- `--all` green (`data indicators engine api frontend tooling`, exit 0,
  `e2e` skipped as unconfigured).

## Limits

- Six OOS months, one tape, before fees; realised equity only.
- `q` is a wallet win-rate proxy, not a calibrated settlement probability.
- Sigma missing for ~39 % of signals; overlay neutral there.
- Cap removal is a capacity assumption, not a measured improvement.
- One two-stage design and four controls; no hypothesis test.

## Follow-ups (new registrations)

- A calibrated settlement probability would need a different data source or a
  formal calibration study; the win-rate proxy is not enough.
- A risk overlay cannot rescue a negative-edge baseline; do not add more
  overlay layers to this one.
- More out-of-sample data is the clean next step if the line continues.

## Session boundary

Complete after the docs push. Start a fresh session for a different question.

## Follow-up: full delay stack

The two-delay study was a scope choice. A new registration
(`sha256:296c3628…d6a5`) repeats the same design at 0, 1, 5, 10, 15, 20 and
30 s; 0/1 are identical by whole-second timestamps. Every delay is reported.

| Delay | Fixed 1k | Fixed 2 % | Kelly | Kelly + overlay | Vol-only |
|---:|---:|---:|---:|---:|---:|
| 0/1 s | +28.69 % | +23.34 % | +6.84 % | −14.82 % | +7.26 % |
| 5 s | +17.37 % | +3.13 % | −17.67 % | −30.89 % | +1.07 % |
| 10 s | +14.71 % | +12.15 % | −1.29 % | −15.14 % | +11.70 % |
| 15 s | +19.20 % | +29.89 % | +24.71 % | +3.96 % | +19.71 % |
| 20 s | +28.56 % | +29.54 % | +25.73 % | +14.86 % | +20.78 % |
| 30 s | +27.93 % | +9.42 % | −2.80 % | −30.75 % | +16.16 % |

Findings: the two-delay result was not representative; Kelly-only changes sign
by delay. The overlay is negative at four delays and never has the smallest
drawdown. Fixed sizing is the only family positive at every delay. No delay is
selected as best. Artifact `fd70a82c…c2fb`, note `e7d233a9…a9ad`; 11 tests;
reruns byte-identical.
