# Copy-trade edge v4 results: smooth skill distribution (g-model) and Bayes-FDR selection

> **2026-12-18 — g-model numbers are not estimates.** With `C0 = 0` the g-model has no finite best fit on
> these data. Its parameters run to infinity, so where the fit stops is arbitrary. On one fixture, the stopping
> point, and `share_above` with it, changed with the BLAS thread count alone: 0.165–0.213 against a truth of
> 0.149. Every test fixture diverges.
>
> `fit_gmodel_exact` now flags `diverged` whenever the fitted prior has grid mass exactly 0. A diverged fit is
> never converged, so its month publishes nulls. The free NPMLE alternative was already found not to converge
> on the tape (learning 2026-12-17).
>
> The g-model rows below are kept for the record; read them as not identified. Re-running v4 under the new rule
> is open.


> Historical simulation research only. Nothing here says a wallet or strategy is or will be profitable.
> Months 2026-01..05, 08 and 09 are revealed. `r4_skill_v4_gmodel` is a counted variant: 7 reveal rows in
> `var/edge/holdout_ledger.jsonl`. Every number here is exploratory.

Date: 2026-12-18.
- Code: `e275f67`, clean tree.
- Run: `var/edge/r4/3edaf8ec416e1f7c/`, generated 2026-12-17T09:09:49Z.
- Wall time 3 min 37 s, 3 workers, peak RSS 4.1 GB.
- Contracts: `edge.contracts.v4`, section "Edge v4" in `backend/data/copy_trade/edge/contracts.py`.
- Registration: `docs/edge/R4_registration.json`, amendments dated 2026-12-16 and 2026-12-17.

## 1. Why v4

The v3 two-group model classifies each wallet as "edge 0" or "edge μ̂ = 0.04". Its outputs disagreed with each other:
- Its own posteriors summed to 450–850 expected skilled wallets per month.
- Only 4–6 wallets crossed `p_skilled ≥ 0.5`.
- A wallet with a larger edge did not score higher.

Owner decisions, 2026-12-16:
- Model skill as a distribution g over the wallet shift δ.
- Report P(δ > 0.01 | data) per wallet; c = 0.01 per share, net of fee.
- Choose the skilled set by Bayesian FDR at q = 0.2.
- Run R4, R5 and R6.

## 2. Estimator: what was tried

| Attempt | Result |
|---|---|
| Free 201-point NPMLE by EM, then SQUAREM | Did not converge on 120k synthetic wallets with a median of 2 cells. The KKT gap stalled near 2.5e-4, and share_above drifted from 0.147 to 0.095 between cycles 200 and 700, at about 0.5 s per cycle. Exact row dedupe gave a 1.0× reduction, because p_eff is continuous. Abandoned. |
| Efron smooth log-spline g, df 5, C0 = 1 | Fast: 120k wallets in 9.7 s. Biased upward: a pure-null population gives share 0.37. |
| Grid df ∈ {8, 10, 12, 16, 20} × C0 ∈ {0, 0.1, 1} | Every C0 > 0 leaks a 0.26–0.38 share on nulls. C0 = 0 passes the null, sparse and powered fixtures at df 8, 10 and 16. The pre-declared rule F1–F5 found no candidate that passed all five. F1 was then amended (orchestrator decision, recorded): its N(0, 0.02²) null bulk made the truth unidentifiable. The rule then chose **df = 8, C0 = 0**. |

Known limits, measured on synthetic data (recorded in the registration and in contracts):
- On the powered two-point fixture the share is 0.258 against a truth of 0.20.
- A planted 3% of wallets at δ = 0.05, in sparse wallets (median 2 cells), is not detected: share ≈ 0.
- An unconverged month publishes null values. No month on real data was unconverged.
- The additive shift clips q at 1e-4 and 1 − 1e-4, so impossible edges keep a flat likelihood for favourite winners.

## 3. Real data (`r4_skill_v4_gmodel`)

All 19 skill months converged, in 20–48 BFGS iterations. Gate A is `not_available`, because the g-model has no π interval.

| Month | Wallets | share above 0.01 | μ (E[δ \| δ > 0.01]) | Σ p_skilled | p ≥ 0.5 | Bayes-FDR set (q = 0.2) |
|---|---|---|---|---|---|---|
| 2024-11 … 2025-02 | 2,050–14,339 | 0 | not available | 0 | 0 | 0 |
| 2025-03 | 19,083 | 0.068 | 0.020 | 1,295 | 1 | 1 |
| 2025-04 | 19,723 | 0.077 | 0.020 | 1,524 | 3 | 1 |
| 2025-05 | 21,080 | 0.068 | 0.019 | 1,441 | 2 | 1 |
| 2025-08 | 22,484 | 0.087 | 0.020 | 1,944 | 4 | 2 |
| 2025-09 | 24,012 | 0.086 | 0.019 | 2,062 | 3 | 2 |
| 2025-10 | 27,043 | 0.084 | 0.019 | 2,259 | 4 | 1 |
| 2025-11 | 31,811 | 0.049 | 0.017 | 1,569 | 1 | 0 |
| 2025-12 | 43,511 | 0.120 | 0.018 | 5,216 | 4 | 2 |
| **2026-01 … 2026-09** | 55,267–122,706 | **0** (2026-02: 1e-5) | not available (2026-02: 0.015) | ≤ 1.3 | **0** | **0** |

Source: `diagnostics.json`, fields `pi_by_month` and `fit_summary_by_month`.

In every 2026 month the fitted g is essentially a single point at about −0.0013/share (2026-03) to −0.0017/share (2026-09):
- Every wallet's posterior mean edge falls in a band about 0.0002 wide around that value.
- That includes wallets with 300–1,900 lots and raw edges of +0.15 to +0.37 (z ≈ 2–2.4).
- Their P(δ > 0.01) is between 1e-36 and 1e-10.
- In 2025 the mass above 0.01 sits at μ ≈ 0.019, just above the cut.

## 4. Open question that blocks R5 and R6

There are two readings, and this run does not separate them.
1. **The data shows almost no spread in skill.** A few hundred heavy wallets with z ≈ 2–3 is roughly the count chance produces. That agrees with R2, where no wallet survived FDR.
2. **The fit is stuck at a degenerate point.** A one-hot g makes every wallet's posterior equal to g, so the gradient is exactly zero and the stationarity test passes trivially. The real optimum might be spread out.

**Check to run next:** in one 2026 month, compare the marginal log-likelihood of the fitted spike against fits started from spread-out α. Use the same model, and also the v3 two-group optimum on the same cells. Only if the spike wins is reading 1 supported.

**Decision (owner, 2026-12-18):** R5 `r5_gmodel_bfdr` and R6 `r6_gmodel_bfdr` were **not run**. With an empty skilled set in every test month they would spend two counted reveals and produce no information. They remain registered but have no reveals.

## 5. Reproduce

```bash
uv run python scripts/edge_r4.py --registration docs/edge/R4_registration.json --out var/edge/r4 --likelihood exact --model gmodel --workers 3
```

This is a counted reveal. Read `var/edge/r4/3edaf8ec416e1f7c/` instead of re-running.
