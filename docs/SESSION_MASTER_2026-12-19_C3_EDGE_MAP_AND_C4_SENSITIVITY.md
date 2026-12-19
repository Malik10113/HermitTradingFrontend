# Session master — 2026-12-19 — FP risk threshold, measured spreads, C4 edge sweep, C3 edge map (no reveal)

> Follows `docs/SESSION_MASTER_2026-12-18_CHALLENGE_C4.md` (next steps 1–3). Every number is simulation output,
> arithmetic on cited inputs (CALC), or a descriptive in-sample statistic. Nothing here says a policy, bucket or
> challenge is or will be profitable. No counted reveal was spent: `var/edge/holdout_ledger.jsonl` still has 91 rows.

## Scope agreed with the owner (in chat)

- `/parallel` run `1219-c3`, base `b875401`, children on `claude-agent/haiku#high` (owner choice over the skill pin).
- Step 1: derive a per-bet risk threshold for FP 10K from other funded challenges (owner delegated the choice).
- Step 3: the orchestrator **proposes** the C3 thresholds, builds C3 and runs the estimate split only. Registration
  and the check reveal remain owner actions.
- Step 4 (dynamic sizing, C6, v4 spike check): not in scope.
- Owner decision mid-run: **fees are 1× only; the 2× thread is dropped permanently.**

## Landed (`b875401..`, pushed with this doc)

| Commit | What |
|---|---|
| `b27b857`, `2d2bf45` | `docs/research/polymarket_prop_challenges/notes/per_bet_risk_threshold.md`: 8 first-party numeric caps; working threshold; review fixes (FP 30-position limit, daily-limit condition) |
| `e76e027`, `2240f84`, `490ee11` | C3 pre-registration **proposal** `docs/CHALLENGE_EDGE_MAP_PREREGISTRATION_PROPOSAL_2026-12-19.md` + `docs/challenge/edge_map_registration.json` (`status: proposed`); 1× fee decision; review fixes |
| `0dfdc24`, `756edb0` | `backend/data/challenge/spreads.py`, `scripts/challenge_spreads.py`: half-spread per mid-price band and phase from the L2 store; DATA_REGISTER usage updated |
| `e8497d6`, `88d07ed`, `ca00007`, `ea52d65` | `backend/data/challenge/edge_map.py`, `scripts/challenge_edge_map.py`: C3 core + CLI; estimate split; ledger-gated check split; review fixes |

Verification: `scripts/test_domains.sh --all --jobs auto` → passed (data, indicators, engine, api, frontend, tooling;
e2e skipped, no built app), 197 s. Edge-map tests 73 pass, spreads tests 25 pass.

Review: three clean-context shards (F2, F3, docs) plus one re-review of the F3 fix diff. Every blocker and major was
fixed, except F2-003 (spreads on check months), which was rejected as intentional: quote spreads are not an outcome
metric. The manifest says so. Accepted minors: F3-009..012, F3-015, F3R-007, F3R-009..013, F2-011/012, docs-021/023/024
and the other minor docs findings. Ledger: `/tmp/opencode/parallel/1219-c3/ledger.json`.

## Results

### 1. Working per-bet risk threshold for FP 10K (F1)

- **Rule.** Risk per bet ≤ **$100**, which is 25% of the $400 drawdown and 1% of the balance. Total risk opened on one
  FP day, plus 1× taker fees, must stay below the $200 daily limit, so two bets a day need about ≤ $95 each (CALC).
- **Basis.** The strictest first-party prediction-market balance cap (Lux, 1%), which equals the first-party
  prediction-market median on the drawdown basis (25%, n = 4).
- **Status.** This is a working assumption, not FP's rule. The question to send FP is in the note.

### 2. Measured half-spreads (F2)

Output: `var/challenge/spreads/7a5f03df0755/`. 7.8 M snapshots over 2026-01..05, 08 and 09.
- The median half-spread is **0.5¢ (one tick) in every 5¢ band**, pre-match and in-play.
- The snapshot p90 is 1–1.5¢.
- C4's earlier 1¢ assumption is therefore about the p90, not the typical book.

### 3. C4 edge-sensitivity sweep (F4-RUN1)

Output: `var/challenge/optimise/edge_sweep_20261219/`. Half-spread 1¢, 5,000 paths, worst case over the 4-cell
convention grid.
- **P(pass) per 1¢ of edge:** +2.2 points at 30¢, 2.6 at 50¢, 3.1 at 70¢, 4.1 at 84¢.
- **No crossover.** The 30¢ long shot stays best from −2¢ to +2¢.
- **Uncapped.** The best policy (fixed, 30¢, $150, 1/day) runs from 23.0% at −2¢ to 31.6% at +2¢.
- **Capped at $100.** The best policy (fixed, 30¢, $100, 1/day) runs from 17.7% to 27.5%. 84¢ favourites peak at
  9.8%: a $100 bet at 84¢ wins about $19, so the 45-day limit runs out before the $600 target.
- **No bug flags.** No cell exceeds L/(T+L) = 40% at edge ≤ 0.

### 4. C4 extended search under the cap with measured spreads (F4-RUN2)

Outputs: `var/challenge/optimise/ext_hs0005_20261219/` and `ext_hs001_20261219/`. Prices 15–50¢, risk $60–100,
1–2 bets a day, edge −1/0/+1¢.

| Edge | half-spread 0.5¢ | half-spread 1¢ |
|---|---|---|
| −1¢ | capped, 35¢, $80, 2/day: 22.6% | fixed, 25¢, $100, 1/day: 21.8% |
| 0 | capped, 35¢, $80, 2/day: **26.0%** | capped, 35¢, $80, 2/day: 23.9% |
| +1¢ | capped, 35¢, $80, 2/day: 29.1% | capped, 35¢, $80, 2/day: 27.6% |

- **The cap costs little at the measured spread.** 26.0% under the cap, against 27.2% uncapped at a 1¢ spread.
- **Spread matters about as much as edge.** Moving from 0.5¢ to 1¢ costs about 2 points.
- **Runners-up are statistically tied.** Long shots at 15–35¢ fall within about 2 SE (24–26%).
- **Failure mix.** Floor breach accounts for 72–76% of paths, the daily limit for 0%, timeouts for under 0.4%. No
  entry-band rejections.

### 5. C3 edge map, estimate split only (F3)

Output: `var/challenge/edge_map/estimate_c6999289405d_dfe90e723561_7e7a9477ef9f_c0e12fd07a63/`.
- **Inputs.** 2025 kickoff months, taker BUY entries, edge = outcome − price − 1× fee (0.05·p·(1−p)). The interval
  is a match-cluster bootstrap with 2,000 resamples.
- **Size.** 346,282 entries over 787 matches. 61 of 64 price × timing cells are eligible.
- **No candidates.** No cell passes BH at q = 0.10 (minimum q 0.50, minimum p 0.0145). The sensitivities (dated fee,
  +0.5¢ friction, share weighting) give no candidates either.
- **Resolution is the binding problem.** Cell intervals are about ±5–20¢, while C4 needs about 1¢ to move P(pass) by
  2–4 points. With about 800 matches a year this design cannot resolve the edges that matter. C4 still has no
  measured edge to score against.
- **Exploratory, in-sample patterns (not findings).**
  - 85–95¢ pre-match cells are mostly +3–11¢, with unadjusted p 0.03–0.05.
  - Most 5–15¢ cells are negative. That is consistent with a favourite–longshot pattern.
  - The 25–35¢ cells (C4's lever) range from −8¢ to +4¢, every interval spans 0, and few months are positive.

## Open items for the owner

1. **FP in writing.** Ask about the per-bet risk threshold and how the daily limit counts fees (question in the note).
2. **C3 registration.** Review the proposal and decide:
   - **Holdout.** Months 2026-01..09 are not a fresh holdout: each has 13 earlier reveals in another universe. Only
     2026-10 is unseen.
   - **Fresh-month label.** The CLI's `fresh_months` label is conservative: the ledger has no month field.
   - **Power.** Given the power problem above, consider whether a check reveal is worth spending at all.
3. **Lifecycle source.** Recon saw `source = espn_keyevents` on every 2025 lifecycle row, while DATA_REGISTER says
   pre-2026 rows are a scoreboard backfill. Reconcile.
4. **Row count.** 65 rows separate the recon count from the CLI count of 2025 taker rows (1,850,153 vs 1,850,218).
   Not explained.

## Next steps

1. Owner: send the FP question; decide on C3 registration and the check reveal.
2. Increase C3's power before any reveal, for example coarser price bands, pooling timing, or a pooled price-band
   model. Any of these needs a new dated proposal.
3. State-dependent sizing in C4 (deferred step 4) once there is an edge input worth scoring.

## Plan log rows (append to the pivot doc's log on its next edit)

| Date | Change | Why | Evidence |
|---|---|---|---|
| 2026-12-19 | Working FP per-bet cap $100 + daily-limit condition | No FP number; first-party peers | per_bet_risk_threshold.md |
| 2026-12-19 | Fees 1× only; 2× dropped | Owner decision | this file |
| 2026-12-19 | C3 built; estimate shows no candidate and ±5–20¢ resolution vs ~1¢ needed | Step 3 | `var/challenge/edge_map/estimate_c6999289405d_*` |
| 2026-12-19 | Capped C4 choice: long shots 15–35¢, ~26% at zero edge, 0.5¢ spread | Steps 1–2 | `var/challenge/optimise/ext_*_20261219/` |

**Start a fresh session for the next objective.**
