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
