# Copy-trade edge v3 results: exact skill likelihood, distortion recalibration, queue-aware maker bid

> Historical simulation research only. Nothing here says a strategy works, should be traded or will be
> profitable. Months 2026-01..05, 08 and 09 are revealed; every run below is a counted variant in
> `var/edge/holdout_ledger.jsonl` and every number is exploratory.

Date: 2026-12-16. Code: `6938389` (runs), registrations amended 2026-12-16 (`docs/edge/R4/R5/R6_registration.json`).
Contracts: `edge.contracts.v3` (section "Edge v3" in `backend/data/copy_trade/edge/contracts.py`).

## 1. Skill model: exact per-cell Bernoulli likelihood (R4 `r4_skill_v3_exact`)

What changed: v2 summarised each wallet by a precision-weighted mean edge with a Gaussian standard error built from
p(1−p). v3 scores each wallet × match × token cell exactly: y ~ Bern(clip(p_eff + δ)), p_eff = share-weighted
price + fee; δ ~ N(0, τ²) (null) or N(μ, τ²) (skilled), integrated on a 201-point grid over [−0.5, 0.5]. The null keeps
v2's definition (mean edge 0 after fee). Code: `skill_bayes.lot_cells`, `fit_two_group_exact`.

Known-answer coverage (registered acceptance: planted π inside the 90% HPD in ≥ 18/20 seeds;
`tests/data/test_edge_skill_bayes_exact.py::test_exact_pi_posterior_covers_planted_pi`, slow):

| Planted π | v2 (Gaussian) | v3 exact | Required |
|---|---|---|---|
| 0.0 | pass | 19/20 | 18/20 |
| 0.1 | 15/20 | **17/20** (xfail, recorded) | 18/20 |
| 0.3 | 14/20 | 19/20 | 18/20 |

The acceptance is **still not fully met** (π = 0.1 misses by one seed). It is closer than v2 on both failing values.

Real data (`var/edge/r4/30a377937875f98f/`, 1 h 14 min, 3 workers, peak RSS 4.1 GB). Gate A clear.

| Month | Wallets | π mean | π 90% HPD | μ̂ | near_zero | Wallets p_skilled ≥ 0.5 | v2 μ̂ |
|---|---|---|---|---|---|---|---|
| 2026-01 | 55,267 | 0.0153 | [0.005, 0.026] | 0.04 | false | 5 | 0.193 |
| 2026-02 | 67,398 | 0.0067 | [0.002, 0.011] | 0.04 | false | 5 | 0.386 |
| 2026-03 | 79,315 | 0.0085 | [0.003, 0.014] | 0.04 | false | 5 | 0.590 |
| 2026-04 | 91,897 | 0.0082 | [0.003, 0.013] | 0.04 | false | 6 | 0.464 |
| 2026-05 | 105,550 | 0.0053 | [0.002, 0.009] | 0.04 | true | 4 | 0.475 |
| 2026-08 | 117,523 | 0.0054 | [0.002, 0.009] | 0.04 | true | 5 | 0.438 |
| 2026-09 | 122,706 | 0.0051 | [0.002, 0.009] | 0.04 | true | 5 | 0.445 |

μ̂ falls from 0.19–0.59 to 0.04 per share, a plausible size. The price: very few
wallets cross `P_SKILLED_FLOOR` = 0.5 (4–6 per month against hundreds in v2), because a 0.04 edge needs many cells to
separate from the null. The largest shrunk own edge is ≈ 0.040.

### Floor sensitivity (R4 `r4_skill_v3_floor`, `var/edge/r4/5d77dde71faa7e68/`, 6 min)

Floor ≥ 20 lots and ≥ 3 matches. It excludes most wallets (51,490 of ~55k in 2026-01; 113,854 in 2026-09), counted in
`diagnostics.json` → `floor_counts_by_month`. Among kept wallets π = 0.040–0.097, μ̂ = 0.03–0.04, 6–13 wallets with
p_skilled ≥ 0.5 per month; Gate A clear, no month near zero. π is not comparable with the unfloored run (different
population).

## 2. R5 distortion recalibration (`r5_recal`, input = `r4_skill_v3_exact`, `var/edge/r5/r5_recal/`, 31 min)

What changed: κ grid upper bound 3600 → 21,600 s, a fitted scale β ≥ 0 on the skill prior mean (closed form with γ),
`kappa_at_edge` flags. prior_sd still comes from training residuals.

| Month | β | ρ_s | κ quiet | κ news | κ crowd | at edge |
|---|---|---|---|---|---|---|
| 2026-02 | 0.293 | 900 | 14.1 | 21,600 | 9.4 | news |
| 2026-03 | 0.231 | 19.1 | 11.5 | 21,600 | 6.3 | news |
| 2026-04 | 0.369 | 47.2 | 26.0 | 21,600 | 17.3 | news |
| 2026-05 | 0.387 | 59.2 | 31.9 | 21,600 | 21.2 | news |
| 2026-08 | 0.389 | 59.2 | 26.0 | 21,600 | 21.2 | news |
| 2026-09 | 0.395 | 74.3 | 26.0 | 21,600 | 21.2 | news |

Quiet and crowd absorption are now identified at 6–32 s. News κ still sits at the grid maximum (not identified: treat as
"≥ 6 h"). γ ≈ 0 as before.

Predicted vs realised gap per share, skilled events (n = 4,104, pooled test months; `note.md`):

| Delay (s) | Predicted | Realised | v2 predicted | Placebo realised |
|---|---|---|---|---|
| 1 | 0.0117 | 0.0138 | 0.368 | 0.0162 |
| 5 | 0.0175 | 0.0120 | 0.368 | 0.0156 |
| 15 | 0.0157 | 0.0103 | 0.367 | 0.0147 |
| 30 | 0.0129 | 0.0098 | 0.367 | 0.0136 |
| 60 | 0.0130 | 0.0104 | 0.365 | 0.0148 |
| 300 | 0.0201 | 0.0102 | 0.348 | — |
| 900 | 0.0206 | 0.0093 | 0.271 | — |

The skilled over-prediction falls from ~0.35 to ≤ 0.011 per share. Two caveats: (a) the placebo's realised gap
(≈ 0.015) is now as large as the skilled one, so with this skill set the skilled flag does not separate events by
realised gap; (b) the kickoff row has only 55 skilled events (realised 0.34), too few to read.

## 3. Queue-aware maker bid (R6 `r6_maker_queue`, on `r5_recal`, `var/edge/r6_maker_queue/`, 5 min)

Rule (owner 2026-12-16): join the back of the displayed bid queue at the entry price in the latest snapshot ≤ t_s
(age ≤ 6 h); taker SELL shares at the entry price consume the queue ahead, then ours (stake $10); a SELL below the entry
sweeps the level; entry ≥ best ask → `maker_marketable`; no snapshot → `maker_no_book`; both excluded, no fallback.

| Skilled maker rows | Count |
|---|---|
| maker_queue_full | 905 |
| maker_queue_partial | 59 |
| maker_queue_unfilled | 1,308 |
| maker_marketable (excluded) | 1,743 |
| maker_no_book (excluded) | 103 |
| total | 4,118 |

Live rows (2,272): fill rate 0.424, mean fill fraction 0.419, fill-weighted realised edge **−0.019/share**, adverse
selection (mean y − entry | filled minus | unfilled) −0.161. The v2 touch rule had reported fill rate 0.74 and
+0.028/share filled; with queue position and marketable bids removed, that arm does not hold up. 42% of skilled entries
are at or above the best ask in the as-of snapshot, i.e. a bid there would be a taker order, not a resting one.

R6 tests on this variant (exploratory; `results.json`): T0 fail (−0.0076, CI [−0.054, 0.040], 258 decisions);
T1 fail; T3 fail; T2a:copy_all_delay5 reported pass (0.065, CI [0.044, 0.087]) — one of many counted variants on revealed
months, not a finding.

Known limits (review, accepted): maker window truncated at month end when the next month's prints are not bound
(F3-005); queue fill threshold has no float tolerance (F3-002); null `shares` prints count as zero (F3-004).

## 4. Reproduce

```bash
uv run python scripts/edge_r4.py --registration docs/edge/R4_registration.json --out var/edge/r4 --variant r4_skill_v3_exact --likelihood exact --workers 3
uv run python scripts/edge_r4.py --registration docs/edge/R4_registration.json --out var/edge/r4 --variant r4_skill_v3_floor --likelihood exact --floor --workers 2
uv run python scripts/edge_r5.py --skill-v2 var/edge/r4/30a377937875f98f/skill_v2.parquet --registration docs/edge/R5_registration.json --out var/edge/r5/r5_recal --variant r5_recal --lag-s 0
uv run python scripts/edge_r6.py --r5-dir var/edge/r5/r5_recal --fixed-instant-dir var/edge/fixed_instant --registration docs/edge/R6_registration.json --out var/edge/r6_maker_queue --variant r6_maker_queue --maker-mode queue
```

Each run is a counted reveal; read the manifests rather than re-running.
