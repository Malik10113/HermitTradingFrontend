# Session master — 2026-12-06 entry-filter grid-wide multiplicity

## Goal

Answer the two questions Stage 3 left open: do its two 10 s `price_band`
survivors survive a correction across the whole 42-cell grid, and do they
replicate on markets not used for the replication estimate?

## Gate

The registration, implementation, run and report form one indivisible atom:
the registration must be frozen before the corrected run, and the run and note
share one output. Gate condition 1 failed (fewer than two independently
mergeable atoms), so no multi-worktree dispatch. `defer` was not active; the
work was implemented directly.

## Finding

Both checks are negative for the two candidates.

- Grid-wide Holm over the 154 evaluable spec tests (231 listed; 77 cohort-B
  tests are null and excluded) rejects 0. The survivors move from within-cell
  p 0.017171 / 0.018945 to grid Holm p 0.440716 / 0.575916.
- Benjamini–Hochberg at q 0.05 rejects 0; both BH q-values are 0.194498. The
  42-cell-minima sensitivity also rejects 0.
- On a deterministic `condition_id` holdout (41,307 rows, 1,993 conditions),
  both bands keep the positive sign but the paired difference collapses from
  905.32 / 1,028.06 to 73.34 / 260.85 USD/month (raw p 0.7776 / 0.2931,
  within-cell Holm 1.0). The registered label is `sign_only`, not
  `replicated`.
- The selection half still holds most of the full-sample difference
  (751.34 / 811.13, raw p 0.0174 / 0.0126), so the instability is
  half-to-half, not a sign flip.

Conclusion stated for the record: this historical matrix does not support the
two candidates once the grid-wide search is accounted for and a held-out
market half is required. No claim is made about other data, delays or future
markets.

## Shipped

| Path | Role |
| --- | --- |
| `docs/copy_trade_entry_filter_grid_preregistration_2026-12-06.json` | frozen registration, `sha256:0256dce2…8768` |
| `docs/COPY_TRADE_ENTRY_FILTER_GRID_PREREGISTRATION_2026-12-06.md` | method, families, split, outcome rule, limits |
| `backend/data/copy_trade/entry_filter_grid.py` | spec flattening, Holm/BH, condition split, frozen-cell replay |
| `scripts/copy_trade_entry_filter_grid.py` | pinned deterministic runner, atomic artifact + note, `--note-only` |
| `tests/data/test_copy_trade_entry_filter_grid.py` | 13 offline tests |
| `tests/groups.json` | new `entry-filter-grid` group |
| `docs/COPY_TRADE_ENTRY_FILTER_GRID_RESULTS_2026-12-06.md` | results |
| `docs/COPY_TRADE_ENTRY_FILTER_RESULTS_2026-12-06.md` | Stage 3 links the follow-up |

Commits: `96ca14c` (registration, library, runner, tests, group) and the
results/docs commit that follows.

## Decisions

| Decision | Why | Rejected |
| --- | --- | --- |
| Primary family = every spec test in all 42 cells (154 evaluable) | This is the exact search that produced the survivors | Correcting only the current cell or only 10 s |
| Cell minima family as a sensitivity | Some readers treat a cell as one test; report both, substitute neither | Reporting only the favourable family |
| Holm primary, BH descriptive only | Holm controls FWER; BH is a second lens, not the registered verdict | Switching the primary after seeing 0 rejections |
| Split markets by `sha256(condition_id)` first byte | Deterministic, outcome-blind, condition is the dependence unit | Splitting by time (too few eligible months for one band) or by delay (another grid point) |
| Replicate only the two primary-mode survivors | Scope fixed by the Stage 3 question | Replicating all seven full-sample survivors, which would be a new search |
| Outcome uses the holdout within-cell Holm p | Keeps the cell's own band family intact | Comparing a raw holdout p with a full-sample adjusted p |

## Measured

- `--group entry-filter-grid`: 13 passed.
- `--changed --fast`: `group:entry-filter-grid tooling`, green.
- Real run exit 0; artifact `d4c229b6…cdd7`, note `4aba63c3…3a64`; rerun
  byte-identical.
- Correction counts: primary 154 evaluable / 77 missing / 0 reject; secondary
  28 evaluable / 14 missing / 0 reject; BH 154 / 77 / 0.
- Split: selection 43,750 rows / 2,001 conditions; holdout 41,307 / 1,993.
- `--all`: green — `data indicators engine api frontend tooling`, exit 0,
  `e2e` skipped as unconfigured.

## Limits recorded

- Post-selection holdout: the bands were chosen from the full matrix.
- Cohort A membership reuses the same tape; the split is market-level only.
- Paired differences are relative to the same cohort/delay baseline; absolute
  means can be negative.
- Fees are unavailable and stay null.

## Follow-ups (all new registrations)

- A weekly return grid or a longer holdout would improve the replication unit;
  neither is a rerun of this study.
- Marked equity and fee models remain separate registrations.
- Filter combinations remain untested; they need their own multiplicity plan.

## Session boundary

This objective is complete after the docs push. Do not extend this session's
context; start a fresh one for a different research question.
