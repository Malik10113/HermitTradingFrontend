# Session master — 2026-12-16 — Copy-trade edge v3 (exact skill, R5 recalibration, maker queue)

> Historical simulation research only. No profit claims. Every run is a counted variant on revealed months.

## Objective
Three items from `SESSION_MASTER_2026-12-15_EDGE_V2.md` "Open / next" 1–3:
1. Replace the skill model's Gaussian approximation with exact per-trade odds, and add a minimum-trade floor.
2. Recalibrate R5's distortion model on the new skill estimates.
3. Add queue position to the resting maker bid.

Orchestrated with the `parallel` skill: run `1216-0125`, ledger, briefs and reports in `/tmp/opencode/parallel/1216-0125/`,
`claude-agent/haiku#high` subagents (per the owner's instruction, overriding the template's flash model).

## Owner decisions (2026-12-16)
- Exact likelihood as the default, with a floor variant of ≥ 20 lots and ≥ 3 matches.
- Back-of-queue rule on the as-of book. No-book and marketable bids are excluded and counted, with no touch fallback.
- Recalibration covers: refit, a wider κ grid, a data-driven prior, and a fitted β.
- Run R4, R5 and R6 on real data.

## Orchestrator defaults
- δ grid (−0.5, 0.5, 201).
- p clip 1e-4.
- κ max 21,600 s.
- A queue-mode run under the default label is relabelled to its registered variant (R4 v3 and R6).

## Landed (`d24f530..HEAD`)
| Commit | Change |
|---|---|
| b91c375 | Skeleton: contracts Edge v3 (constants, `MAKER_BOOK_SCHEMA`, `SKILL_CELLS_SCHEMA`, `RESPONSE_SCHEMA.fill_frac`) and stubs |
| 943010e | `book.bid_queue_asof` |
| a396f85 | Registrations: v3 amendments |
| 94d1d9d | Queue-aware maker leg in `simulate_actions` |
| 2a801b5 | R6 `--maker-mode queue` |
| 534a40d, 520570d | Distortion: β, wider κ grid, `kappa_at_edge`; slow marks |
| 033bdf9 | R5 records β and `kappa_at_edge` |
| 6c602b9 | Exact per-cell likelihood and floor in `skill_bayes` |
| 4d65f66 | R4 driver: `--likelihood`, `--floor`, floor counts |
| e77f361, 2bfed9c, 7594f52, 79486ad, 6938389 | Review fixes: F3-001, F1-001/005, F2-001, F1-003 coverage test, F1-004 |
| (this commit) | Results doc, CHANGELOG, variant counts, learnings, this file |

## Results (full detail in `docs/COPY_TRADE_EDGE_V3_RESULTS.md`)
- **Skill (exact):**
  - Coverage is 19/20, 17/20 and 19/20 for π = 0, 0.1 and 0.3. v2 had 15/20 and 14/20 on the last two.
  - **The acceptance (≥ 18/20) is still missed at π = 0.1**, by one seed.
  - 2026 μ̂ = 0.04, against 0.19–0.59 in v2. π is 0.005–0.015.
  - Only 4–6 wallets per month reach p_skilled ≥ 0.5.
- **Floor variant:** drops about 93% of wallets. Among those kept, π = 0.04–0.10 and μ̂ = 0.03–0.04.
- **R5 `r5_recal`:**
  - The skilled predicted gap is 0.012–0.021, against 0.009–0.014 realised. v2 predicted 0.37.
  - β is 0.23–0.39. Quiet and crowd κ are 6–32 s; news κ sits at the 6 h grid edge.
  - The placebo realised gap (≈ 0.015) now equals the skilled one.
- **R6 `r6_maker_queue`:**
  - 42% of skilled maker entries are marketable.
  - Live rows: fill rate 0.42, fill-weighted realised −0.019 per share (the touch rule gave +0.028).
  - Adverse selection is −0.16.
  - T0, T1 and T3 fail. T2a passes once, as one of many counted variants.

## Review
Three sharded reviewers (F1, F2, F3), all PARTIAL, 0 blockers.
- **Majors:**
  - Fixed: F1-001, F1-003 (as a measured test), F2-001 and F3-001.
  - Accepted: F1-002 and F2-002. The heavy tests are `slow` and run at `--all`.
- **Minors and nits, accepted:**
  - F1-006..008;
  - F2-003..006;
  - F3-002..007, which include the maker window being truncated at the month end and float tolerance on the fill threshold.
- Findings JSONL: `/tmp/opencode/parallel/1216-0125/reports/*-findings.jsonl`.

## Verification
- `scripts/test_domains.sh --all`: passed data, indicators, engine, api, frontend and tooling. e2e was skipped (it needs a built frontend), as in the 2026-12-15 session.
- `trail check`: clean before the push.

## Process notes
- Runtime was dominated by tests:
  - The pre-existing v2 skill coverage tests take about 4–5 min each.
  - Each new distortion grid fit takes about 150 s.
  - Briefs that did not say `-m "not slow"` cost about 40 min.
- A broken `pgrep -f` waiter left R4-floor and R5 results unread for about 3.5 h. Wait on the PID instead.

## Open / next
1. The skill acceptance at π = 0.1 (17/20). Options: a finer δ grid, a τ prior, or more cells per wallet. Each needs a registered variant.
2. With 4–6 skilled wallets per month, the skilled and placebo gaps no longer separate. Decide whether `P_SKILLED_FLOOR` = 0.5 still makes sense under the exact model (owner decision).
3. The news κ is not identified (at the grid edge). Consider removing that type or using a parametric tail.
4. Maker arm: bind the next month's prints so windows near the month end are complete (F3-005). The marketable share suggests modelling the bid one tick below the ask.
5. Still open from v2: live ESPN capture; confirmatory G4 once 2026-10 and later months settle.

**Recommendation:** start a fresh session for any new objective.
