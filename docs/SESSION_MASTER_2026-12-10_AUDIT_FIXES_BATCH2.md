# Session master — copy-trade audit fixes, batch 2 (2026-12-10)

> Historical simulation output only. Not a profitability, significance or tradeability statement.

## Objective

Close the audit's remaining correctness items (A8, A10, A11, A13–A24) from
`docs/COPY_TRADE_AUDIT_2026-12-10.md`. Follows `SESSION_MASTER_2026-12-10_AUDIT_FIXES.md`.

## Outcome

Every remaining A item is closed or confirmed as pre-registered behaviour. Per-item commits and
resolutions: audit doc, "Batch 2". 22 code/test commits, `4761cbc`…`21608f5`, on base `e303f5c`.

- Fixed: A8, A10, A11, A14, A15, A16, A17, A18, A19, A20, A22, A23; A21 docstring only.
- Not defects: A13 (capture pre-registration defines `d = 0` as same-second inclusive), A24 (fee
  pre-registration §4).
- Review follow-ups, all fixed: the entry-filter grid runner dropped `exit_ts`, so the A11 gate
  would have silently selected nothing; wallet skill lost prior history when windowing; an
  unresolved remainder of a partial exit kept its stake as a loss; entry window made half-open.

Gate: `scripts/test_domains.sh --all` green for data, indicators, engine, api, frontend and tooling;
e2e skipped (no built app), as before.

## Decisions (user)

- A10: OOS R² against the training-target mean.
- A15: entry walk bounded by the earlier of window end and resolution.
- A16: Book fallback counted per fill.
- A17: an unmeasurable chase is skipped and counted (`chase_unavailable`).
- A19: Cohort A by the pre-registered decision windows in all five runners.
- A23: drop the condition-level sell fallback.
- Ask decision questions in plain English (user correction during the session).

## Method notes

- `/parallel` run `1210-1905`: four read-only Haiku recon agents, eleven Haiku executor atoms in
  their own worktrees, five sharded Haiku reviewers, four fix atoms, one fix-diff reviewer.
  Audit trail: `/tmp/opencode/parallel/1210-1905/` (scratch).
- A mutation check (all-months-union mask) fails all five runner-level Cohort A tests.

## Open

1. Re-run the 16 bannered results docs (list in the audit doc). In particular, check the
   sizing-model "negative OOS R²" statement under the new baseline.
2. Accepted minor review findings (ledger): NaN monthly averages in the A20 weighting; null-net
   settled rows count toward `min_selection_trades`; a sells frame without `token_id` gives all-None
   holdings silently; non-Book `execution_source` is the profile name; the inclusive
   `SEARCH_WINDOW_SECONDS` entry bound (unchanged) has no pinning test.
3. `model.py` books a partial exit with an unresolved remainder as a whole-position unresolved
   exit, while `sltp.py` books sold proceeds plus a zero-net remainder. The two simulators
   disagree, and no test pins either convention. This needs a decision.
4. B3–B8 and C1–C10 remain open, plus anticipation v3 and capture v2 registrations from the earlier
   master.
5. Old worktrees from earlier runs (`1127-1958`, `1204-1120`, `1209`) are still registered.

Start a fresh session for the next objective.
