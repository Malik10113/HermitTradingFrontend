# Session master — 2026-12-18 — C4 policy search and the books.py month window

> Follows `docs/SESSION_MASTER_2026-12-18_CHALLENGE_ENGINE.md` (next steps 2 and the book-coverage finding).
> Every number below is simulation output on fair, zero-edge bets, or arithmetic on cited inputs. Nothing here
> says a challenge can be passed profitably.

## Scope agreed with the owner (in chat)

- Build C4 (policy search) and fix `backend/data/books.py`. Run the `/parallel` skill with subagents on
  `claude-agent/haiku#high` (owner instruction).
- C4 has no edge posterior yet, because C3 is not built. The edge is therefore an explicit **scenario input**
  (`win_prob = price + edge`, default 0), and the manifest says so.
- **books.py scope decision.** Only the month-end partition bug was fixed.
  - The 60 s staleness rule is already enforced per fill in `backend/engine/execution.py:715`.
  - A "6 h quiet-book cap" exists only in the copy-trade edge spine. Adding it to the Book profile would
    contradict AGENTS.md §7.1 (stale → Conservative), so it was not added.

## Landed (`6e3b030..`, pushed with this doc)

| Commit | What |
|---|---|
| `8ac90f6` | Skeleton: frozen `optimiser.py` contracts, CLI stub, frozen acceptance harness, `challenge` group entries |
| `93b6b4f` | README: C4 section, CLI section retitled, gaps listed |
| `95eabce` | `books._files` also reads the month after the event month (in-play past a month end); 7 tests |
| `29e1a1f` | Spine fix to the acceptance harness: strict breach shifts the lattice floor one step (oracle bug, mine) |
| `a6496d0` | C4 bodies: `Candidate`, `candidates`, `search`, `robust_choice`; 15 tests |
| `e8648c4` | `scripts/challenge_optimise.py`: `search.parquet`, `robust.parquet`, `manifest.json`; 9 tests |
| `32a362f` | README marks C4 as implemented |

How C4 works:
- A candidate is a combination of policy kind, price, risk per bet and bets per day.
- Shares are set to `risk_usd / (price + half_spread)`, and the same value is passed as `max_risk_usd`.
- Every candidate runs over the full convention grid with one seed.
- The robust choice per edge maximises the **worst-case** P(pass) over the grid cells. Ties go to the higher
  mean, then the lower risk, then the label.

Not done, and declared in the code:
- no dynamic programming over account state;
- no edge posterior;
- no P(paid | pass) term.

Verification:
- The `challenge` group passes on trunk.
- `scripts/test_domains.sh --all --jobs auto` passes (1032 s): data, indicators, engine, api, frontend, tooling; e2e skipped (no built app).
- Review shard S1 (optimiser and books) found no blockers. Findings are accepted and logged in
  `/tmp/opencode/parallel/1218-c4/ledger.json`.
  - S1-001 is by design: candidates are filtered on the firm's entry band. A cell with an `entry_cap_override`
    shows up as engine rejections.
  - The minors are: silent drop of ±inf prices when a band is set, a 3+-cell mean tie-break that depends on
    float summation order, NaN SE not rejected, duplicate grid cells not rejected, and an unpinned all-null
    p_pass path.

## Model run: FP 10K, zero edge, C4 search

Command:

```
uv run python scripts/challenge_optimise.py --firm docs/challenge/firms/fundingpredicts_10k.json \
  --kind fixed --kind capped --price 0.3 --price 0.5 --price 0.7 --price 0.84 \
  --risk 50 --risk 100 --risk 150 --risk 200 --bets-per-day 1 --bets-per-day 2 --bets-per-day 3 \
  --half-spread 0.01 --n-paths 5000 --seed 20261218
```

The output is `var/challenge/optimise/funding_predicts_standard_10k_0673cf78eea7_c689957b5fda/`: 96 candidates,
4 cells each, 384 rows, 7 min 38 s, 93 MB peak. The largest SE is 0.0063.

| Rank | Candidate | Worst-case P(pass) |
|---|---|---|
| 1 | fixed, 30¢, $150 risk, 1/day | 27.0% (same in all 4 cells) |
| 2 | capped, 50¢, $150, 1/day | 24.0% |
| 3 | fixed, 50¢, $150, 1/day | 22.8% |
| 4 | fixed, 30¢, $100, 1/day | 21.3% |

These are the best worst-case values along each axis, taken over the other axes:

| Axis | Values |
|---|---|
| Price | 30¢ 27.0%, 50¢ 24.0%, 70¢ 18.3%, 84¢ 13.9% |
| Risk per bet | $50 16.9%, $100 21.3%, **$150 27.0%**, $200 12.7% |
| Bets per day | 1: 27.0%, 2: 19.6%, 3: 16.6% |

### What the model is saying

- **Lever.** Few bets, each with a large payoff relative to the target, and each risking just under the daily
  limit.
  - A $150 bet at 30¢ wins about $329 after fee and spread.
  - Two wins with no loss in between pass the challenge; otherwise it takes about three wins.
  - Fewer required wins beats a higher hit rate at zero edge. That is why long shots beat favourites once
    all-in favourite sizing is excluded.
- **Binding rule.** The trailing EOD floor ($400) binds: 73% of paths for the top candidate end in a floor
  breach.
  - The daily limit ($200) is a cliff. At $200 risk, a loss plus fee exceeds $200, so 91% of paths fail on the
    daily limit (30¢, 1/day). At $150 the limit never fires.
  - The 50% consistency rule does not bind for the top candidate. Turning it off leaves P(pass) unchanged at
    27.02%, and turning off the daily limit leaves it unchanged too (CALC check run in session).
- **Failure mix.** One bet a day is mostly floor breaches plus timeouts: averaged over all candidates, 40%
  floor, 23% daily and 28% timeout. Two or three bets a day shift failures to the daily limit, at 48% and 45%.
- **Convention sensitivity.** None for 1/day candidates: breach and monitoring give the same result to four
  decimals. The worst-case and best-case gap is at most 1.2 points, for multi-bet candidates.
- **Plausibility.** Every cell is below L/(T+L) = 40%, with the largest p_pass − ceiling − 4·SE at −0.155.
  - Fixed 50¢/$100 at 17.8% is consistent with the earlier grid's 18.8% for 200 sh at 50¢. That policy risked
    about $102, ran 10,000 paths, and the difference is under 2 SE.
- **What would make it wrong.**
  - FP counts $150 at risk (37.5% of the $400 drawdown) as "concentrating a substantial portion of allowable
    risk", which its FAQ bans without a number. The risk threshold is still the single most valuable question
    to put to FP. The top candidate sits close to whatever the line is.
  - Long shots at 30¢ carry a different realised edge or favourite–longshot bias, which is not in a zero-edge
    run.
  - Mark-to-bid on a wider real spread at 30¢ would cost more than the 1¢ assumed here.

### Research questions (next loop, `claude-agent/haiku#high`)

1. Does FP state, or have users reported, a per-bet risk level treated as "outsized" or "all-in"? Is it phrased
   as a share of the $400 drawdown or of the balance?
2. What are the typical half-spreads for 25–35¢ football moneyline tokens in the L2 store (2026)? This needs a
   read-only scan; no reveal.
3. What does the literature say on favourite–longshot bias in Polymarket football? A bias against long shots
   would cut this lever.

## Plan log rows (append to the pivot doc's log on its next edit)

| Date | Change | Why | Evidence |
|---|---|---|---|
| 2026-12-18 | C4 search built; edge is a scenario input until C3 | C3 not built; no invented edge | This file |
| 2026-12-18 | Zero-edge robust choice moves to long shots under the daily limit (27%) | All-in favourite excluded by FP terms | `var/challenge/optimise/..._c689957b5fda/` |
| 2026-12-18 | books.py reads the month after the event | In-play snapshots past a month end were missed | `95eabce` |

## Next steps

1. Ask FP in writing for the per-bet risk threshold. That number now decides which C4 candidates are
   admissible.
2. Extend the search with prices 15–25¢, risk $160–190, and a measured half-spread per price band (question 2).
3. Owner: finalise the C3 and C6 pre-registrations. C4 is ready to score against an edge posterior once C3
   exists.

**Start a fresh session for the next objective.**
