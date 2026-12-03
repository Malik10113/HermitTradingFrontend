# Session master — Experiment C consistent-wallet walk-forward (2026-12-03)

## Objective

Implement the latest handoff,
[`EXPERIMENT_C_CONSISTENT_WALLET_HANDOFF_2026-12-03.md`](EXPERIMENT_C_CONSISTENT_WALLET_HANDOFF_2026-12-03.md):
a **consistency-first wallet selector** over `active_10k`, tested by an
expanding-window walk-forward from **2025-04** through **2026-08** with a
six-month startup (`2024-10 … 2025-03`). This is a research result, not a live
strategy.

## Parallel gate

Multi-worktree dispatch was **not** used. The gate failed on:

1. **Condition 4** — the acceptance harness (the tests for this new subsystem)
   is part of the deliverable and cannot be frozen before dispatch.
2. **Condition 2** — the serial spine (frozen preregistration + module contract
   + acceptance tests) is the majority of the work, not under ~40%.

`defer` was not active, so the work was implemented in the main checkout in the
master session, per the skill's fallback. No executor worktrees were created;
the run ledger is at
`/tmp/opencode/parallel/expc-consistency-2026-12-03/ledger.json`.

## Frozen specification

- Note: [`EXPERIMENT_C_CONSISTENT_WALLET_PREREGISTRATION_2026-12-03.md`](EXPERIMENT_C_CONSISTENT_WALLET_PREREGISTRATION_2026-12-03.md)
- Machine-readable: [`experiment_c_consistency_preregistration.json`](experiment_c_consistency_preregistration.json)
- Canonical SHA-256: `d799e4c53f8782f822385393044e41b3fa4271622b12e51c7589dbd05c23617d`
- Registered before the implementation and the run. **A change is a new
  registration with a new hash.**

## Method

- **Monthly return** from the panel's cumulative fields, consecutive months
  only:
  `roi(t) = Δcum_pnl_usd / Δcum_notional_usd` when the month indexes are
  consecutive and the notional delta is positive. First observed month and the
  first month after a gap are skipped; a zero notional delta is skipped. Never
  zero-filled.
- **Statistics** over `2024-10 .. t`: active months, positive share, median,
  mean, sample sd, downside deviation
  `sqrt(mean(min(roi, 0)^2))` floored at `0.01`.
- **Eligibility**: `active_10k` at `t`, `active_months >= 4`, positive share
  `>= 0.60`, median `> 0`. **Primary score** =
  `median / max(downside, 0.01)`; top 20, wallet ascending tie-break.
- **Forward**: next 2 trading months, 7-day delay, gap-aware
  (`2025-05 → 2025-08, 2025-09`; `2026-05 → 2026-08, 2026-09`; otherwise
  contiguous). Baseline: all `active_10k` at the same `t`.
- **Control**: 1,000 matched random subsets of the baseline without
  replacement, seed `20261203`, size = measured cohort count.
- **Evaluation months**: 13 — `2025-04, 2025-05, 2025-08, 2025-09, 2025-10,
  2025-11, 2025-12, 2026-01, 2026-02, 2026-03, 2026-04, 2026-05, 2026-08`.
  `2025-06/07`, `2026-06/07`, `2026-09/10` excluded by rule.

## Result (from `var/factors/walkforward_consistency.json`)

Data version
`sha256:044734f0ce390844356a68730eaa27bbaab7e424297e50b022c01e8aca808c5a`.

- **Primary aggregate**: 13 months, mean **+30.67 pp**, sd 49.76 pp,
  Newey–West lag-1 t **2.589**, power at α = 0.05 **0.517**, MDE **42.11 pp**.
- **Matched random control**: observed 30.67 pp; placebo mean 0.02 pp,
  q97.5 **23.64 pp**, two-sided share **0.0060**.
- **Drop-largest month**: **+18.25 pp** (12 months).
- **Exclude 2026-08**: +33.96 pp (12 months).
- **Notional-weighted**: **+5.50 pp** (13 months).
- **Secondary cuts**: K=10 +40.76 pp; K=50 +21.83 pp; min-6 history +27.07 pp;
  median score +30.95 pp; mean − 0.5·sd +27.83 pp.
- **Concentration** (row-level absolute forward PnL): top wallet **30.2%**,
  top month **35.8%**.
- **Turnover** of the primary 20: 40%–80% month over month.
- **Monthly path** is dominated by **2026-01 (+179.71 pp)**; other notable
  months: 2025-12 −12.30 pp, 2026-04 −11.85 pp, 2026-08 −8.79 pp. The note
  carries the full table.
- **Gate**: `meets_scoping_gate` under the pre-declared checks. This is a
  scoping result, **not** a profitability, significance, effectiveness or
  tradeability claim.

## Landed commits

| Commit | Content |
|---|---|
| `259fdf6` | frozen preregistration (note + JSON) |
| `7b0ec41` | `consistency.py`, runner, tests, domain mapping |
| `c22bdd3` | placebo aggregate scale fix + regression tests |
| `020e4b9` | first committed result note |
| `74edea2` | concentration normalisation, strict gap overrides, membership recording |
| `7022aab` | regenerated result note |
| `e1e5e07` | deterministic note ordering (sorted variant table) |

## Files

- `backend/data/factors/consistency.py` — statistics, selection, gap merge,
  metrics, placebo, concentration, gate.
- `scripts/walkforward_consistency.py` — CLI, artifact writer, note generator.
- `tests/data/test_factors_consistency.py` — arithmetic, floors, PIT, nulls,
  determinism, placebo scale, concentration.
- `tests/data/test_walkforward_consistency.py` — monthly-return derivation,
  gap merge/refusal, artifact schema, note, prereg hash.
- `scripts/test_domains.sh` — data-domain mapping for the new script/tests.
- `docs/EXPERIMENT_C_CONSISTENT_WALLET_RESULTS_2026-12-03.md` — artifact-rendered
  result note.
- Artifact: `var/factors/walkforward_consistency.json` (gitignored).

## Verification

- `uv run pytest tests/data/test_factors_consistency.py tests/data/test_walkforward_consistency.py -q`
  → 22 passed.
- Clean-context reviewer (read-only): one major finding (month-share
  denominator) and three minor (silent gap fallback, stale `code_version`,
  missing membership lists). All fixed in `74edea2`; the artifact was
  regenerated from that commit.
- `scripts/test_domains.sh --all` on the final tree (`e1e5e07`) →
  `passed=data indicators engine api frontend tooling; blocked=none;
  failed=none; skipped=e2e` (exit 0).
- Trail learning saved:
  `.trail/learnings/2026-12-03-experiment-c-panel-cumulative-deltas-reproduce-malik10113.md`.

## Open items / next

- The result is fragile in the way the handoff predicted: 2026-01 carries a
  large share of the mean, and the notional-weighted mean is much smaller
  (+5.50 pp) than the equal-weighted mean. The drop-largest cut still
  positive, but the note does not claim robustness beyond the reported cuts.
- If the user wants to continue, the next phase is the **copy-trade feasibility
  test** with delay, fees, slippage, position caps and capacity — not live
  orders.
- No data-register change was needed; no sibling-repo file was written.

## Next session

The copy-trader feasibility handoff is
[`COPY_TRADE_FEASIBILITY_HANDOFF_2026-12-03.md`](COPY_TRADE_FEASIBILITY_HANDOFF_2026-12-03.md).
Start there, not here. It covers both the Experiment C consistency cohort and
the original top-five wallets by forward PnL, and it carries the stale
event-cache warning and the exact wallet addresses.

## Session boundary

This objective is complete. Start a **fresh session** before any unrelated
objective; do not reload the parallel skill or its references in this session.
