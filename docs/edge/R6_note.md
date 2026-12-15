# R6 note: response policy, fixed instants, attribution

> Historical simulation research only. Nothing here says a strategy is or will be profitable. Net figures are
> under the stated execution profile. Months 2026-01..05, 08 and 09 are revealed; G3 verdicts are exploratory
> and G4 (confirmatory) has no unseen data yet.

Registration: `docs/edge/R6_registration.json` (hash `sha256:3d8a68e2bc0f31d412ea25ddbb61bcfa3866ef11a23da6738da0daf779f74d37`).
Variant `r6_response`. Code `3ed4244d3c51650605614a5c34abb3dbfa0da41b`, dirty = false.
Inputs: R5 `var/edge/r5/r5_picture/` (`events/`, `picture/`, `distortion/`); fixed instants
`var/edge/fixed_instant/summary.json`. Output: `var/edge/r6/r6_response/` (`results.json`, `attribution.json`,
`ledger.parquet`, `manifest.json`, `note.md`, `fixed_instant_summary.json`). Summary: `docs/COPY_TRADE_EDGE_V2_RESULTS.md`.

Verdict vocabulary is the one in `contracts.VERDICTS`: pass, fail, underpowered, no_skilled_set, not_available.

## 1. Verdicts (primary: chosen-delay policy)

Source: `results.json` → `tests`. Primary rows are `exec_source` in {`book`, `book_quiet`}. Mean and interval are
per share; interval is a match-cluster bootstrap.

| Test | Verdict | Matches | Decisions | Mean | 95% CI |
|---|---|---|---|---|---|
| T0: take-and-hold after a skilled buy vs zero | **fail** | 346 | 590 | −0.0163 | [−0.0458, 0.0129] |
| T1: skilled vs matched random entries | **pass** | 154 | 205 | +0.0028 | [0.0005, 0.0056] |
| T2a: skilled vs copy-all taker buys at delay 5 s | **pass** | 346 | 590 | +0.0054 | [0.0037, 0.0072] |
| T3: skilled vs placebo (fresh-only rows) | **pass** | 194 | 194 | +0.0710 | [0.0107, 0.1291] |

Reading each one plainly:

- **T0 fails.** The mean is negative and the interval includes zero. Taking the skilled buy and holding to
  settlement has no measured positive edge in these months.
- **T1 and T2a pass, by less than 0.6 ¢ per share.** The lower bounds are 0.05 ¢ (T1) and 0.37 ¢ (T2a) above
  zero. These are comparisons against weak baselines, not evidence of a positive edge; T0 is negative on the same
  events.
- **T3 passes only because the placebo is worse.** The skilled mean is −0.0163 and the placebo mean is −0.0604
  (`results.json` → `fresh_only.T3.details`). Both are negative. The pass is a difference of two losses.

## 2. Sensitivity: fresh-only rows

Source: `results.json` → `fresh_only`. Only decisions priced from a fresh book (`exec_source` = `book`, age ≤ 60 s).
The skilled arm has 590 decisions, all fresh; the verdicts are identical to §1 (T0 fail, T3 pass). The
fresh-only T3 uses 194 matches.

## 3. Sensitivity: each fixed delay

Source: `note.md` → "Per fixed delay". Every event decided at one delay. These are sensitivity arms, not verdicts.

| Delay (s) | Acted | Clusters | T0 mean [lo] | T3 mean [lo] |
|---|---|---|---|---|
| 1 | 649 | 367 | −0.0162 [−0.0437] fail | +0.0370 [−0.0228] fail |
| 5 | 649 | 366 | −0.0152 [−0.0443] fail | +0.0346 [−0.0233] fail |
| 15 | 647 | 365 | −0.0148 [−0.0421] fail | +0.0357 [−0.0229] fail |
| 30 | 643 | 364 | −0.0152 [−0.0425] fail | +0.0425 [−0.0180] fail |
| 60 | 520 | 322 | −0.0311 [−0.0637] fail | +0.0588 [−0.0108] fail |

Two points. First, the chosen-delay T3 pass does not reproduce at any single fixed delay: at 5 s T3 is +0.035 with
lower bound −0.023, which is not significant. Second, the chosen-delay policy pools delays, and pooling by the
best-looking delay can mislead; the per-delay table is the check against that (see the trail learning on pooled
delay selection, recorded in `ledger.followups`).

## 4. Thresholds θ

Source: `results.json` → `theta`, quantile `RESPONSE_THETA_QUANTILE` = 0.95 of the placebo null, fitted on earlier
months only.

| Month | θ | Placebo statistics used |
|---|---|---|
| 2026-01 | none | 0 |
| 2026-02 | none | 0 |
| 2026-03 | 0.0166 | 2,224 |
| 2026-04 | 0.0258 | 3,189 |
| 2026-05 | 0.0334 | 3,866 |
| 2026-08 | 0.0466 | 4,364 |
| 2026-09 | 0.0496 | 4,422 |

θ is undefined for the first two months because no earlier placebo statistics exist. The skilled predictions for
delays 1–900 s are 0.27–0.37 per share (`docs/edge/R5_note.md` §3), far above every θ. In practice the decision
rule buys every skilled event that reaches the book, so the rule reduces to "copy the skilled buy".

## 5. Quiet-book rule: priced zero skilled copy decisions

Source: `results.json` → `fallback.skilled_quiet_rows` = 0; `tests.T0.details.skilled_quiet_rows` = 0. A
`book_quiet` state (`book.book_state_expr`) needs the snapshot to be older than 60 s with no taker print after it,
up to 6 h. A skilled copy decision is taken just after a skilled taker buy, and that buy is itself a print after
the last snapshot on that token. So the snapshot is never "quiet" at the decision. The rule is structurally unable
to price copy decisions right after a fill. It could only apply at instants with no print since the last snapshot;
`docs/edge/QUIET_BOOK_PROBE.md` measures how often that is true. Fallback rate for skilled rows: 0.0 (0 rows).

## 6. Arms

Source: `results.json` → `arms`. Exploratory: these are not registered verdicts.

| Arm | Rows | Fill rate | Mean realised (filled) | Other |
|---|---|---|---|---|
| take_hold (skilled, hold) | 590 | — | −0.0163 | fallback rows 0 |
| take_exit (skilled, sell at exit) | 590 | 0.632 | −0.0071 | fallback rows 217 |
| maker_bid (skilled, bid with wait T = 300 s) | 4,750 | 0.737 | +0.0277 | adverse selection +0.0313 |

Maker bid, stated carefully:

- The fill rate is 0.74 and the mean realised edge of filled bids is +0.028 per share.
- "Adverse selection" here is defined in the artifact as mean(y − entry | filled) − mean(y − entry | unfilled).
  Its value is +0.031, so the filled bids did better than the unfilled ones. That is the reverse of the classic
  adverse-selection pattern. It is not evidence that makers are protected from it.
- The fill model has **no queue position**: a bid is assumed filled at its price when the book crosses. Real
  fills at a maker bid depend on queue position, so this arm is optimistic. It is exploratory.

Take-exit: 217 of its rows fell back from the book to the Conservative fallback, so its rate and mean mix two
execution sources. It is reported, not used.

## 7. Fixed instants (state strategy, one registered hypothesis)

Source: `var/edge/fixed_instant/summary.json`. Unconditional buy of every outcome token at each instant, measured
at settlement (`edge_settle`). Per-share mean edge, book-priced rows:

| Instant | n (book) | Mean [95% CI] | T0 verdict |
|---|---|---|---|
| ko_minus_1h | 2,478 | −0.0089 [−0.0092, −0.0085] | underpowered (MDE 0.0519) |
| kickoff | 4,532 | −0.0103 [−0.0105, −0.0100] | fail |
| ko_plus_15m | 4,512 | −0.0111 [−0.0118, −0.0105] | fail |
| half_time | 0 | not available | not_available (no half-time wallclock; 5,628 rows with `no_lifecycle`) |

The unconditional buy-everything result is about the crossing cost (roughly −0.01 per share). It is the baseline
against which a state rule would have to beat. No state rule was run on these instants.

## 8. Attribution (diagnostic)

Source: `attribution.json`; ledger `ledger.parquet`, 924 rows. Identity (checked in code, asserted in
`attribution.ledger_rows`): realised = own_edge − absorbed − clock_news − spread_impact − fee. Means per share at
delay 1 s (n = 587, the group that holds most rows): own_edge −0.0358, absorbed −0.0036, clock_news −0.0003,
spread_impact +0.0057, fee +0.00001, realised −0.0377. The identity holds on these numbers to rounding.

By moment type (`results.json` / `attribution.json` → `groups.moment_type`): crowd (n = 568) realised −0.0379;
quiet (n = 343) realised −0.0262; news (n = 13, 12 matches) realised +0.0414. The news group is too small to read.

By phase: in-play (n = 397) realised −0.0264; pre-match (n = 527) realised −0.0370.

Each group carries match-clustered and wallet-clustered intervals in `attribution.json`. Groups with few
clusters have wide intervals; none is a verdict.

## 9. Limitations recorded for this run

- Fallback rate: 0 skilled rows fell back to Conservative (`fallback.skilled_fallback_rate` = 0.0). Placebo fallback
  rows 0. The R6 verdict rows are therefore all book-priced.
- G4 (confirmatory): `not_available`. `g4.n_unseen_settled_matches` = 0: no settled match after the registered
  test months exists yet. G4 needs settled matches from months not yet revealed.
- Red cards are not modelled in fair value (flagged in the roadmap; `ledger.followups`).
- The distortion model used for ranking is miscalibrated for skilled events (`docs/edge/R5_note.md` §3).

## 10. Reproduce

```bash
uv run python scripts/edge_r6.py --r5-dir var/edge/r5/r5_picture --fixed-instant-dir var/edge/fixed_instant \
  --registration docs/edge/R6_registration.json --out var/edge/r6 --variant r6_response
```

Each run is a counted reveal. Read `results.json` rather than re-running.
