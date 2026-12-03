# Session master — copy-trader feasibility (2026-12-03)

## Objective

Implement the last handoff,
[`COPY_TRADE_FEASIBILITY_HANDOFF_2026-12-03.md`](COPY_TRADE_FEASIBILITY_HANDOFF_2026-12-03.md):
a feasibility test of copying (A) the Experiment C consistency cohort and
(B) the original top-five wallets by forward PnL, after delay, fees, slippage,
position caps and capacity. Research only: no orders, no venue credentials, no
profitability claim.

## Parallel gate

Multi-worktree dispatch was **not** used. The gate failed on:

1. **Condition 4** — the acceptance harness (this subsystem's tests) is part of
   the deliverable and cannot be frozen before dispatch.
2. **Condition 2** — the serial spine (recon + frozen spec/hash + module
   contract + acceptance tests) is the majority of the work, over ~40%.
3. **Condition 1 (weak)** — the handoff requires recon → frozen spec →
   implementation → run ordering, so the atoms are not independently mergeable.

`defer` was not active. The work was implemented in the main checkout; recon
and review were delegated to `opencode-go/deepseek-v4.1-flash#high`
subagents. Ledger: `/tmp/opencode/parallel/copy-feasibility-2026-12-03/`.

## Frozen specifications

| Registration | Hash | Role |
|---|---|---|
| `docs/copy_trade_feasibility_preregistration_2026-12-03.json` | `sha256:353546a8…5741aeae366f` | v1, historical |
| `docs/copy_trade_feasibility_preregistration_v2_2026-12-03.json` | `sha256:f748187a…51c3235a4808` | **final**, supersedes v1 |

v2 was written after the first review found the fill model did not conserve
print liquidity or time exits after the delayed entry. It is the registration
for the reported run; v1 remains in the tree unchanged as history. A change is
a new registration with a new hash.

## Method (v2)

- **Cohort A** — frozen Experiment C `consistency_primary` top-20 per decision
  month, copied only inside that month's 7-day-delayed forward window with the
  Experiment C gap overrides.
- **Cohort B** — five fixed wallets, 2025-04-01 … 2026-09-01. **Hindsight set,
  not a tradeable selector.**
- BUY legs are signals. Prints are a **shared pool**: every consumed dollar is
  removed, and each delay run resets it. The copy entry time is the last print
  consumed; a sell at or before it is not an exit. A sell after it closes the
  position at the copy's own exit print.
- Delay ladder: 0 s (upper bound), 30 s, 5 min, 1 h, next bar. Gate uses 5 min.
- Copy target = min($1,000, 5% × signal notional, remaining token/market/total
  caps, cash). One position per `(wallet, market, token)`; no pyramiding.
- Fees are **not available** (the tape has no fee column) and are never assumed
  zero; every net figure is `net_excl_fees`. Book has no L2 coverage and
  resolves to Conservative with `fallback_rate=1.0`.

## Result (5-minute gate, Conservative / Stress)

Data: event frame rebuilt from the current tape, **15,582,910** rows
(`factor_data_version = 73c737dd…`), settlement file `3e424f2d…`. Membership
panel is frozen at `044734f0…`; the version difference is recorded, not hidden.

| Cohort | Gate | Filled / signals | Net excl fees | ROI | Max DD | Stress net |
|---|---|---:|---:|---:|---:|---:|
| A consistency | `not_feasible_under_assumptions` | 10,636 / 284,938 | −$6,151.00 | −0.0615 | $7,916.52 | −$6,685.58 |
| B hindsight | `not_feasible_under_assumptions` | 1,558 / 60,177 | −$126.61 | −0.00127 | $5,442.37 | −$397.66 |

Delay ladder, Conservative:

| Delay | A net | B net |
|---|---:|---:|
| 0 s | −$6,132.05 | +$619.04 |
| 30 s | −$9,099.46 | +$1,563.76 |
| 5 min | −$6,151.00 | −$126.61 |
| 1 h | +$1,428.02 | +$980.72 |
| next bar | −$11,847.22 | −$3,146.00 |

Cohort A is negative at the gate and at most realistic delays; the 1-hour cut is
positive but the ladder is non-monotonic. Cohort B has positive cuts but flips
negative at 5 min and next bar; dropping the largest month and one-wallet
concentration also fail robustness. Neither result is a tradeable edge.

## Landed commits

| Commit | Content |
|---|---|
| `a6f70f9` | frozen v1 spec, module, runner, tests, first result note |
| `f05f7e0` | conserve shared print liquidity; time exits after entry; missed-close accounting |
| `05378a5` | freeze v2 registration; 10-print bound; exit fill time; version-gate tests |
| `317bd94` | pin conservation/reset regressions; correct the CHANGELOG result summary |

## Files

- `backend/data/copy_trade/model.py` — windows, signals, print pool, fills,
  exits, profiles, monthly/gate metrics.
- `scripts/copy_trade_feasibility.py` — CLI, version gates, artifact and note.
- `tests/data/test_copy_trade_feasibility.py` — 35 model/registration/version
  tests.
- `docs/COPY_TRADE_FEASIBILITY_PREREGISTRATION_2026-12-03.md` and
  `..._V2_2026-12-03.md` — frozen notes.
- `docs/COPY_TRADE_FEASIBILITY_RESULTS_2026-12-03.md` — artifact-rendered
  result note.
- Artifact: `var/factors/copy_trade_feasibility.json` (gitignored;
  `code_version = 317bd94…`, byte-identical across two runs).

## Verification

- `uv run pytest tests/data/test_copy_trade_feasibility.py -q` → 35 passed.
- `scripts/test_domains.sh --domain data` green.
- `scripts/test_domains.sh --all` on the final tree →
  `passed=data indicators engine api frontend tooling; blocked=none;
  failed=none; skipped=e2e`.
- Clean-context review cycles: first BLOCK (exit-before-entry, shared
  liquidity); second BLOCK (11 vs 10 prints, weak tests, in-place spec edit);
  final review **APPROVE** after the tests were proven to fail under each
  reverted bug. Reviewer findings on missed closes, Book fallback, unusable
  counts and version gates were fixed.
- Trail learning saved:
  `.trail/learnings/2026-12-03-copy-trade-fills-must-conserve-print-malik10113.md`.
- `trail check` clean.

## Open items / next

- Cohort B is a hindsight probe and is not a selector. If a tradeable selector
  is wanted, freeze a separate point-in-time wallet ranking; do not reuse B.
- The 1-hour Cohort A cut is not evidence; the ladder is non-monotonic.
- Fees remain unavailable in the tape. A venue fee source would need a new
  registration.
- No live orders, no venue credentials, no writes to `/root/FundedBetBacktesting/`.

## Session boundary

This objective is complete. Start a fresh session before an unrelated
objective; do not reload the parallel skill in this conversation.
