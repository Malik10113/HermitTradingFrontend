# Session master — 2026-12-18 — Challenge engine (C1 + C2) and the first zero-edge grid

> Implements C1 and C2 of `docs/SESSION_MASTER_2026-12-18_CHALLENGE_PIVOT.md`, plus the tape fee check and
> book-coverage check. Every number below is simulation output on fair, zero-edge bets, or arithmetic on cited
> inputs. Nothing here says a challenge can be passed profitably.

## Scope agreed with the owner (in chat, 2026-12-18)

- Build C1 (FP 10K rules as data) and C2 (engine, zero-edge ceiling tests, convention grid), check whether the
  tape stores fees, and draft the C3 and C6 pre-registrations. C3 to C6 themselves are deferred.
- **OFF-SPEC confirmed** at the proposed locations: engine `backend/data/challenge/`, firm rules
  `docs/challenge/firms/`, outputs `var/challenge/`.
- Subagents ran on `claude-agent/haiku#high`, by owner instruction.

## Landed (pushed to `origin/master`, `595c949..dd5c59d`, plus this doc)

| Commit | What |
|---|---|
| `868b532` | Skeleton: frozen contracts (`rules.py`, `engine.py`, `policies.py`, `closed_forms.py`, `loader.py`, `grid.py`) and the frozen acceptance harness `tests/data/test_challenge_acceptance.py`; `challenge` test group |
| `4e482dd` | `docs/challenge/README.md`; DRAFT pre-registrations for C3 (edge map) and C6 (CLV deciles) |
| `4117c07` | C1: sourced loader and `docs/challenge/firms/fundingpredicts_10k.json` (URL, read date and tier per field; conflicts list) |
| `e630e41` | C2: path simulator, `FixedSharesPolicy`, `TargetCappedPolicy`, closed forms |
| `747ca9f` | C2: convention grid and `scripts/challenge_grid.py` (`grid.parquet` and `manifest.json` under `var/challenge/`) |
| `0ae26fb` `16ae7b7` `02f9b39` `9770138` `1b270f0` `b2ad3a5` | Review fixes (rules, docs, engine, CLI) and re-review fixes |
| `dd5c59d` | Trail learning |

Verification:
- `scripts/test_domains.sh --group challenge` passes (131 tests).
- `scripts/test_domains.sh --all` passes: data, indicators, engine, api, frontend and tooling. e2e is skipped, as
  usual, because there is no built app.
- `trail check` shows no conflicts.

## Checks answered

- **Fees on the tape (open question 5): no.** `football_moneyline_tape.parquet` has no fee, rate or rebate
  column. The rate cannot be rebuilt from the tape, so 1× against 2× stays open. The repo's 1× formula is
  `backend/data/copy_trade/fee_regime.py:199-212`. The grid's 2× is labelled "stress, unverified". The SII
  trades source was not checked.
- **L2 book coverage (open question 9): good for 2026, none before.**
  - `polymarket_orderbooks_compact` runs from 2026-01-01 to 2026-10-21, with no June or July partitions.
  - 999 of 1,006 matches have a snapshot within ±10 minutes of kickoff. 1,004 have in-play snapshots.
  - `backend/data/books.py` does not enforce the 60 s staleness rule or the 6 h quiet-book cap.
  - Its `_files` can miss the next month's partition for a kickoff near a month end.
  - Recon notes are in `/tmp/opencode/parallel/1218-chal/reports/F1-R2-notes.md` and may be cleared.

## First model run: FP 10K, zero edge

Command:

```
uv run python scripts/challenge_grid.py --firm docs/challenge/firms/fundingpredicts_10k.json \
  --policy fair84_capped=capped:0.84:0.84:715:1 --policy fair50_fixed=fixed:0.5:0.5:200:1 \
  --policy fair30_fixed=fixed:0.3:0.3:300:2 --n-paths 10000 --seed 20261218
```

The output is `var/challenge/funding_predicts_standard_10k_95653af2872a/`: 216 rows (72 cells × 3 policies),
4 min 20 s, 83 MB peak. Every bet is fair (win probability equals price), with no spread and fee rate 0.05.
The largest standard error per cell is 0.005.

| Policy | P(pass), min–max over grid | Mean breach (floor / daily) | Timeout | Fee 1× vs 2× |
|---|---|---|---|---|
| 84¢, target-capped, 715 sh, 1/day | 33.7–34.2% | mostly floor; daily 7.4% | ≈0 | 34.2% vs 33.7% |
| 50¢, 200 sh, 1/day | 18.1–20.9% | floor | 2.5% | 20.9% vs 18.1% |
| 30¢, 300 sh, 2/day | 18.7–21.5% | floor | ≈0 | 21.0% vs 18.9% |

The zero-edge ceiling L/(T+L) is 40%. No cell exceeds it.

### What the model is saying

- **Lever:** the target-capped favourite path dominates, at about 34% against about 20% for small even-money
  bets.
  - A small-bet policy suffers from the **trailing end-of-day floor**. Every winning day raises the floor until
    it locks at the start, so each later loss counts against a cushion that has already shrunk.
  - This is the rule that binds, not the daily loss limit.
- **Correction to the pivot doc's illustration (CALC):**
  - Five 84¢ wins of 715 shares make 5 × 715 × 0.16 = $572, which is short of $600.
  - The path needs a sixth, capped win, so the fair-price figure is about 0.84⁶ ≈ 35%, not 0.84⁵ ≈ 42%.
  - The simulation gives 34% with fees, which agrees.
- **Failure mix:** for favourites, almost all failures are a single loss. That loss is about $600, which breaches
  the floor, and the floor takes precedence over the daily limit. For small bets, failures are floor breaches
  plus a 2.5% timeout at 50¢.
- **Convention sensitivity in this run:**
  - The fee multiplier is the only axis that moves results by more than noise: 2–3 points for many-bet
    policies and 0.5 points for the capped favourite.
  - Monitoring moves the 30¢ two-a-day policy by 0.6 points.
  - Breach inequality, mark and entry cap are **inert here**, for three reasons:
    - Fees take equity off the dollar lattice, so strict and inclusive breach rarely differ.
    - The spread is 0, so bid, mid and last are the same price.
    - No policy enters above 0.84.
  - So the 13-point breach swing in the research report does not reappear with fees on. A run with zero fees
    on a lattice reproduces it (acceptance harness).
- **Plausibility:** all cells sit below the 40% ceiling and in line with the report's 30% fee-on Monte Carlo.
  The favourite result matches the closed-form 0.84⁶ less fees.
- **What would make it wrong:**
  - FP marks open positions worse than the fill, which matters once a spread is set.
  - FP voids "bold" 715-share sizing (open question 10).
  - The 85¢ cap is really 80¢.
  - The real fee is 2× or more.
  - The trailing floor updates intraday rather than at end of day.

### Research questions this raises (for the next loop, on `claude-agent/haiku#high`)

1. FP's exact trailing-drawdown wording: is the floor updated at end of day or intraday, and does it lock at
   start? This is the binding rule.
2. FP's "unrealistic sizing" clause. Does a 715-share single-event bet at 84¢ trip it? This is the lever
   behind the 34%.
3. The fee multiplier: look for a realised-fee source, for example a fee column in the SII trades, to settle
   1× against 2×.

## Plan log rows (append to the pivot doc's log on its next edit)

| Date | Change | Why | Evidence |
|---|---|---|---|
| 2026-12-18 | C1 and C2 built; FP 10K zero-edge grid run | Spec next step 4 and 5 | This file; `var/challenge/funding_predicts_standard_10k_95653af2872a/manifest.json` |
| 2026-12-18 | Illustration corrected from 5 to 6 wins (≈35%, not 42%) | Arithmetic: 5 × 715 × 0.16 = $572 < $600 | This file |
| 2026-12-18 | Next runs must set `half_spread` (about 1¢) | The mark and breach axes were inert at zero spread | Grid pivots above |

## Unresolved and accepted risk

- **Not modelled.** The engine docstring declares these:
  - settlement delay, LFMP and void rules;
  - the live-sports hold and the firm reset timezone;
  - book-walk fills and partial fills;
  - multi-step open positions;
  - the conflicts not varied by the grid (consistency, fee rate including 0.03 from FP's table, max days and
    lock-at-start), which are listed in the README.
- **Accepted minor review findings.** These are logged in `/tmp/opencode/parallel/1218-chal/ledger.json`:
  - the entry band is checked on the quote, not the fill;
  - a 10,000-day cap applies when `max_days` is ND;
  - draws are not paired across grid cells;
  - truncation at `MAX_BETS_PER_DAY` is not counted;
  - the manifest's `git_sha` ignores a dirty tree.
- **Pre-registrations are DRAFT.** The owner still has to set thresholds, the split and the ledger path.
  Checking later months is one counted reveal.

## Next steps

1. Add a spread (about 1¢) and the FP 0.03 and 0.10 fee conventions as grid axes, which needs a spine change to
   `Conventions`. Then rerun.
2. Run the three research questions above, then resolve open questions 1, 4, 7 and 10 with FP in writing.
3. Owner: finalise the C3 and C6 pre-registrations, then build C3 (edge map).

**Start a fresh session for the next objective.**

---

## Follow-up (same day): FP rules from first-party sources, owner decisions, second run

### Sources

- The earlier research read only the rendered FAQ, whose answers are hidden. All 88 answers are in the page's
  `FAQPage` JSON-LD, and the terms PDF downloads normally from `/legal/terms-and-conditions.pdf` (effective
  21 May 2026).
- The text, hashes and an item-by-item summary are archived in
  `docs/challenge/firms/sources/fundingpredicts_2026-12-18/`.
- Every field in `fundingpredicts_10k.json` now cites the FAQ (tier 1P). All earlier conflicts are resolved.

What the sources settled:

| Question | Answer (FAQ item) |
|---|---|
| Trailing floor: end of day or intraday? | End of day. It follows the EOD balance and locks at the start balance [7]. Reset is 12:00 AM ET [9]. |
| Time limit | **30 days**, not 45. One free 15-day extension if at least breakeven, available with 7 days left [13][14][25]. |
| Entry cap | ≤ 0.85 [11][48]. No floor. |
| Consistency at 10K | 50% in evaluation [25]; 35% when funded [38][39]. |
| Fee | Polymarket's published taker fee, sports 0.05 [26]. The table's "0.75%" contradicts FP's own worked example, so it is treated as a typo. |
| Big single bets | Banned without a number: "outsized single bets", "all-in trading: concentrating a substantial portion of allowable risk into a single market or event", martingale [49][50]; terms §7.1 "all-or-nothing wagering". |

### Owner decisions (2026-12-18)

- Open positions are valued at the worst price (bid). The default grid uses `mark = bid` only.
- Polymarket's published fee is correct. The default grid uses `fee_multiplier = 1.0` only; the 2× reading is
  dropped.
- Anything FP does not state follows Polymarket:
  - one match's outcome markets are one "event" for the share cap;
  - voided or postponed markets settle by Polymarket's rules (not modelled).

### Code (`77e66a4`)

- `FirmRules` gains `extension_days`, `extension_window_days` and `extension_requires_breakeven`. The engine
  takes the extension at the first eligible day end.
- Both policies gain an optional `max_risk_usd`, the cash at risk per bet. It is a scenario parameter, not a
  firm rule, because FP gives no number. The CLI spec takes it as a seventh field.
- The challenge test group passes, with new tests for the extension, the risk cap and CLI parsing.

### Second run: FP 10K, zero edge, half-spread 1¢, bid mark, published fee

Output: `var/challenge/funding_predicts_standard_10k_0673cf78eea7/`, 6 policies × 4 cells, 10,000 paths, seed
20261218. The largest standard error is 0.005. Each P(pass) below is a range over breach × monitoring.

| Policy | Max risk per bet | P(pass) | Main failure |
|---|---|---|---|
| 84¢, target-capped, 715 sh, 1/day | ~$608 (all-in) | 34.2% | floor 59%, daily 7% |
| 84¢, target-capped, risk ≤ $200, 1/day | $200 | 4.7% | daily 95% |
| 84¢, target-capped, risk ≤ $100, 3/day | $100 | 6.5–8.1% | floor or daily; timeout 9–19% |
| 50¢, 200 sh, 1/day | ~$102 | 18.8–18.9% | floor 78–79% |
| 50¢, risk ≤ $100, 3/day | $100 | 10.3–16.0% | daily (continuous) or floor and daily (eod) |
| 30¢, 300 sh, 2/day | ~$93 | 18.7–19.0% | floor 81% |

### What the model is saying (qualitative read)

- **Lever.** The only path above 20% is the all-in favourite, and FP's FAQ and terms prohibit exactly that.
  Without all-in sizing, zero-edge pass rates are about 19% at best, against a 40% ceiling.
- **Binding rules.**
  - The **daily loss limit ($200)** binds as soon as the risk per bet reaches $100 with two or more bets a day,
    or $200 with one. A single loss then fails the day.
  - The **trailing EOD floor** binds for one-bet-a-day policies.
- **Favourites under a risk cap are worse, not safer.** At 84¢ a win pays about 15% of the risk, so reaching
  $600 takes 17 to 34 consecutive-ish wins.
- **Conventions.**
  - Breach inequality makes no difference with spread and fees, because equity leaves the dollar lattice.
  - Monitoring matters only when several bets are made a day: end-of-day checks pass more often, because a
    losing bet can be recovered before the check.
  - The bid mark (1¢ half-spread) does not move one-bet-a-day results.
- **Plausibility.**
  - Every cell is below L/(T+L) = 40%.
  - The 84¢/$200 cell matches arithmetic: about 17 wins needed, 0.84¹⁷ ≈ 5%.
  - Against the earlier zero-spread run at 1× fee, the 1¢ spread costs about 2 points for the 50¢ and 30¢
    policies and nothing visible for the capped 84¢ one.
- **What would make it wrong.**
  - FP tolerates more concentration than a $100–$200 cap. The threshold is unknown; asking FP for a number is
    now the single most valuable question.
  - The daily loss limit counts the bid valuation of open positions.
  - The extension is taken differently.
  - A real edge exists: each point of edge adds pass rate roughly in proportion to the total staked.
- **Break-even (CALC).** At about 19% P(pass), the $85 fee needs about $450 of expected payout per pass, before
  the 90% split and FP's $600 first-cycle cap.

### Next steps (replaces the list above)

1. Ask FP in writing what risk per event counts as "all-in" or "outsized". This is now the binding unknown.
2. Optimiser (C4) over risk per bet, bets per day and price band under the daily-limit and floor constraints.
3. Owner: finalise the C3 and C6 pre-registrations. An edge estimate (C3) is the only lever left above about 19%.
