# R5 note: event table, market picture per delay, distortion model

> Historical simulation research only. Nothing here says a strategy is or will be profitable. R5 makes no
> trading decision and no verdict; it is calibration. Months 2026-01..05, 08 and 09 are revealed, so every
> result is exploratory and counted as a variant in the holdout ledger.

Registration: `docs/edge/R5_registration.json` (hash `sha256:6d75817a00b8207f6ece89d4aa1e0182945ff0043adc42d1b101ce3c29ec1225`).
Variant `r5_picture`, observation lag 0 s (`C.ESPN_OBSERVATION_LAG_S` = 0, owner default for research).
Code `5742dbafc4fb6ec303caa1b7d15bfc0dc2e7c1b3`, dirty = false. Layer version
`sha256:8560f3c98b93996d337ed0cd601d99b6747b643a9f6fdd17a7ce48e9c625bcd7`. Skill input:
`var/edge/r4/e527f685de02c47d/skill_v2.parquet` (R4 `r4_skill_v2b`, see `docs/edge/R4_note.md`).
Artifacts: `var/edge/r5/r5_picture/` (`manifest.json`, `note.md`, `calibration.json`, `gap_curve.json`,
`events/`, `picture/`, `distortion/`).

R4 acceptance was not met, so the skilled flag that R5 uses (`P_SKILLED_FLOOR` = 0.5) rests on a posterior
whose coverage check failed. Every R5 number inherits that weakness; §5 shows where it matters.

## 1. Event counts per month

Source: `var/edge/r5/r5_picture/manifest.json` → `per_month`.

| Month | All buys | Skilled | Placebo | Unmatched | Kept | Picture rows |
|---|---|---|---|---|---|---|
| 2026-01 | 159,865 | 2,466 | 2,452 | 154,947 | 4,918 | 38,800 |
| 2026-02 | 134,601 | 2,224 | 2,224 | 130,153 | 4,448 | 35,332 |
| 2026-03 | 125,029 | 965 | 965 | 123,099 | 1,930 | 15,210 |
| 2026-04 | 151,084 | 677 | 677 | 149,730 | 1,354 | 10,596 |
| 2026-05 | 161,239 | 498 | 498 | 160,243 | 996 | 7,664 |
| 2026-08 | 65,638 | 58 | 58 | 65,522 | 116 | 832 |
| 2026-09 | 71,631 | 328 | 328 | 70,975 | 656 | 5,080 |

"Kept" is the skilled events plus their matched placebos. "All buys" is every taker buy in the month; no cap was
applied (`max_events_per_month` = null). Skilled counts fall from 2,466 in 2026-01 to 58 in 2026-08. The cause is not analysed here.

## 2. Walk-forward distortion fits

Source: `manifest.json` → `fits`. Each month is fitted only on earlier months (no in-month fitting).

| Month | Training months | n_train | γ | ρ_s | σ | κ_s (quiet / news / crowd) |
|---|---|---|---|---|---|---|
| 2026-01 | none (first month) | — | — | — | — | — |
| 2026-02 | 2026-01 | 38,786 | −2.9e-06 | 900 | 0.266 | 3600 / 2390.5 / 3600 |
| 2026-03 | 01, 02 | 74,104 | −1.1e-05 | 900 | 0.259 | 3600 / 3600 / 3600 |
| 2026-04 | 01–03 | 89,314 | −1.8e-05 | 900 | 0.273 | 3600 / 3600 / 3600 |
| 2026-05 | 01–04 | 99,910 | −1.9e-05 | 900 | 0.323 | 3600 / 3600 / 3600 |
| 2026-08 | 01–05 | 107,476 | −1.2e-05 | 900 | 0.341 | 3600 / 3600 / 3600 |
| 2026-09 | 01–05, 08 | 108,210 | −1.2e-05 | 900 | 0.352 | 3600 / 3600 / 3600 |

Reading the fit: κ_s (seconds) is the absorption time scale per moment type and sits at **3600 s in almost every
fit, the grid maximum** (2026-02 news is the only exception, 2390.5). γ is numerically zero. ρ_s is 900 s. So the
model says the market absorbs a move slowly and nearly the same way for every moment type; the upper bound on κ
is binding, which means the fitted absorption is not identified inside the grid. Treat κ as "at least about an
hour", not as an estimate.

## 3. Realised versus predicted gap by delay

Source: `var/edge/r5/r5_picture/note.md` (table "Realised vs predicted gap by delay") and
`var/edge/r5/r5_picture/gap_curve.json` (`by_delay`). Gap = Y − price at the delay, per share. Pooled over the
seven revealed months.

| Delay (s) | Skilled n | Skilled predicted | Skilled realised | Placebo n | Placebo predicted | Placebo realised |
|---|---|---|---|---|---|---|
| 1 | 4,738 | 0.368 | 0.0220 | 4,729 | 0.0068 | −0.0054 |
| 5 | 4,738 | 0.368 | 0.0219 | 4,729 | 0.0067 | −0.0055 |
| 15 | 4,738 | 0.367 | 0.0215 | 4,729 | 0.0065 | −0.0059 |
| 30 | 4,738 | 0.367 | 0.0211 | 4,729 | 0.0064 | −0.0060 |
| 60 | 4,738 | 0.365 | 0.0203 | 4,729 | 0.0051 | −0.0070 |
| 300 | 4,738 | 0.348 | 0.0202 | 4,729 | 0.0067 | −0.0063 |
| 900 | 4,738 | 0.271 | 0.0194 | 4,729 | 0.0075 | −0.0050 |
| kickoff | 4,107 | 0.078 | 0.0192 | 4,104 | 0.0014 | −0.0022 |

Two findings, both stated as recorded:

- **Skilled events: the distortion model is miscalibrated.** It predicts a gap of about 0.37 per share at 1–60 s;
  the realised gap is about 0.022. The over-prediction is about 0.35 per share, roughly 17 times the realised
  value. The cause is most likely R4's inflated μ̂ (`docs/edge/R4_note.md` §3): the model's prior mean for the
  skilled group's edge is set by that μ̂. This is a hypothesis about the cause, not a tested one.
- **Placebo events: predicted and realised gaps have opposite signs.** The placebo predicted gap is +0.005 to
  +0.008; the realised gap is −0.005 to −0.007. The magnitudes are small, but the sign is wrong, so the placebo
  is not calibrated either.

The 90% interval checks, by month, moment type and phase, are in `calibration.json` (`by_month`, `pooled`), with
a `pred_in_ci90` flag per bin. Example: the highest-prediction crowd bin in 2026-02 has a predicted gap of 0.325 and a realised
gap of 0.133, and its interval does not contain the prediction (`pred_in_ci90` = false). This note does not
reduce the bins to one coverage number, because the artifact does not carry one.

## 4. Calibration status

`manifest.json` → `calibration_status` = `evaluated`. The status means the checks ran. It does not mean the model
passed them: §3 shows that it did not.

## 5. Why R6 uses fixed delays as well as the chosen delay

R6 decides on these predictions. For skilled events they are 0.27–0.37 per share at 1–900 s, against thresholds θ of
0.017–0.050 (`docs/edge/R6_note.md`), so the threshold rarely separates events and the rule effectively buys. The
predictions also do not discriminate between delays: the realised gap is nearly flat from 1 s to 60 s (0.0220 to
0.0203). R6 therefore reports the fixed-delay arms alongside the chosen-delay verdict.

## 6. Lag-12 variant (`r5_picture_lag12`, counted variant)

Source: `var/edge/r5/r5_picture_lag12/note.md` and `manifest.json` (ESPN observation lag 12 s, the market-reaction
p95 proxy from `docs/EVENT_SOURCE_LATENCY.md`; same skill set, months and events as lag 0).

| delay | group | mean predicted (lag 12) | mean predicted (lag 0) | mean realised |
|---|---|---|---|---|
| 1 | skilled | 0.368283 | 0.368222 | 0.0219673 |
| 5 | skilled | 0.367901 | 0.367981 | 0.0218516 |
| 60 | skilled | 0.365415 | 0.365301 | 0.020298 |
| 300 | skilled | 0.350799 | 0.34824 | 0.0201652 |
| 900 | skilled | 0.281751 | 0.271187 | 0.0194348 |
| 1 | placebo | 0.00654197 | 0.00677611 | -0.00543106 |
| 60 | placebo | 0.00514021 | 0.00513453 | -0.00700698 |
| kickoff | skilled | 0.0882101 | 0.0784067 | 0.0191787 |

Realised gaps are identical by construction (the lag changes only which ESPN events are visible to the fair-value
roll-forward). Predicted gaps move by less than 0.011 per share at every delay, so the 12-second lag does not
change the R5 reading: the distortion model stays miscalibrated for skilled events under either lag.

## 7. Open items

- The registration mentions `trail_flow` as a feature. That was flagged for review against the 2026-12-10 learning
  (`ledger.followups`); not changed here.
- Picture identity `price_at − price_before = clock_drift + news_jump + footprint + residual` holds by construction
  in the code (`docs/COPY_TRADE_EDGE_NEXT_STEPS_ROADMAP.md` §4); this note does not re-verify it on the artifact.

## 8. Reproduce

```bash
uv run python scripts/edge_r5.py --skill-v2 var/edge/r4/e527f685de02c47d/skill_v2.parquet \
  --registration docs/edge/R5_registration.json --out var/edge/r5/r5_picture --variant r5_picture --lag-s 0
```

Each run is a counted reveal. Do not re-run to check a number; read `manifest.json`.
