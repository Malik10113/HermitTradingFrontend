# Session master — 2026-12-04 volatility/trend-aware copy-trade exits

## Goal

Implement `docs/COPY_TRADE_VOLATILITY_TREND_HANDOFF_2026-12-04.md` end to end: replace the
fixed-percentage stop/take grid with per-trade probability-variance levels, add chase/trend/vol
regime gates and wallet-behavior filters, reproduce the wallet diagnostic, freeze a new
registration, run the full study once, and report it without a profitability claim. Owner
defaults were frozen (all `A`).

## What shipped

- `backend/data/copy_trade/volatility.py` — log-odds realised + deadline variance, same-second
  collapse, explicit `missing_tau`/`missing_spread`/`insufficient_history`.
- `backend/data/copy_trade/adaptive.py` — `stop = k_s·σ`, `take = r·stop`, `c_max·p(1-p)` cap,
  tick clamp, gate reasons.
- `backend/data/copy_trade/wallet_behavior.py` — sold-before/after-entry/no-sell, complement
  recorded as `complement_exit_unmodeled`, add-on flag.
- `backend/data/copy_trade/model.py` — additive, non-mutating `PrintIndex.window_before`.
- `backend/data/copy_trade/sltp.py` — opt-in `AdaptiveSignal` path, pre-walk gate counters,
  entry-VWAP re-anchoring, `reentry`/`permanent` position policy, `ever_seen` for
  `missed_close`. Fixed-grid path unchanged when the new arguments are absent.
- New registration `docs/copy_trade_volatility_trend_preregistration_2026-12-04.json` and note,
  canonical hash `sha256:6dc5d186a6cc529547522a48dc25b5b142fef6406ba94b88e920cb030fdbfc22`.
- `scripts/copy_trade_wallet_behavior_diagnostic.py` — §6 read-only diagnostic, 31 KB artifact.
- `scripts/copy_trade_volatility_trend.py` — cohort × delay × sizing × profile × ablation runner
  with a forked delay-level pool, deterministic artifact and note.
- `docs/COPY_TRADE_VOLATILITY_TREND_RESULTS_2026-12-04.md` — committed results summary.
- Tests: 8 new copy-trade test files/mods; `data` domain 1,076+ tests green.

## Landed commits

| Commit | What |
|---|---|
| `a1290a1` | frozen contracts skeleton |
| `4781ec5` | volatility + adaptive modules |
| `9725d04` | wallet-behavior classifier |
| `a93b52a` | `PrintIndex.window_before` |
| `2f420f6` | registration JSON/note/hash |
| `0fabb6f` | adaptive engine path, gates, re-entry |
| `4b726fa` | wallet-behavior diagnostic |
| `30587cd` | runner + integration test + domain mapping |
| `fd3a5e9` | forked delay-level parallelism |
| `b55d3cc` | review fixes: same-second variance, complement buys, day-aligned threshold, prepared frame, paths |
| `147563e` | review fixes: read the window parameter, align registration/hash, discriminating `missed_close` test |
| `0d9bc35` | threshold once per UTC day (performance) |
| `be143c1` | results note |
| `e3a356e` | threshold day-alignment docs/tests |
| `2aaaee2` | results-note corrections |

Audit trail: `/tmp/opencode/parallel/1204-1120/` (ledger, plan, briefs, reports, logs).

## Decisions

| Decision | Why | Alternative rejected |
|---|---|---|
| Collapse same-second prints to the last price, then logit differences | A `1e-9` minute floor inflated variance ~1e9 and capped every stop | Clamping variance after the fact; no test covered duplicates |
| `τ` = observed match end, else resolution timestamp | Handoff §5.2 names both; missing τ disables the deadline term and is recorded | Nominal match duration (forbidden) |
| Levels computed at signal price, re-anchored at entry VWAP | Sizing runs before the fill; matches the existing fixed-grid proxy and "levels fixed at entry" | Sizing after the fill (reorders the engine) |
| Day-aligned trailing 30-day volatility percentile | Keeps the threshold point-in-time and makes it O(days), not O(signals×window) | Per-signal sliding percentile (blew the 30-min run cap) |
| Re-entry after close, no pyramiding | Handoff §5.6 default A; keeps one position per token | Add-on policy B (needs a position ledger) |
| Fixed-grid ablation = one representative cell (`2000/5000` bps, `first_fill_past`) | A full 21-cell grid is the prior study, not this ablation | Re-running the monthly-selection grid |

## What was measured

- `scripts/test_domains.sh --all` → data, indicators, engine, api, frontend, tooling pass;
  e2e skipped (`HTF_E2E` unset). No failures.
- Full study: exit 0, about 50 min wall, artifact `var/factors/copy_trade_volatility_trend.json`
  15.4 MB, note 67 KB, one `sha256:` token = registration hash.
- Diagnostic: exit 0, 31 KB artifact; Cohort A 30 s class shares 0.84 % sold before / 46.88 %
  sold after / 52.28 % no sell.
- Cohort A, 30 s, Conservative, fixed stake, full gates, `first_fill_past`: net excl fees
  −$9,198.32, gross −$8,329.37, slippage $868.94, 15,292 closed.
- Same cell, representative fixed grid: net −$1,778.76; wallet-only: net −$7,591.25.
- Cohort B (hindsight, not pooled): full gates $877.18, fixed grid $1,088.32, wallet-only $618.73.
- Adaptive full gates were worse than the representative fixed-grid cell in both cohorts at 30 s;
  Cohort B was mixed across delays. No profitability claim is made.

## Review history

- Clean-context review 1: **BLOCK** — same-second variance (blocker), future-tau concern,
  complement buys always zero, threshold window mismatch, note `missing_spread` claim, minor
  `missed_close`/trend/prepared-frame/path issues. Fixed in `b55d3cc`, `147563e`, `0d9bc35`.
- Review 2: **BLOCK** — hard-coded window parameter, registration estimator contradiction,
  vacuous `missed_close` test. Fixed in `147563e`.
- Review 3: **PASS** on the fixes, with latent nits (note still hard-codes "30 days" prose; the
  order-flow "enabled" branch is unreachable under the registration guard).
- Accepted risks: `τ` is the observed match end/resolution timestamp as the handoff specifies
  (not a scheduled end); trend-unavailable signals are counted and treated as neutral; the
  artifact's `code_version` is `0d9bc35` while later doc commits exist; fork after polars threads
  emits a Python 3.13 `DeprecationWarning` but no deadlock was observed; `var/` artifacts are
  regenerated, not committed.

## Open questions

- Should `τ` use a **scheduled** match end rather than the observed end/resolution timestamp?
  A pre-match fixture end would remove the last future-information objection; it needs a data
  column and a new registration.
- Should trend-unavailable signals skip the trend gate explicitly instead of passing as neutral?
  Needs a per-signal availability flag (a contract change) or a separate gate.
- The note prose hard-codes "30 days" in two places while the computation reads
  `vol_percentile_window_days`; a non-30 registration is currently rejected, so this is latent.
- e2e was not run; install `@playwright/test` and run `HTF_E2E=1 scripts/test_domains.sh --all`.

## Next step

Run a fresh session to address the τ scheduled-end question and the trend-availability gate; keep
the same registration/run-hash discipline and re-run the study only after a new registration.
Do not start an unrelated objective in the cached parallel session.

Trail learning: `.trail/learnings/2026-12-04-copy-trade-volatility-trap-same-second-malik10113.md`.
