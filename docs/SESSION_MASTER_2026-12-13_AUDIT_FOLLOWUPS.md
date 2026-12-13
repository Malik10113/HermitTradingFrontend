# Session master: audit follow-ups, re-registrations and re-runs (2026-12-11 to 2026-12-13)

> Historical simulation output only. Nothing here says a strategy works, is profitable or should be traded.

## Objective

This session closed the open items of `SESSION_MASTER_2026-12-11_AUDIT_BATCH3.md`:
- the three approved fixes;
- items A to E;
- the decisions that came up along the way.

It ran as `/parallel` run `1211-2019`:
- base `4bc4d60`;
- subagents on `claude-agent/haiku#high`, by owner choice;
- 36 commits, `d15b96b`..`ea1974e`, plus this document.

## Owner decisions

| Topic | Decision |
|---|---|
| Four guarded reports | Re-measure under amended v2 registrations that pin the post-fix inputs. Never bypass the guard. |
| `sigma_logit` when history is insufficient | `None`, not 0.0. Consumers handle it explicitly. |
| Missing sigma in the risk sizer | Follow the frozen registration: overlay 1.0, counted. The 2026-12-12 skip was wrong and was reverted. |
| Grid survivors | Pin all 16 Stage-3 survivors that the unchanged rule gives on the new data (v1 had 2). |
| Sizing-model months | Keep the settlement filter (`ba84c6a`). v2 evaluates 2026-02..08. Erratum in the v2 md. |
| NaN net in selection | Treated like None. Non-finite nets (±inf) too. |
| Item B, `trades_closed` | A month excluded for a NaN average still counts. Pinned by a test. |
| Capture v2 | Delay 0 excluded; 30 s not evaluable. Months are numbered over the months present. Even positions choose, odd positions report. The usable test is read on the REPORT interval. |
| Anticipation | v2 superseded (hindsight cohort). v3 tested nothing. v4 registered (floor 200), then **not run**: its design measures match timing. A v5 draft is left for the owner. |
| Conversion attribution | Parked. On-chain inputs are absent; no network fetch. |
| Worktrees | Inventory first. The 17 merged worktrees were then removed. Their 13 unique `var/` files were archived to `var/worktree_archive/`. |

## Findings

- **Inputs after the batch-3 fixes:**
  - Stage-1 trades: 87,404 rows (`sha256:6cfa4f8f…`), up from 85,057.
  - Rebuilt copy-trade panel: byte-identical to the published one.
  - Rebuilt Stage-3 artifact: `880399a6…`. Only code and path strings differ from 2026-12-11.
- **Stop policy v1, cohort B, 30 s sign flip:** caused by A7 (`52ce2de`) alone, measured before and after on the same inputs. Batch 3 changed no value.
- **Volatility trend, cohort A, 30 s:**
  - The change from −9,198.32 to −3,994.00 is consistent with `d0a472d` (chase rule; 17.9 % of signals are now chase-unavailable).
  - It is not isolated, because the runner cannot be restricted to one cohort or delay.
- **Re-measured under the v2 registrations (2026-12-13, `var/rerun_1213/`):**
  - Grid: Holm 3 of 147 tests (was 0).
  - Risk sizer: fixed-stake 10 s went from +14,709.70 to −465.34 USD. The other arms moved, and some changed sign.
  - Sizing model: R² is still negative.
  - The trade-count change in the risk sizer comes jointly from the input change and the code change. The artifacts cannot separate the two.
- **Exit policy and portfolio:** zero partial exits with unknown settlement (0.00 USD). The count is measurable now that `remainder_kind` is recorded.
- **Capture v2:** no usable delay. Chosen delay 5 s; REPORT ratio 0.139, CI [−0.022, 0.278].
- **Anticipation:**
  - A diagnostic probe of v4 (not a registered result) gave AUC 0.959.
  - Without the two timing features it falls to about 0.60.
  - Negatives are drawn uniformly over a token's whole life, so the design separates in-play fills from pre-match moments.
  - See `docs/COPY_TRADE_ANTICIPATION_FINDINGS_2026-12-13.md`.

## Review

- **First pass:** four shards, base `4bc4d60` to `f312af5`. They found 4 blockers:
  - risk-sizer skip vs registration;
  - capture 30 s candidate;
  - unrestricted `--prereg`;
  - sizing-model months.

  All were fixed in FX1–FX5 and V4, or by owner decision.
- **Re-review** of the fix diff (`f312af5`..`94bff01`): no blockers. Every earlier finding listed in the fix brief was verified as resolved.

Remaining, accepted and recorded:
- **Stale defaults (RV-FIX-001/002, RV-B-004):** the grid and risk-sizer `DEFAULT_*` inputs still name the v1 85,057-row files. A default v2 run refuses loudly. Pass `--trades` / `--stage3-artifact`, or promote the re-run inputs.
- **Zero-sigma counter (RV-FIX-003):** signals with a measured sigma of exactly 0 get the neutral overlay but are not in `sigma_missing_overlay_defaulted`. The docs now say so (`ea1974e`).
- **Minors** RV-FIX-004..008 (see `/tmp/opencode/parallel/1211-2019/reports/RV-FIX-findings.jsonl`):
  - relative input paths are not resolved;
  - v4 text vs owner item 5;
  - "not above 0.5" wording;
  - "ratio not available not available" render;
  - the frozen risk-sizer JSON's reason text (corrected in the md erratum).

Gate: `scripts/test_domains.sh --all` passed at `a0f2628`, `b0708df`, `4a8e3cf` and `94bff01` for data, indicators, engine, api, frontend and tooling. E2E was skipped because there is no built app.

`trail check` flagged two false positives, recorded here as the reason:
- the anticipation `fills_60s` diagnostic reads the feature, it does not drop it;
- the capture split-sample warnings cite the 2026-12-10 learning that deferred exactly this work to a v2 registration.

## Open (owner)

1. **Anticipation v5:** fix every choice in `docs/COPY_TRADE_ANTICIPATION_PREREGISTRATION_V5_DRAFT_2026-12-13.md`:
   - matched negatives by phase or time to kickoff;
   - scheduled vs realised kickoff;
   - wallet concentration;
   - floor.

   The v2/v3/v4 docs are not yet marked superseded in their own text.
2. **Sizing model:** rows with missing sigma are median-imputed as features (`sigma_missing=1`) and the vol-only control gives them `base_fraction`. This is a model-design question and was left unchanged.
3. **Promote the re-run inputs** (`var/rerun_1211b/`) to the published `var/factors/`, or keep passing them explicitly. Until then default runs refuse.
4. **Conversion attribution:** needs the on-chain activity and snapshot fetch, then a registration. `no_no_balance` at `conversions.py:118` looks like a typo.
5. **Volatility-trend attribution:** isolating it needs cohort and delay flags on the runner, or two full runs of about 47 minutes.
6. **Worktrees:** 9 old worktrees still hold unique work (8 with local changes; `1127-1958-f1-e3` has commit `d3c458a`). See `docs/WORKTREE_INVENTORY_2026-12-11.md`.
7. **Copy-trade studies have no holdout ledger.** Reveal counts live in the results docs. The grid holdout has now been reported twice.

## Method notes

Scratch audit trail: `/tmp/opencode/parallel/1211-2019/` (`ledger.json`, `plan.tsv`, briefs, reports, `RUN-B-compare.md`, `RUN-C-compare.md`).

Artifacts:
- `var/rerun_1211b/`: rebuilt inputs, 2026-12-12 runs, stop-policy C0/C1/C2;
- `var/rerun_1213/`: 2026-12-13 runs.

The published `var/factors/` was not written.

Learnings saved:
- `2026-12-13-anticipation-design-artifact-uniform-negatives-make`;
- `2026-12-13-copy-trade-re-registration-run-1211`.

## Follow-up in the same session (2026-12-13, after the owner said "implement")

- **Inputs promoted.** `var/factors/copy_trade_entry_attribution*` and `copy_trade_entry_filters*` now hold the post-fix
  files from `var/rerun_1211b/` (trades `6cfa4f8f…`, 87,404 rows; Stage-3 `880399a6…`). The previous files are in
  `var/factors_archive_2026-12-13/`. Default-path guard checks for the grid, risk sizer and sizing model pass. This
  resolves open item 3 above and the stale-default findings (RV-FIX-001/002).
- **Sizing model.** Owner kept the median imputation with the `sigma_missing` flag (`654e0c0`). Medians come from the
  training rows only. Edge case: `_medians` returns 0.0 when a feature has no training values at all (not reached).
- **Anticipation v5 registered and run.**
  - Owner choices:
    - negatives phase-matched to their positive;
    - no time-to-kickoff band;
    - same token;
    - `phase_code` and `time_to_kickoff_s` dropped;
    - secondary result excluding the top 3 wallets per test month;
    - fewer than 4 negatives allowed.
  - Registration: `docs/COPY_TRADE_ANTICIPATION_PREREGISTRATION_V5_2026-12-13.md` (`93a4fbe`).
  - Run: `var/factors/copy_trade_anticipation_v5.json`; results in
    `docs/COPY_TRADE_ANTICIPATION_V5_RESULTS_2026-12-13.md` (`e2fa1ed`).
  - Verdict `not_predictable`: pooled AUC 0.5675 < 0.60; Brier skill 0.0148 > 0; 4 of 6 months ≥ 0.55.
  - Secondary pooled AUC 0.5566 (not part of the verdict).
  - Positives 4,921; negatives 17,133.
  - Negatives per positive: 4 for 3,382 positives, 3 for 854, 2 for 425, 1 for 193, 0 for 67.
- **Open from this follow-up:**
  - the runner's default registration is still v4, so pass `--prereg` for v5;
  - the v5 artifact has no code-SHA field, although its registration says it records one;
  - the v5 note rounds 2026-03's AUC 0.5497 to 0.550, which reads as passing the 0.55 month threshold (the results
    doc states the unrounded value).
  - Gate: `--all` green at `93a4fbe`.
  - `trail check` flagged `scripts/copy_trade_anticipate.py:359` (`_cohort_and_prices`) as bringing back the dropped
    `fills_60s` cohort features. False positive: it is a shared loader for v4 and v5; v5 keeps `fills_60s`,
    `trail_flow_60s` and `secs_since_cohort_fill` and drops only `phase_code` and `time_to_kickoff_s`.

## Quick fixes (2026-12-14)

The first three "open from this follow-up" items, plus the superseded-marking gap from open item 1, are resolved:
- The runner defaults to v5 (`79d004a`). v2–v4 still need `--prereg`.
- Artifacts now carry `code_sha` and `code_dirty`, which are `null` when git is unavailable (`79d004a`). The published v5
  artifact was not re-run, so it still has no such field.
- The note prints AUCs to 4 dp, so 0.5497 no longer renders as 0.550 (`79d004a`). The published v5 note keeps
  the old rounding until a re-run.
- Version status lives in `docs/COPY_TRADE_ANTICIPATION_STATUS.md`. The registration files are hash-pinned and were
  not edited; their stale "DRAFT … not yet registered" banners (v3, v4) are noted there.
- Correction to open item 4: `no_no_balance` at `conversions.py:118` is not a typo. It means "no NO-token
  balance", matching `ambiguous_no_balance` and `insufficient_no_balance`.

Start a fresh session for the next objective.
