# Copy-trade audit — correctness, development drag and runtime (2026-12-10)

> Read-only audit of the copy-trade research code at base `93066e1`. Nothing was changed and no
> script was run against real data; the only command executed was the test suite (timing). Not a
> profitability, significance or tradeability statement.

## Method

`/parallel` run `1210-1420` (Claude Code edition): seven read-only Haiku recon agents on disjoint
scopes — R1 panel/simulator/entry studies, R2 exits/SLTP/volatility, R3 portfolio/sizing/entry
filters, R4 inventory/on-chain/conversions/duplicates, R5 wallet-signal studies, R6
clean-wallet/event hedging/fee re-score, R7 test-suite timing. Each finding was checked against
`docs/COPY_TRADE_CODE_REVIEW_2026-12-08.md`; only new or still-open items are listed.

Every high-severity claim was re-read by the orchestrator at the cited lines: **✔ = confirmed in
code**. Unmarked items are a recon agent's static reading at exact lines, not yet re-checked.
Impact on published numbers has **not** been measured for any item.

Full notes with every `path:line`: `/tmp/claude-parallel/1210-1420/reports/R1..R7-notes.md`
(scratch; not durable).

## Status split

- **Not yet run:** direction, wallet skill, anticipation (pre-registered, no results doc) and
  conversion attribution on real data (blocked on the wallet fetch). Their defects are pre-run
  fixes.
- **Already reported:** SLTP/stop-policy, capture curve, sizing model and entry-filter studies.
  Their defects may move published numbers; most look like edge-of-window effects, magnitude
  unknown.

## A — incorrect or misleading results

### High

| # | Location | Defect | Fix |
|---|---|---|---|
| A1 ✔ | `backend/data/copy_trade/wallet_skill.py:102-103` | Trailing score at `t` uses prior fills in `(t-300 s, t)` whose 300 s markout realises after `t` (`stop = searchsorted(ts, ts, "left")`). Causality test (`tests/data/test_copy_trade_wallet_skill.py:131`) only perturbs later fills. | `stop = searchsorted(ts, ts - HORIZON_S, side="right")`; test that a fill 1–299 s earlier cannot change the score. |
| A2 ✔ | `backend/data/copy_trade/direction.py:445-447` | Stationary bootstrap takes `np.maximum.accumulate` of the random start values, so block starts drift to the series end; intervals are mis-sized. Tests only check determinism. | `starts[np.maximum.accumulate(np.where(starts_block, positions, 0))]`; add a width test against an iid reference. |
| A3 ✔ | `backend/data/copy_trade/anticipate.py:300-304` (feature at `:425`) | Only negatives must have no cohort fill in the prior 60 s, so `secs_since_cohort_fill` ≥ 55 for every negative but can be 1 for positives — label leakage through a feature. | Apply the same exclusion to positives, or drop/bin the feature; re-measure the AUC gate. |
| A4 ✔ | `backend/data/copy_trade/exits.py:147-161`, `sltp.py:942-945` | After a `limit_unfilled` stop, a later copied-wallet sell is ignored and the position settles at terminal; wallet sells are only checked before the trigger (`:117`). Affects stop-policy results using the limit fill model. | Confirm intent against the handoff §4.4; if unintended, return `_wallet_decision` for a sell in `(trigger, end]`. |
| A5 ✔ | `backend/data/copy_trade/conversions.py:422-424, 503-504` | With `holdings=None` (the production call, `scripts/copy_trade_conversion_attribution.py:328`) attributed burns are never subtracted from `balances`; a second conversion of the same NO token is attributed and the replay goes negative (`onchain.py:641-653` does not clip). | Append each attributed burn as a negative delta, or refuse repeated burns. Fix before the real-data run. |

### Medium

| # | Location | Defect |
|---|---|---|
| A6 ✔ | `backend/data/copy_trade/model.py:930-956` (walk mutates at `:569`) | A rejected exit walk (outside window / at-or-after resolution) leaves its prints consumed in the shared pool; later copies see less liquidity. The SLTP path may share the pattern (unchecked). |
| A7 ✔ | `backend/data/copy_trade/sltp.py:1036-1038` | Partial-exit settlement stamps `window_end`, not `resolved_ts` (contrast `_settlement_ts`, `:1047`); skews holding time and cash release. |
| A8 | `model.py:756, 861-862, 879`; `sltp.py:646, 361, 535-537` | Unresolved positions debit cash at entry and never credit it back, shrinking later sizing and the cash gate. |
| A9 ✔ | `backend/data/copy_trade/capture.py:403-412`, `scripts/copy_trade_capture.py:147-166` | Delay chosen by argmax of `ci_lo` and its CI reported on the same sample (winner's curse). Applies to `docs/COPY_TRADE_ROLE_CAPTURE_RESULTS_2026-12-09.md`. |
| A10 ✔ | `backend/data/copy_trade/sizing_model.py:271-274` | `oos_r2` denominator demeans each test month by its own realised mean — not the standard OOS R² baseline; recheck the "negative OOS R²" statement. Training (`:257`) has no `exit_ts <` test-start gate (risk sizer has one, `risk_sizer.py:94-95`). |
| A11 ✔ | `backend/data/copy_trade/entry_filters.py:228-267, 409-455` | Expanding selection sums prior-month net by `decision_month` with no settlement gate; trades still open when month *m* starts feed its selection. |
| A12 ✔ | `scripts/copy_trade_onchain_reconcile.py:414-416` | Tape TRADE rows concatenated onto activity with no dedupe; a default (trades-included) fetch plus `--tape` double-counts. The current scoped fetch uses `--exclude-trades`, so it is not affected. |
| A13 | `backend/data/copy_trade/panel.py:318, 342` | Delay-0 capture walk uses `side="left"` and includes prints at the signal second (incl. its own print); the simulator skips `ts <= signal_ts` (`model.py:465`). |
| A14 | `backend/data/copy_trade/panel.py:553, 579, 584` | Wallet state computed on un-deduplicated buys while the cohort dedups on `FILL_IDENTITY` (unconfirmed). |
| A15 | `model.py:789-796`; `sltp.py:437-457` | Entry walk not bounded by `resolved_ts`/`window_end` (unconfirmed whether the tape has post-resolution prints). |
| A16 | `model.py:1226-1228` | Book execution fallback is hard-coded (`Conservative`, `no_book_coverage`, rate 1.0) rather than measured (AGENTS §7.1). |
| A17 | `roles.py:319-325`, `anticipate.py:176-179`, `scripts/copy_trade_volatility_trend.py:560-562` | Silent fill-ins: missing role → `"taker"`, null cost → 0.0, missing price → signal price (chase_z = 0). Conflicts with "no invented numbers". |
| A18 | `backend/data/copy_trade/fee_rescore.py:1348, 1356, 1384` | Net markout = markout mean over one row set minus fee mean over another; fills with a markout but no fee pay nothing. |
| A19 | `scripts/copy_trade_{capture:102,direction:86,anticipate:92,wallet_skill:114}.py` vs `scripts/copy_trade_role_split.py:130-144` | "Cohort A" is the all-months union in four scripts and point-in-time monthly membership in role split. |
| A20 | `scripts/copy_trade_sizing_sltp.py:491-496` | `position_usd_avg` / `holding_seconds_avg` are unweighted means of monthly means. |
| A21 | `backend/data/copy_trade/clean_wallet.py:251-284` | Wallet bucket uses whole-tape coverage (ex-post); hindsight if ever used as an ex-ante filter. |
| A22 | `backend/data/copy_trade/onchain.py:322-323`; `conversions.py:357` | Any TRADE side not `"BUY"` (incl. null) is booked as SELL. |
| A23 | `backend/data/copy_trade/wallet_history.py:285-286` | Condition-level sell fallback lets the other token's sell define a lot's holding time. |
| A24 | `backend/data/copy_trade/fee_rescore.py:364, 371, 679-682` | Missing league under `regime=historical` silently drops the Serie A/NCAAB fee exception. |

Low items (NaN z-scores never skip, `adaptive.py:108`; `selection.py:192` None conflation;
`risk_sizer.py:259` default overlay 1.0; sigma ≤ 0 filter mismatch `risk_sizer.py:285` vs `:215`;
`first_after` exclusive vs inclusive end, `sltp.py:723`; `zero_share` denominator,
`scripts/copy_trade_wallet_skill.py:222`; `int(token_id) ^ 1` complement,
`duplicate_audit.py:271`; timestamp rounding in `fetch_wallet_inventory.py:903`) are in the notes.

## B — development drag

| # | Location | Issue |
|---|---|---|
| B1 ✔ | `pyproject.toml:34`; `scripts/test_domains.sh:262,314,355,364` | No `slow` marker is registered or used, so `--fast` (`-m "not slow"`) excludes nothing. |
| B2 ✔ | `scripts/fetch_wallet_inventory.py:810, 845` (`_request` default `backoff_sleep=time.sleep`, `:323`) | Callers do not forward the injected sleep, so 9 tests in `tests/data/test_copy_trade_fetch_inventory.py` sleep for real (15–31 s each, ~212 s). Copy-trade tests take ~240 s of the 318 s `--domain data --fast` run (32 s CPU). |
| B3 | across scripts | Duplicated helpers: atomic writers / `_sha256_file` / `_relative` / `_fmt` / `_usd` / `_pct` in 15+ runners; `_require_columns` ×4; `load_panel` ×3; `load_cohort_wallets` ×4; four stationary-bootstrap implementations (`roles.py:132`, `capture.py:138`, `direction.py:412`, `wallet_skill.py:241`); coercers and sign rules duplicated between `inventory.py`, `onchain.py`, `conversions.py`, `wallet_history.py`; `best()` in `bands.py:70` and `selection.py:178`. |
| B4 | five scripts | Scripts load sibling scripts via `spec_from_file_location` (KNOWN-OPEN, 2026-12-08 review). |
| B5 | `tests/data/` | `_load_script` copied into 36 test modules; near-copy fixtures (`_event`, `_panel_row`, SLTP fixtures). |
| B6 | `backend/data/copy_trade/exits.py:252-352`; `fee_rescore.py:297-300`; `event_hedging.py:287`; `scripts/copy_trade_clean_wallet.py:438` | Dead code: net-exposure reduction functions only called from tests (KNOWN-OPEN); unreachable branch; unused parameters. |
| B7 | `tests/data/test_copy_trade_portfolio.py:331-368` | Test pins private-helper call counts; any refactor breaks it. |
| B8 | `sltp.py:1207-1251`; `portfolio.py:151-187, 287-311` | Two profile-fold implementations; repeated open/closed walks. |

## C — runtime inefficiency

| # | Location | Issue |
|---|---|---|
| C1 | `backend/data/copy_trade/fee_rescore.py:219-223, 410-415, 699-748, 1325-1357` | Per-row `historical_regime` construction; Python tuple per fill per horizon in `aggregate_panel`. |
| C2 | `backend/data/copy_trade/event_hedging.py:704-731` | Dict per tape event via `iter_rows(named=True)` over matched (wallet, match) groups (tape ~15M rows before binding). |
| C3 | `backend/data/copy_trade/onchain.py:736-741`; `conversions.py:412, 782-787` | Full balance replay once per date; dict-per-row loops over all activity. |
| C4 | `backend/data/copy_trade/duplicate_audit.py:441-451, 547-565` | Python loops per outcome × horizon over the 1.36M-signal panel. |
| C5 | `backend/data/copy_trade/panel.py:245, 324, 584` | Print tape sorted twice per build; wallet state computed for every wallet, not just the cohort. |
| C6 | `backend/data/copy_trade/capture.py:225-248, 333-344` | Panel re-filtered and re-sorted for each of 14 (delay, horizon) pairs. |
| C7 | `backend/data/copy_trade/wallet_skill.py:89-90, 252, 290-293` | Per-wallet `filter` (W × N); 2,000-resample bootstrap with a Python block loop per side. |
| C8 | `scripts/copy_trade_sizing_model.py:167-205` | Volatility recomputed per signal with no cache (risk sizer has one) — KNOWN-OPEN. |
| C9 | `model.py:593-613, 1072-1099`; `sltp.py:1087-1100, 1172-1201` | Python key lists and per-row/per-config dicts — KNOWN-OPEN (review 2.2/2.4). |
| C10 | `scripts/copy_trade_exit_policy.py:396-405`; `scripts/copy_trade_volatility_trend.py:446-451, 555-559`; `entry_filters.py:213, 409, 556, 576` | Second event scan (KNOWN-OPEN); per-day percentile on rebuilt lists; `monthly_net` recomputed per spec. |

## Fix status (2026-12-10, same day)

Recommended-order items 1–4 are closed in code, each with a regression test:

| Item | Commit | Resolution |
|---|---|---|
| A1 | `9ea61b8` | Window is now `[t − 30 d, t − 300 s]`: a prior fill counts only once its markout has realised. |
| A2 | `0df6853` | Each block starts at the random start drawn at its own boundary; iid (`block = 1`) width test added. |
| A3 | `0fd10bc`, `7474d2f` | Pre-registration v2 (`COPY_TRADE_ANTICIPATION_PREREGISTRATION_V2_2026-12-10.md`): positives must also have no other cohort fill in the prior 60 s. Schema `copy_trade_anticipation_v2`. |
| A4 | `270fc14` | Not a defect: the sizing/SL-TP and stop-policy pre-registrations say an unfilled stop limit holds to settlement. Pinned by a test. |
| A5 | `3f86663` | Replay mode debits each attributed burn; a second conversion of the same NO shares is no longer attributed. |
| A6 | `52ce2de` | A rejected exit walk returns its consumed prints (`PrintIndex.restore`) in `model.py` and both SLTP sites. |
| A7 | `52ce2de` | Partial-exit remainders stamp the resolution second when present. |
| A9 | `dfd44f5` | Labelled only: the chosen delay's interval carries `ci_selection = in_sample_selected_max_ci_lo`. The published per-delay table has no selection, so no published number moves. |
| A12 | `3f86663` | `--tape` refuses an activity file that already holds TRADE rows. |
| B1, B2 | `588f061` | Injected sleep forwarded to every `_request`; fetch tests 190.6 s → 5.5 s. `slow` marker registered; no data/tooling/indicator test reaches 5 s, so none is marked. |

A8, A10, A11, A13–A24, B3–B8 and C1–C10 remained open after the first batch.

### Batch 2 (2026-12-10, `/parallel` run `1210-1905`)

The remaining A items are closed in code, each with a regression test. User decisions are marked (U).

| Item | Commit | Resolution |
|---|---|---|
| A8 | `a66e8c5`, `e8fbf21` | An unresolved position, or the unresolved remainder of a partial exit, returns its stake to cash at release; net stays 0. The remainder case surfaced in review. |
| A10 | `ba84c6a`, `8dfb709`, `6172db1` | The sizing model trains only on trades settled before the test month. (U) `oos_r2` is scored against the training-target mean. |
| A11 | `d4e3cd2`, `e1033b2` | Expanding selection counts only trades settled before the month starts. Rows without an `exit_ts` column are refused. The grid runner had dropped that column and now passes it (found in review). |
| A13 | — | Not a defect: the capture pre-registration (`COPY_TRADE_CAPTURE_CURVE_PREREGISTRATION_2026-12-09.md:56`) defines `d = 0` as including same-second fills, and existing tests pin it. |
| A14 | `4761cbc` | Wallet state is built from buys deduplicated on `FILL_IDENTITY`. |
| A15 | `aa22726`, `21608f5` | (U) Entry walks never fill at or after `resolved_ts`, or at or after the window end (half-open). |
| A16 | `58c79d0` | (U) Each fill records `execution_source`; the Book fallback rate is counted, not asserted (1.0 today: no book data). |
| A17 | `1578459`, `d0a472d` | Anticipation refuses a missing role column; null costs stay out of flow sums. (U) Volatility trend: an unmeasurable chase is skipped and counted as `chase_unavailable`. |
| A18 | `9f5bcf9` | Net markout = markout − fee over rows that carry both; `n_paired_net_markout_bp_<h>` added. |
| A19 | `2572ac6`, `542d65d`, `c0cd1e4`, `a422174` | (U) `backend/data/copy_trade/cohort_windows.py`: Cohort A = `consistency_primary`, applied to fills inside each decision month's window, in all five runners. Wallet skill scores on full prior history and evaluates only Cohort A fills. Runner tests fail under an all-months-union mutant. |
| A20 | `7136f25` | Sizing SL/TP averages weighted by closed trades. |
| A21 | `bfe2f0d` | Not active (ex-post diagnostic only); docstring guard. |
| A22 | `7e57895` | Only explicit BUY/SELL trade sides move on-chain balances; others are counted as `unclassified_trade_rows`. |
| A23 | `555163c` | (U) A sell without a `token_id` never times a lot. Real sells always carry `token_id`, so no real output moves. |
| A24 | — | Not a defect: the fee pre-registration (§4) routes a missing league to the all-sports column. |

**Not re-measured.** Results docs whose code paths changed carry a "not re-run" banner: entry
filter (+ grid), sizing model, sizing SL/TP, stop policy v1/v2, exit policy, volatility trend, role
capture, feasibility, price band, portfolio, risk sizer (both), entry attribution, performance.

B3–B8 and C1–C10 remained open after batch 2 (closed in batch 3 below).

Measured impact: `docs/COPY_TRADE_AUDIT_RERUN_2026-12-10.md`. A7 moves stop policy v1/v2, exit
policy and sizing SL/TP materially. A6 alone moves nothing in those reports. Feasibility and price
band do not move.

### Batch 3 (2026-12-11, `/parallel` run `1211-0324`)

Every speedup and refactor commit is preceded by a pin test written on the old code; the pin passes
unchanged after the change. Timings are on synthetic inputs (no real-data before/after timing).

| Item | Commit | Resolution |
|---|---|---|
| B3 | `6cce8d5`, `ae783a7`, `117dc7e`, `32e98e3`, `84a33b7`, `d841532`, `4d8585e`, `a931922`, `df2eac5`, `74ac77d`, `6a37d2e`, `ce575e3`, `3ba6f85` | New `backend/data/copy_trade/research/{io,fmt,columns,runner_common,policy_common}.py`. Only byte-identical copies were merged (output bytes unchanged; pinned against the `09f799e` originals). Variants that differ (JSON formatting, `sha256:` prefix, `_fmt` sentinels/digits, `_pct` scaling) stay local. The audit's counts were off: `load_panel` has 7 copies (4 identical), `load_cohort_wallets` does not exist, and the four bootstraps are four distinct RNG streams (not merged; merging changes numbers). `best()` in `bands.py`/`selection.py` are different rules. |
| B4 | same | 15 scripts (not 5) load siblings. The shared symbols now live in backend; loaders remain only for script-only symbols (`join_signal_trades`, `load_wallet_set`, `sizing_specs`, `_filter_signals`, exit-policy event loaders). |
| B5 | `e0524ec`, `0a97b7d`, `ef5f8b1` | 30 test modules use `tests/data/_helpers.load_script` (registers in `sys.modules`). Near-copy fixtures are distinct and were left. |
| B6 | `765f18e`, `4168590`, `1f356f1` | Unreachable fee re-score branch and test-only net-exposure helpers removed; unused clean-wallet parameter dropped. `event_hedging.normalize_events(epsilon=…)` is public and kept. |
| B7 | `ba4ff54` | Portfolio test asserts outputs, not private call counts. |
| B8 | `01a0f10`, `db863e4`, `2747742` | One portfolio tick walk; SL/TP profile fold goes through `model.profile_values`. |
| C1 | `4a61737` | `aggregate_panel` 2.6–2.8×. |
| C2 | `65be459` (pin only) | No gain ≥ 1.3× (1.16× at 3 M events); not changed. |
| C3 | `b7d1757`, `d6aec78` | Replay 1.4×, conversion plan 1.9×, reconcile 1.4× (30 k rows). A 120-case base-vs-head differential of `reconcile` found no mismatch. |
| C4 | `94813b1`, `2821a44` | `audit_summary` 11×, `attach_markouts` 1.7–2×. |
| C5 | `cee0aef` | Panel build ~2×. |
| C6 | `434acd0` (pin only) | Not changed: re-filtering is ~2.5 % of capture runtime; the bootstrap is ~95 %. |
| C7 | `dc8aa47` | `trailing_score` 12–19×, bootstrap 1.6× with identical draws. |
| C8 | `29af5ca` | Sigma cache per (token, second, price), 2.6–3×. |
| C9 | `389ed2b` | `SellIndex` 1.5×; `apply_profile` and the SL/TP grid no gain ≥ 1.3× (not changed). |
| C10 | `7975988`, `51478d1` | Entry-filter settled priors one pass (1.9×); volatility percentile 2.2×. The exit-policy second scan sits in backend loaders, outside that atom; not changed. |

Accepted minor review findings from batch 2 that changed behaviour (user decisions):
`8cd8b13` a settled trade with a null net no longer counts toward `min_selection_trades`;
`f71d32b` NaN monthly averages are left out of the weighted summary; `0c1a577` the simulator
refuses input without `window_end`/`resolved_ts` columns; `7e74811` `build_lots` refuses sells
without a `token_id` column; `0cbd4c6` `cohort_a_mask` refuses non-integer timestamps;
`5acc168`, `de71d40` the panel refuses an unmapped condition on rows that feed wallet state.

**Re-run (2026-12-11).** Results docs carry a "Re-run 2026-12-11 (code 0cbd4c6)" section with
sourced figures. Feasibility and price band do move, contrary to the line above. Entry-filter grid,
risk sizer (both) and sizing model stop at their frozen-input guard (upstream trade rows changed);
re-measuring them needs an amended registration.

## Recommended order

1. Pre-run fixes: A1, A2, A3 (each one atom with its own test).
2. A5 (and A12 guard) before conversion attribution runs on the fetched data.
3. A4, A6, A7, A9 — then re-run the affected reports and record whether any published number moves.
4. Quick wins: B2 (forward the sleep) and B1 (register `slow` or drop the filter) — about two-thirds
   of the copy-trade test wall time.
5. Then B3/B4 consolidation into `backend/data/copy_trade/research/` and the C items, profiling
   first.
