# R4 note: skill v2 (two-group empirical Bayes)

> Historical simulation research only. Nothing here says a wallet, strategy or market is or will be
> profitable. Every number below is copied from an artifact named next to it. Months 2026-01..05, 08 and
> 09 are revealed; every run of R4 is a counted variant and results on them are exploratory.

Registration: `docs/edge/R4_registration.json` (hash `sha256:49097365423323a47a366ddf1521d73e0d51b47913f16b499bed4315391a3f56`).
Roadmap: `docs/COPY_TRADE_EDGE_NEXT_STEPS_ROADMAP.md` §2 (phase A). Summary: `docs/COPY_TRADE_EDGE_V2_RESULTS.md`.

## 1. What was run

| Variant | Artifact dir | Model | Status |
|---|---|---|---|
| `r4_skill_v2` | `var/edge/r4/ad4bc0952c437847/` | Original two-group fit. Skilled group was not tied to the same τ as the dispersion group, so the fit put μ̂ = 1e-6 in every month. **The skilled group was in fact a dispersion group: a bug.** Kept as a counted variant. | superseded |
| `r4_skill_v2b` | `var/edge/r4/e527f685de02c47d/` | Corrected model: common τ in both groups, μ ≥ 0.01 per share (one tick), π posterior integrating over μ and τ. Outputs `pi.parquet`, `skill_v2.parquet`, `diagnostics.json`, `manifest.json`, `note.md`. | current |
| `r4_binned_check` | scratch run, `/tmp/opencode/parallel/1215-0301/scratch/r4_binned/` | `v2b` with equal-width likelihood-ratio binning of the lots | check only; see §5 |

Run facts (from `var/edge/r4/e527f685de02c47d/manifest.json`): code sha `9b100220586a02b0240dbf6560512a21923e2b02`,
dirty = false; seed 20261215; prior (1, 1); wash filter off (`wash: false`); Kyle variant off (`kyle_status: off`);
`burnin_months` 3; `excluded_months` `2026-10`; generated 2026-12-15T16:07:20Z. Months processed 2024-08 .. 2026-09
(22 months); skill months from 2024-11 (19 months). Runtime 4,993 s, peak 3.5 GB (ledger `runs.r4b_full`).

## 2. Acceptance: not met

The registered acceptance check is known-answer coverage: a planted π must fall inside the posterior's 90% HPD
interval in at least 18 of 20 synthetic runs. The corrected model reaches:

| Planted π | Coverage | Required |
|---|---|---|
| 0.1 | 15 / 20 | ≥ 18 / 20 |
| 0.3 | 14 / 20 | ≥ 18 / 20 |

Source: the xfail reason in `tests/data/test_edge_skill_bayes.py` (lines ~40–47), which records the measured
values. The test is marked `xfail` (strict = false), so it is reported, not silently skipped. **R4 acceptance is
not met.** The orchestrator recorded this and continued (`ledger.orchestrator_decisions`), per the owner's
instruction to continue through stop gates.

Hypothesis, not established: the μ̂ values in 2026 are too large (see §3) because the Gaussian approximation to
the lot-level likelihood fails for wallets with only a few longshot lots. Bernoulli outcomes with a price near
zero give a skewed, discrete likelihood that a normal approximation does not capture. An exact binomial or
beta-binomial likelihood, or a minimum lot count, would test this. Not yet run.

## 3. Skilled share by month (`r4_skill_v2b`)

Source: `var/edge/r4/e527f685de02c47d/diagnostics.json` → `pi_by_month` (values rounded to 4 d.p.).

| Month | Wallets | Units | π mean | π 90% HPD | μ̂ | near zero |
|---|---|---|---|---|---|---|
| 2024-11 | 2050 | 3687 | 0.0385 | [0.0000, 0.1240] | 0.0100 | no |
| 2024-12 | 3673 | 6753 | 0.0095 | [0.0030, 0.0160] | 0.0100 | no |
| 2025-01 | 9970 | 20941 | 0.0053 | [0.0020, 0.0090] | 0.0100 | yes |
| 2025-02 | 14339 | 30925 | 0.0052 | [0.0020, 0.0080] | 0.3089 | yes |
| 2025-03 | 19083 | 41261 | 0.0056 | [0.0040, 0.0080] | 0.3466 | yes |
| 2025-04 | 19723 | 43432 | 0.0054 | [0.0030, 0.0070] | 0.3407 | yes |
| 2025-05 | 21080 | 48447 | 0.0050 | [0.0030, 0.0070] | 0.3356 | yes |
| 2025-08 | 22484 | 53029 | 0.0054 | [0.0030, 0.0070] | 0.2956 | yes |
| 2025-09 | 24012 | 58406 | 0.0047 | [0.0030, 0.0060] | 0.2548 | yes |
| 2025-10 | 27043 | 71989 | 0.0041 | [0.0030, 0.0060] | 0.0675 | yes |
| 2025-11 | 31811 | 87671 | 0.0049 | [0.0030, 0.0060] | 0.3786 | yes |
| 2025-12 | 43511 | 125254 | 0.0114 | [0.0080, 0.0140] | 0.1619 | no |
| 2026-01 | 55267 | 187907 | 0.0086 | [0.0070, 0.0110] | 0.1926 | no |
| 2026-02 | 67398 | 240864 | 0.0110 | [0.0100, 0.0120] | 0.3863 | no |
| 2026-03 | 79315 | 292853 | 0.0157 | [0.0140, 0.0170] | 0.5899 | no |
| 2026-04 | 91897 | 350877 | 0.0157 | [0.0150, 0.0170] | 0.4636 | no |
| 2026-05 | 105550 | 415849 | 0.0150 | [0.0140, 0.0160] | 0.4751 | no |
| 2026-08 | 117523 | 483832 | 0.0149 | [0.0140, 0.0160] | 0.4382 | no |
| 2026-09 | 122706 | 504080 | 0.0145 | [0.0140, 0.0160] | 0.4446 | no |

The 2026 skilled share is 0.9%–1.6% of wallets. The skilled group's μ̂ of 0.19–0.59 per share in 2026 is what
§2 flags as suspicious: a skilled wallet that earns 0.4 per share on its lots is not plausible for a liquid
market, which points at the estimator rather than the wallets.

Earlier variant `r4_skill_v2` (`var/edge/r4/ad4bc0952c437847/diagnostics.json`): μ̂ = 0.0000 (1e-6) in every
month, and π mean 0.034–0.089 across months. Because the skilled group there was a dispersion group, its π is
not a skilled share and is not used for any decision.

## 4. Gate A

Rule (`manifest.json` → `gate.gate_a_rule`): gate A trips iff every skill month has π 90% HPD upper below
`PI_NEAR_ZERO_UPPER` = 0.01. Result in `r4_skill_v2b`: **clear**. Months with near-zero π: 2025-01 .. 2025-05,
2025-08 .. 2025-11 (9 of 19). The 2024-11, 2024-12, 2025-12 and all 2026 skill months are not near zero. Gate A
is recorded, not a stop, under the owner's instruction.

## 5. Binning check (opt-in, not the default)

Scratch run `r4_binned_check`: equal-width likelihood-ratio binning of lots, compared with the exact run on the
same months. Recorded in `ledger.runs.r4_binned_check` and in commit `fa0389b`:

- π mean moved by up to 0.010 between binned and exact fits.
- near-zero flag flipped in 5 of 19 skill months.
- 634 wallets crossed the `P_SKILLED_FLOOR` of 0.5.

Equal-width bins fail on real wallet data because the longshot tail has few lots in wide bins. Binning is
therefore opt-in; the default is the exact fit. Parallel month fits were kept: their outputs are identical to
the serial run within tolerance (`commit 3d38492`).

## 6. Calibration of P(skilled) against own edge

Source: `diagnostics.json` → `calibration_p_skilled` (match-clustered 95% CI). Own edge is the wallet's raw mean
of y − price − fee per share in the month, grouped by the decile of P(skilled) at the start of the month.

- The ledger records an out-of-sample own edge of 0.021 for the top decile and 0.0035 for the bottom decile
  (`ledger.runs.r4b_full`; the ledger does not record how these were pooled).
- Decile 0 lots in 2026-01: own edge 0.0088, CI [−0.0075, 0.0239] (n = 85,489 lots, 205 clusters).
- Decile 9 lots in 2026-01: own edge 0.0390, CI [−0.1648, 0.2698] (n = 2,349 lots, 102 clusters). Wide, as the
  top decile holds few clusters.
- Decile 1 lots in 2026-01: own edge 0.1119, CI [0.0533, 0.1757] (n = 1,052, 115 clusters), and decile 0 lots
  in 2026-02: 0.0225, CI [0.0007, 0.0442]. Both CIs exclude zero on the positive side. These are a few of the
  ~80 month × decile bins shown; they are not pre-registered findings and nothing is decided on them.

## 7. What R4 does and does not show

- It does show that the dispersion bug in the first variant is removed by a common τ (μ̂ no longer 1e-6 in
  every month), and that the run completes on all 22 months with Gate A clear.
- It does not meet its own coverage acceptance (§2). Its π and μ̂ in 2026 are not reliable enough to set a
  skilled set by themselves. The skilled-event flag used by R5 and R6 (`P_SKILLED_FLOOR` = 0.5 of the
  per-wallet posterior) is therefore a registered construction, not a validated classifier.
- Not computed: `r2_skilled_set_comparison` = `not_available` (`diagnostics.json`).

## 8. Reproduce

```bash
uv run python scripts/edge_r4.py --registration docs/edge/R4_registration.json --out var/edge/r4 \
  --variant r4_skill_v2b
```

The parameters actually used are recorded in `var/edge/r4/e527f685de02c47d/manifest.json` (`params`). Each run of a
variant is a counted reveal in the holdout ledger, so do not re-run it to "check" a number.
