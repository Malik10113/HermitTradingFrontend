# Session master — 2026-12-16 to 2026-12-18 — Copy-trade edge v4 (skill distribution, Bayes-FDR selection)

> Historical simulation research only. No profit claims. `r4_skill_v4_gmodel` is a counted variant on revealed months.

## Objective
Owner: "we should be seeing far higher numbers — this is why I picked a beta". The review found the v3 two-group model:
- summed to 450–850 expected skilled wallets per month;
- named only 4–6 of them;
- defined skill as "edge 0 vs edge 0.04".

The owner approved three changes:
1. Model skill as a distribution.
2. Select by Bayes FDR instead of `p_skilled ≥ 0.5`.
3. Record τ and the selection sizes.

The work was orchestrated with `parallel`, run `1216-1316`, scratch `/tmp/opencode/parallel/1216-1316/`. Subagents were `claude-agent/haiku#high`, per the owner's instruction.

## Owner decisions
- 2026-12-16: c = 0.01 per share, net of fee. Bayes FDR q = 0.2. Run R4, R5 and R6.
- 2026-12-17: smooth (Efron) g, after the free NPMLE proved infeasible.
- 2026-12-18: stop before R5/R6. Check the 2026 spike first.

## Orchestrator decisions (recorded in contracts and the registration)
- g-model df = 8 and C0 = 0. These came from a synthetic known-answer rule. F1 was amended after the grid, because the original rule found no passing candidate.
- The stopping rule is a gradient test, `max|∂m/∂α| < 1e-7·N`, and `converged` means stationary.
- An unconverged month publishes nulls.
- A v4 label requires `--model gmodel`.
- R5/R6 v4 variants check their input variant.

## Landed (`ff036fb..HEAD`, pushed through e275f67)

| Commit | Change |
|---|---|
| 335d028 | Tooling: `test_domains.sh` discovery SIGPIPE under pipefail (the data domain was falsely BLOCKED) |
| eebf11b | Skeleton: Edge v4 contracts, `SKILL_PI_SCHEMA.tau`, stubs |
| f97e252 | Registrations: v4 variants |
| 4221e61 | `skill_select.bayes_fdr_select`; `events.build_events_month(selection=)` |
| e7010cf | R5 `--selection floor\|bfdr` |
| 8a402cc | τ recorded; `build_skill_v2(model="gmodel")` |
| ac0e0b2, 4545bbb, c573899 | NPMLE EM, then SQUAREM (superseded) |
| 090df0b | R4 `--model gmodel`, `fit_summary_by_month` |
| b429dc0, fbf0e83 | Review fixes: R5/R6 provenance; convergence columns; finiteness guards |
| 643dbe5, 6a48d5f | Smooth log-spline g (Efron); df/C0 by synthetic rule |
| d06bf6b, 309c6dc, e275f67 | Review fixes S3, S4 and S5 |
| (this commit) | v4 results doc, CHANGELOG, learnings, this file |

Abandoned: GM-PERF (`30d9931`). Dedupe gave no gain on continuous p_eff, and the KKT gap stalled.

## Results (`docs/COPY_TRADE_EDGE_V4_RESULTS.md`)
- **R4 `r4_skill_v4_gmodel`:**
  - 3.6 min; every month converged.
  - 2025-03..12: share above 0.01 is 0.05–0.12 at μ ≈ 0.019, with 0–2 Bayes-FDR wallets.
  - **2026 test months: share 0 and zero skilled wallets.** g collapses to a point at about −0.0015/share.
- **R5/R6:** not run. They are registered, with no reveals.

## Review
Five clean-context shards, S1–S5. No blockers.
- **Majors fixed:** S1-001..004, S3-001..003, S3-005..008, S4-001..006, S5-001, S5-002, S5-004.
- **Majors accepted:**
  - S3-004: registration edits re-key R4, as in v3.
  - S5-003: the additive-shift clip plateau. Its likelihood ratio is about 1.1; the next step is a logit-shift model.
- **Minors accepted:** listed in `ledger.json` → `reviews`.

## Verification
- `scripts/test_domains.sh --all` on d06bf6b: data, indicators, engine, api, frontend and tooling passed; e2e skipped (needs a built frontend); 48 min.
- After the S4/S5 fixes: the 14 edge test files, slow tests included, exit 0 on e275f67.
- `trail check`: no conflicts.

## Open / next
1. **Spike check (blocks R5/R6):** in one 2026 month, compare the log-likelihood of the fitted spike g against fits from spread-out α starts and against the v3 two-group optimum.
2. Sparse-wallet power: the g-model cannot see a 3% δ = 0.05 when wallets have about 2 cells. Any skilled set will come from heavy wallets. Consider a floor-population g fit as a registered variant.
3. A logit-shift likelihood (S5-003) to replace the additive shift and its clip plateau.
4. The DF/C0 choice and the F1 amendment were orchestrator calls. The owner may want to ratify them, or set them.

**Recommendation:** start a fresh session for the spike check or any new objective.
