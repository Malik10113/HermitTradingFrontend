# Session master — Experiment B rolling-cohort pilot (2026-12-03)

> One objective: implement and run the **experiment B pilot** specified in
> [`P0B_V2_HANDOFF.md`](P0B_V2_HANDOFF.md) §8 — a rolling top-q% cohort rule,
> re-derived point-in-time, tested descriptively against `active_10k` and a
> same-size random control. Stop at the pilot: no verdict, no p-value.

## Status

**DONE, descriptive only.** Selector, `forward_returns` seam, pilot CLI and a
frozen protocol + results note are merged on `master`. The real tape was run
once (5m25s cold, 8.08 GiB peak; 1m49s warm, 7.1 GiB) and the artifact is on
disk under `var/factors/`. No verdict was produced and none may be quoted.

## Parallel run `1203-expb` (base `1e43b8d`)

Gate passed: three independently mergeable wave-1 atoms plus one composition
atom; frozen contracts stated verbatim in the briefs, so no skeleton file was
needed (the plan linter forbids a skeleton and its body sharing a path anyway).

| Atom | Commit | What landed |
|---|---|---|
| F1-DOC | `6448fbc` | Frozen protocol: `docs/EXPERIMENT_B_PILOT_2026-12-03.md` |
| F1-E2 | `41d46cb` | `forward_returns(..., cohort_names=None)` seam |
| F1-E1 | `4047b84` | `backend/data/factors/rolling.py` selector + turnover |
| F1-E3 | `7e587fc` | `scripts/rolling_cohort_pilot.py` + artifact writer |
| F1-DOC2 | `0672d17`, `c9329c5` | Descriptive results note + CHANGELOG |
| F1-FIX | `a4c6903` | Protocol truth fixes + `sources.markets/results` provenance |

Reviewer (clean context, `1e43b8d..HEAD`): **PASS**; three majors were the two
false protocol sentences and the mislabelled `sources.markets`, all fixed in
`a4c6903`. Accepted minors: silent gap-window skip (audited by
`settings.gap_decisions`), q-label rounding edge, zero-member turnover entering
`mean_turnover`, cache reuse guarded only by the forward provenance check.

## Contracts added

- `rolling.select_rolling_cohort(panel, *, q, metric="shrunk_roi", ...)` —
  per month, top `max(1, int(round(q*n)))` of the eligible pool; eligibility is
  active-within-31-days, ≥ 20 resolved markets, ≥ $10k cumulative notional;
  ties break on wallet.
- `rolling.select_random_cohort(...)` — same size/pool, blake2b over
  `(seed, month_index, wallet)`; independent of row order and metric values.
- `rolling.monthly_turnover(...)` — `1 - |prev ∩ cur| / |prev|`, null when the
  previous month is empty.
- `walkforward.forward_returns(..., cohort_names=None)` — custom boolean panel
  columns are unpivoted into cohorts; defaults are byte-identical to before.
- `scripts/rolling_cohort_pilot.py` — writes `rolling_cohort_pilot_v1` JSON with
  per-month and per-series rows; refuses to emit any verdict/p-value key.

## Pilot run (descriptive)

```bash
uv run python scripts/rolling_cohort_pilot.py --q 0.05 0.10 0.20 \
  --metric shrunk_roi --min-notional-usd 10000 --min-resolved-markets 20 \
  --horizon-months 2 --decision-delay-days 7 --burn-in-months 12 \
  --seed 20261201 --panel-cache var/factors/rolling_cohort_panel.parquet \
  --output var/factors/rolling_cohort_pilot.json
```

Data version `sha256:044734f0…808c5a`; panel 129,546 rows / 14,051 wallets /
27 months (2024-08 … 2026-10); burn-in 12 months; 15 evaluation months; 6 series
(3 q × rolling/random). Gap decisions: 2025-05 and 2026-05 → same-year Aug+Sep.
n = 11 paired months (2026-06/07 have an empty eligible pool in the off-season;
2026-09/10 have no realised window).

| q | cohort | mean diff vs `active_10k` (pp) | sd (pp) | power | MDE (pp) | mean size | turnover |
|---|---|---|---|---|---|---|---|
| 0.05 | rolling | +26.30 | 56.72 | 0.25 | 53.14 | 54.5 | 0.56 |
| 0.05 | random | +11.98 | 55.94 | 0.07 | 52.40 | 54.5 | 0.97 |
| 0.10 | rolling | +22.93 | 55.36 | 0.20 | 51.87 | 109.1 | 0.51 |
| 0.10 | random | +13.74 | 55.07 | 0.08 | 51.60 | 109.1 | 0.93 |
| 0.20 | rolling | +22.24 | 53.65 | 0.20 | 50.26 | 218.1 | 0.47 |
| 0.20 | random | +16.46 | 52.53 | 0.12 | 49.22 | 218.1 | 0.87 |

Read it as design information, not evidence: the rolling series sits above its
random control at every q, but 11 paired months give 0.20–0.25 power at the
observed spread. The random control has near-total turnover (~0.9), the rolling
cohort roughly half (~0.5). Full monthly tables are in the results note.

## Verification

- `scripts/test_domains.sh --all` → `passed=data indicators engine api frontend
  tooling; blocked=none; failed=none; skipped=e2e`.
- Targeted: `test_factors_rolling.py` 27 passed; `test_factors_walkforward.py`
  47 passed; `test_rolling_cohort_pilot.py` 11 passed.
- Artifact regenerated after `a4c6903`: series identical at displayed precision
  (max pre-rounding difference < 1e-12 pp); `sources.markets` now
  `sii/markets.parquet`, `sources.results` `results/polymarket_markets.parquet`.
- No `var/` artifact is committed; the panel cache and pilot JSON are gitignored.

## Open work / next steps

0. **Next spec is written:** [`EXPERIMENT_B_ADAPTIVE_Q_HANDOFF_2026-12-03.md`](EXPERIMENT_B_ADAPTIVE_Q_HANDOFF_2026-12-03.md)
   defines the adaptive-q test (q chosen per month from closed forward windows, 12-month
   warm-up, ≥ 6 closed months). The pilot is a comparator only there. Its trail learning is
   `.trail/learnings/2026-12-03-adaptive-q-test-choose-q-only-malik10113.md`.
1. **Freeze a verdict specification** (one q, metric, evaluation window) as a
   new pre-registered JSON + note with one hash — only when a genuine
   future-month out-of-sample window exists (2026-11 onward). Do not reuse this
   pilot's p-value-free numbers as a test.
2. The pilot's power ceiling is the binding constraint (n = 11, power ≈ 0.25).
   The handoff's wallet-level within-month estimator (month fixed effects,
   wallet-clustered SEs, winsorized ROI) remains the higher-power route and is
   not implemented.
3. 2026-06/07 have a zero eligible pool (off-season inactivity), not missing
   data; a future freeze must keep them explicit nulls.
4. `e2e` was skipped by the operator default in every gate; no UI changed.
5. The fixed A2/A3 placebo result remains the secondary benchmark only.

## Artifacts (gitignored)

- `var/factors/rolling_cohort_panel.parquet` (4.7 MB panel cache)
- `var/factors/rolling_cohort_pilot.json` (24 KB pilot artifact)
- Run ledger/reports: `/tmp/opencode/parallel/1203-expb/`
