# Session master: copy-trade audit batch 3 and re-run (2026-12-11)

> Historical simulation output only. This is not a statement about profitability, significance or tradeability.

## Objective

This session closed the audit's remaining items from `docs/COPY_TRADE_AUDIT_2026-12-10.md`: B3–B8, C1–C10 and the accepted minor review findings. It then re-ran the 16 results docs that carried a "not re-run" banner. It follows `SESSION_MASTER_2026-12-10_AUDIT_FIXES_BATCH2.md`. The work ran autonomously after the owner answered the opening questions.

## Decisions (owner, at the start)

- All subagents ran on `claude-agent/haiku` (high).
- A settled trade with a null net does not count toward `min_selection_trades`.
- NaN monthly averages are left out of the trade-weighted summary.
- If a re-run shows partial exits with unknown settlement, publish the numbers with a warning that gives the count and USD amount. None were found (see below).
- Remove only old worktrees that are merged and clean.

## Outcome

There are 69 commits on top of `09f799e`, including this document, all pushed. Per-item commits are listed in the audit doc under "Batch 3".

- **Minor findings (behaviour):**
  - Null-net rows no longer count toward the selection minimum.
  - NaN months are excluded from the weighted summary.
  - The simulator refuses input without the `window_end`/`resolved_ts` columns.
  - `build_lots` refuses sells without a `token_id` column.
  - `cohort_a_mask` refuses non-integer timestamps.
  - The panel refuses an unmapped condition only on rows that feed wallet state. Review found that the first version also refused non-cohort rows; `de71d40` fixed it.
  - `execution_source` labels and the inclusive search-window bound are now pinned by tests.
- **C1–C10:** Every optimised function first got a pin test on the old code, and the pin passed unchanged afterwards.
  - Gains on synthetic inputs ranged from 1.4× to 19×.
  - No-gain cases were left unchanged: C2, C6, most of C9, and the exit-policy part of C10.
  - Profiling showed the capture bootstrap is about 95 % of capture runtime.
- **B3–B8:** New shared modules in `backend/data/copy_trade/research/`.
  - Only byte-identical helpers were merged. The literal pins come from the `09f799e` originals.
  - Sibling-script loading was replaced where the symbol now lives in backend.
  - 30 test modules now use `tests/data/_helpers.load_script`.
  - Dead code was removed.
  - The portfolio test asserts outputs instead of private call counts.
  - SL/TP folds profiles through `model.profile_values`.
  - The audit's B counts were wrong. The corrected counts are in the audit doc.
- **Re-run (code `0cbd4c6`):** 12 of 16 docs now carry a sourced "Re-run 2026-12-11" section; the original body stays as the historical record.
  - Feasibility and price band moved, contrary to `COPY_TRADE_AUDIT_RERUN_2026-12-10.md`.
  - Volatility trend cohort A 30 s went from −9,198.32 to −3,994.00.
  - Stop policy v1 cohort B flipped sign.
  - Partial exits with unknown settlement: 0 in every artifact where the rule can be checked. For exit policy and portfolio it is "not available", because those artifacts lack `remainder_kind`.

Gate: `scripts/test_domains.sh --all` was green at `0cbd4c6`, `ef5f8b1` and `7c1e823` for data, indicators, engine, api, frontend and tooling. E2E was skipped because there is no built app, as before.

## Review

There were sharded Haiku reviews of the code (four shards) and the docs (three shards plus fix re-reviews).

Findings that were fixed:
- RV1-001: the panel refusal was too broad.
- RV4-001: the golden helper tests were tautological.
- RD1-001…007: one rounding error, an uncited `code_version`, false locators and missing figures.
- RD2-001: an assumed membership input was stated as fact.
- RD3-001…008: the volatility-trend unknown-settlement line had no source key; mislabelled sections.
- RD1FIX-001.

Every re-run figure in the docs was checked against its artifact key by a reviewer, and the fix re-reviews found no mismatch.

The accepted minor findings are in the ledger. The main ones:
- -0.0 normalisation on the SL/TP grid path (unreachable).
- Null-wallet grouping in `trailing_score` and `reconcile`. The base code was misaligned there, and panel wallets are never null.
- The state-path refusal is broader than the cohort path for price-0 rows.

## Open (owner decisions needed)

1. **Four reports cannot be re-measured:** entry-filter grid, risk sizer, risk sizer full delays and sizing model. Their frozen-input guard stops them because upstream trade rows changed after the fixes (87,404 vs 85,057 rows). Re-measuring needs an amended registration that pins the new input hash. Their docs carry a "Not re-measured" banner.
2. `sigma_logit = 0.0` is stored with reason `insufficient_history` in `volatility.py` and both sizers. That conflicts with the rule against using 0 for "not ready", and changing it would change results.
3. `build_lots` silently drops a buys frame without `token_id`. A plain empty list passes the sells column check.
4. A NaN-excluded month still counts in `trades_closed`. This matches the existing None rule.
5. Partial exits with unknown settlement can't be counted in exit-policy and portfolio artifacts, because they have no `remainder_kind` column. The rule from the 2026-12-11 learning still holds.
6. Many price-band, sizing-SL/TP and role-capture figures could not be matched to an artifact key. They are marked "not available" and were not estimated.
7. Still open from earlier: anticipation v3 and capture v2 registrations, and conversion attribution on real data.
8. 26 old worktrees are still registered (`1127-1958-*`, `1204-1120-*`, `1209-*`). They are unmerged by ancestry or have local changes, so they were left. 10 merged, clean worktrees were removed.

## Method notes

- This was `/parallel` run `1211-0324`:
  - two recon agents;
  - 16 wave-1 atoms, 1 spine and 9 wave-2 atoms;
  - 1 compute re-run atom and 4 doc atoms;
  - 7 review shards and 2 code fix atoms.
- Scratch audit trail: `/tmp/opencode/parallel/1211-0324/` (`ledger.json`, `F3-compare.md`).
- Re-run artifacts are in `var/rerun_1211/<report>/`. Inputs were hard-linked under `var/rerun_1211/_var/`, and the published `var/factors/` was not overwritten.
- Learnings saved:
  - re-run harness and guard;
  - byte-identical consolidation;
  - C-item profiling.

Start a fresh session for the next objective.
