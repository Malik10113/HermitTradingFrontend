# Session master — 2026-12-19 — edge3: data defects fixed at the source, calibration fixes, 4-round research loop

> Follows `docs/SESSION_MASTER_2026-12-19_EDGE2_C3V2.md`. Owner request: "fix data issues and calibration issues, then
> run edge tests continuously using internet research" → owner-chosen: a 4-round research loop in this session,
> pre-2026 data only (no reveal), public-source network checks allowed, Haiku subagents, "work auto".
> Every number is a descriptive statistic of 2025 kickoff months scored out of sample by month (expanding window).
> Nothing here says any policy is or will be profitable. **No 2026 month was loaded; no holdout reveal was spent.**

## 1. Data defects — diagnosed and fixed

| Defect | Root cause (recon) | Fix | Effect |
|---|---|---|---|
| Lifecycle: 179 pre-2026 rows with 0-min (or 50-day) durations, impossible clock times | Cached pre-2026 ESPN keyEvents `wallclock` values are **ingest timestamps**, not match time; `extract_wallclocks`/`process_fixture` accepted any pair; old rows were carried forward unvalidated | `lifecycle.observed_rejection` (duration 100–180 min, kickoff −30/+120 min of ESPN header, halftime 30–75 min, second half 0–40 min after halftime); carried rows re-derived; builder `lifecycle-1.1.0` (`c3894b9`) | Rebuilt: 1,701 rows; 179 rejected → `phase = unknown` (no time substituted). Nothing recoverable: no observed wallclock exists for them |
| Tape: post-result prices labelled `pre_match` (e.g. 0.999 hours "before" kickoff) | SII-derived tape **timestamps drift 0 to ~17 h** from Polymarket's clock in 2024-10..2025-10 (piecewise; prices match exactly by tx hash); 2025-11+ ≈ clean | New registered dataset `polymarket_trade_clock`: Polymarket Data API v2 trades for all 3,051 conditions (1.52 M rows, no wallet fields); `build_inputs(clock_path=…)` re-times every fill by transaction and recomputes phase, minute and kickoff prices (`a19dce3`, `80b58f4`, `ba09197`) | 1,654,310 of 1,654,449 fills re-timed (99.99 %); min match coverage 0.983; **0 matches** now look decided at kickoff (was 73) |

**Consequences for earlier work.**

- **Superseded results.** Pre-fix 2025 phase/timing numbers in C3 v1 (`edge_map.py`), edge2 (run `4f81e82a8ae0`) and
  2025 copy-trade work used drifted timestamps and implausible kickoffs. Treat them as superseded.
- **Factor data version.** The lifecycle rebuild changed `factor_data_version`. The pinned copy-trade v2 acceptance test
  now skips with that reason (`tests/data/test_copy_trade_entry_filter_grid.py`).
- **Not rebuilt.** The derived `trader_tape_events.parquet` itself was **not rebuilt**. Its `phase`/`close_price_yes`
  columns remain clock-drifted; only edge2 re-times.

## 2. Calibration and reporting fixes (`27400e8`, `5083969`, `8d6182c`)

- **Mirrored fits.** Calibrators had been fitted on YES and NO tokens, a mirrored duplicate that forced the intercept to
  0. They now fit on YES only, and NO tokens are priced as 1 − g(1 − p).
- **Koning–Zijm test.** Now run on YES tokens with a rank check. A rank-deficient design returns null with a reason,
  never 1.0.
- **Pooled table.** Carries the `clv`/`calib` split and `estimand_kind` (outcome / price_path / predicted /
  efficiency).
- **Run key.** Hashes the git sha and dirty flag.
- **Determinism.** `common.cluster_mean` sums in sorted order. A flaky Poisson test that had passed only on
  float-summation noise is fixed.
- **Scored months.** Only 2025 months are scored (`SCORE_MIN_MONTH`). The consensus entry window is the last 2 h.

## 3. Research loop (web research → implement → run → review)

| Round | Technique (evidence) | Module |
|---|---|---|
| R1 | YES/NO side (SSRN 7552098 default-outcome overpricing); draw/leg (Deschamps & Gergaud 2007; Angelini et al. 2022); price-trend fade (EJOR 2018; Vizard SSRN 4542265); latency-robust late favourite (Whelan et al., Betfair) | `conditional.py` |
| R2 | Maker-side passive fills (Akey et al. 2026, CEPR DP21615; arXiv 2612.15568); consensus-divergence selection from pre-closing odds (Kaunitz et al. 2017) | `maker.py`, `consensus.py` |
| R3 | Order-flow imbalance (SSRN 7520438; counter-evidence arXiv 2612.15568) and all-trade 60-min trend | `flow.py` (+ `ofi_30`, `trend_60` entry columns) |
| R4 | Popular-side sentiment (Forrest & Simmons 2008, Applied Economics) | `sentiment.py` |

**Review.** Two clean-context shards: DATA (0 blockers, 4 majors) and RES (1 blocker downgraded, 2 majors). All were
fixed, except RES-001, which is reclassified: CLV estimands measure against a later price by design and are labelled
`price_path`. Minors are accepted.

## 4. Results — run `var/challenge/edge2/41d83653a37e` (git `ba09197`, 6 scored months 2025-05, 08..12)

**Run summary.**

- **Size:** 30 variants, 1,101 eligible cells.
- **Flags:** 78 per-family BH flags; 53 survive a *global* BH at q = 0.05.

**Latency check.** With goals and cards visible 300 s after the ESPN wallclock
(`scratch/lag300/out/131dcd7eb8ab`):

- **Gone:** all Poisson and late-favourite "near event" flags.
- **Null:** in-play taker favourites with no event in the prior 5 min (85–95¢: −0.5¢, 542 matches).
- **Read:** taker in-play signals are event latency.

**What survives (exploratory, in-sample to 2025; not findings).**

1. **Passive (maker) buys on favourites.** Fee 0; edge is conditional on being filled, and queue position and unfilled
   orders are unobserved.
   - **In-play, no event in the prior 5 min:** 65–75¢ +4.9¢ (95% CI +2.7 to +7.2, 627 matches); 75–85¢ +4.9¢ (+2.8 to
     +6.9, 648 matches). Positive in all four leagues.
   - **Pre-match 85–95¢:** +4.6 to +6.4¢ in four timing cells, each 124–144 matches, stable across 5–6 months. Pooled
     over all pre-match timings: +2.7¢ (CI −1.4 to +6.8).
   - **Maker CLV:** +0.2 to +1¢ almost everywhere. This is mostly bid-ask bounce and not an edge by itself.
2. **Taker pre-match favourites 85–95¢.** +6.4¢ fill-weighted (70 matches). Match-weighted it is not flagged; fragile.
3. **Null or uninformative:**
   - YES/NO side pre-match, draw leg pre-match, trend fade, OFI, popularity: no robust flag. The popular-side and
     trend-fade flags rest on 18 and 54 matches.
   - Consensus selection: too few selected matches after the 2 h window.
   - C4's 25–35¢ band: no positive flag.

## 5. Open items for the owner

1. **Maker edge feasibility.** Do the funded-challenge rules allow resting limit orders on Polymarket, and what fill
   rate would a small bid get? The +4.9¢ is the realised edge of fills that happened, not of orders placed.
2. **Rebuild `trader_tape_events` with the clock?** Other studies (copy-trade, factors) still read drifted timestamps.
3. **Registration.** Register a confirmatory maker-favourite test before any 2026 reveal. Today's numbers chose the
   cells, so 2025 cannot confirm them.
4. **Pinnacle.** Fresh Aug–Dec 2025 closes are still unavailable (ESPN also now returns HTTP 403 to the backfill).

## 6. Landed and verified

- **Commits:** `8612d21..HEAD` on master, pushed.
- **Gate:** `scripts/test_domains.sh --all --jobs auto` passed on the final tree (data, indicators, engine, api,
  frontend, tooling; e2e skipped).
- **Ledger and briefs:** `/tmp/opencode/parallel/1219-edge3/`.

**Start a fresh session for the next objective.**
