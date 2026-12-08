# Session master — copy-trade performance and exit-boundary programme (2026-12-08)

> One objective: store the external code review and implement it, starting with the implementation
> performance changes. Base `78bf19d`, head `0c3e70b`, all on `master`. Scratch/audit trail:
> `/tmp/opencode/parallel/1208-2147/` (ledger, briefs, reports, review findings).

## Outcome

14 commits landed and pushed. Performance work landed first, then the two exit-correctness fixes,
then the net-exposure primitive. Two review rounds ran (sharded, clean context) and produced one
blocker, two majors and six smaller findings; all blocker/major findings were fixed and re-verified.

| Commit | Summary |
| --- | --- |
| `e6344f2` | store the external review (`docs/COPY_TRADE_CODE_REVIEW_2026-12-08.md`) |
| `80f501b` | NumPy-masked stop/take scan with a preserved loop fallback |
| `56a8230` | price path only for protective exits; `include_excursion` option |
| `46a1c4e` | single-pass portfolio report |
| `4d71744` | one Parquet scan in `load_events` |
| `fa04c97` | memoised volatility estimates |
| `04673c4` | resolution-time bound in `sltp._resolve_exit` |
| `1640f36` | resolution-time bound and post-window rejection in `model._resolve_exit` |
| `d3937ab` | `select_net_reduction_trigger` + `classify_exposure_change` |
| `62c4114` | `scripts/copy_trade_profile.py` stage profiler |
| `675445e` | per-API inclusive/exclusive resolution bounds; float-stamp parity; validation order |
| `829f9e4` | artifact byte-identity for `sigma_reasons`; profiler provenance and guarded write |
| `dc10b2a` | window bound vs resolution bound separated in the tape resolver |
| `0c3e70b` | results doc, changelog, two trail learnings |

## Verification

- `scripts/test_domains.sh --all`: data, indicators, engine, api, frontend, tooling green; e2e
  skipped (no built app — pre-existing operator skip).
- Determinism: base-vs-head equality for `build_report`/`summarise_portfolio`/`utilisation_series`
  across 0/1/3/17/200-trade fixtures; `load_events` equals the two-scan reference on rows, order,
  dtypes and unusable counts; volatility reasons tally per row as before.
- `_first_trigger` parity fuzzed over 20,000 cases (int/float stamps, NaN/inf, unsorted, negative
  start, duplicates): zero mismatches.
- Profiler on the real tape: 7,780,757 prints, `load_events` 3.59 s, `print_index` 1.87 s,
  `sell_index` 0.80 s, sampled stages < 3 ms. Artifact in `var/benchmarks/` (gitignored).

## Decisions and refutations

- **Sparse `PrintIndex.reset()` rejected on measurement.** Full reset 3.61 ms for 62 MB; tracked
  writes +1.21 µs each; sparse reset of 200,000 prints 11.89 ms. Prototype implemented, measured,
  discarded — no code merged. Recorded as a trail learning.
- **`effective_end` is two bounds, not one.** `first_after` is exclusive; `sells_between`,
  `select_reduction_trigger`, `scan_exit(evaluation_end=)` and `PricePathIndex.path(end_ts=)` are
  inclusive. The first implementation used one value and dropped the last tradeable second for
  `first_sell`; the review caught it (A1) and it is fixed.
- **Net-exposure trigger stays unwired.** Wiring needs a new `wallet_exit_policy` name in
  `sltp_contracts.py` plus a frozen registration; that is the review's PR 4 and must not be invented
  inside a performance change.

## Open work (next session)

1. **On-chain inventory ledger (review P0 #1).** Blocked on data provenance: nothing registered or
   present provides `TransferSingle`/`TransferBatch`, split/merge, redemption or
   `PositionsConverted` events. Register the dataset before writing the ledger; do not fabricate
   balances or checkpoints.
2. **Net-exposure policy registration** (policy name, `ExitSpec` validation, pre-registered study),
   then the markout/event study the review describes.
3. **`include_excursion=False` in the grid runners** once the artifact contract for `mfe_avg`/
   `mae_avg` is decided.
4. **Prepared-data cache** under `var/cache/copy_trade/` — the profiler shows loading and index sorts
   dominate, not the simulation loop.
5. **Consolidate the dynamic script imports** into `backend/data/copy_trade/research/`.
6. Re-run any resolved-market study whose exits change under `04673c4`; stored artifacts remain tied
   to their recorded code version and must not be compared against post-fix re-runs.

## Caution for the next session

Do not treat this as permission for another parameter grid. The review's own conclusion stands: the
programme has no demonstrated net edge, the exit fix changes results only at the resolution
boundary, and the inventory question is unresolved. The next defensible step is data provenance,
not a new sizer.
