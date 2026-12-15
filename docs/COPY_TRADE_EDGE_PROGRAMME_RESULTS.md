# Copy-trade edge programme: results (R1–R3)

> Historical simulation only. Nothing here says a strategy is or will be profitable. Net figures are
> under the stated execution profile: a $10 book walk at t + delay, otherwise Conservative (10 bps, min
> 0.001) on the last print, with dated taker fees. Plan: `docs/COPY_TRADE_EDGE_PROGRAMME_PLAN.md`.
> Artifacts: `docs/edge/`. Holdout ledger: `var/edge/holdout_ledger.jsonl` (14 lines: 7 R2 reveals and
> 7 R3 reveals, one per test month each, no repeat).

## Outcome in one paragraph

The programme ran end to end: Waves 0–3, registrations R1–R3, and one reveal per test month. **No
distinct edge was found.** After the owner amended the registered effect size to 5 ticks (0.05 per share),
the test set was powered (933 matches, MDE 0.0459). The skill model found **no skilled wallet** in any test
month (G2 = `no_skilled_set`). The plan's market-and-match-features variant of the edge model **failed T0**
in both grid variants: −0.0032/share on base60 and −0.0036 on base60 + dense, with 95% CIs below zero. The
model's apparent advantage over matched random entries (T1, +0.0025) and over momentum is explained by a
degenerate decision rule (§4), not by information. Under the plan's stop rule (G3, T0 fails), Wave 4 is not
run; attribution and feedback are published below.

## 1. Gates and verdicts

| Gate | Registration | Outcome |
|---|---|---|
| G1 | R1 (`docs/edge/R1_registration.json`) | 933 test matches by kickoff month (plan estimate ~1,300). MDE 0.0459 > 0.04 was underpowered, so the **owner amended the effect size to 0.05** before any reveal: **powered** |
| G2 | R2 (`docs/edge/R2_registration.json`) | **no_skilled_set**: minimum BH q-value 0.275–0.337 in test months. In 2026-03, 108 of 19,256 eligible wallets have p ≤ 0.01 against ~193 expected by chance |
| G3 | R3 (`docs/edge/R3_registration.json`, amended to the G2 variant before its reveal) | **T0 fails** (both grids); stop rule: no Wave 4 |

R3 verdicts (`docs/edge/R3_note_*.md`):

| Grid | Model | T0 mean [CI] | T1 vs matched random | T2a price-level | T2a momentum | T2a copy-all | T2b log-loss |
|---|---|---|---|---|---|---|---|
| base60 | ungated | **fail** −0.0032 [−0.0055, −0.0011] | pass +0.0025 [0.0022, 0.0029] | fail −0.0240 | pass +0.0647 | no_skilled_set | fail (q 0.5521 vs market 0.5518) |
| base60_dense | ungated | **fail** −0.0036 [−0.0051, −0.0022] | pass +0.0025 [0.0020, 0.0030] | fail −0.0220 | pass +0.0550 | no_skilled_set | fail |
| both | hazard-gated | not_available (no play labels without a skilled set) | — | — | — | — | fail |

Delay sensitivity (base60_dense, ungated; mean edge per share over 5,585 decisions): 1 s −0.00364, 15 s
−0.00351, 30 s −0.00354. By month the sign follows the fee regime: about +0.002 in 2026-01..03 (zero fee),
about −0.0045 in 2026-04..05 (3%), and about −0.014 in 2026-08..09 (5%).

A first base60 run with a 1.5M-row training cap gave T0 −0.0033 [−0.0057, −0.0011] and T1 +0.0025. The
reported run used a 1.0M cap (§5). Both runs reused the same ledger reveals.

## 2. R1 reference numbers (training months only, no book, zero-fee era)

| Reference | Mean per share [95% match-cluster CI] |
|---|---|
| Always buy, every token every minute | −0.0083 [−0.0210, 0.0019] |
| Copy every taker buy (first per token) | −0.0048 [−0.0073, −0.0023] |
| Price-level model (walk-forward inside training) | +0.0090 [−0.0006, 0.0183] |
| Momentum model | +0.0420 [0.0313, 0.0529] |
| Last-print calibration | calibrated (mean gap −0.0075 [−0.0202, 0.0028]; slope 1.19) |

The momentum figure did not survive: on the 2026 test months, priced against real asks, the momentum
baseline averaged **−0.0063 [−0.0164, 0.0040]**. The training-era number was an artifact of filling at the
last print, which lags a rising price.

## 3. R2 skill model

- 1,292,013 taker-buy lots; follower edge = y − a(t+5 s) − fee; 608 lots without an executable price.
- Eligible wallets per month (≥ 2 resolved lots, below the bidirectional cut of 0.25, which stayed at the
  default after burn-in): 11,763 (2026-01) to 33,659 (2026-09) in the test months, with 30,054 to 57,199 wallets per month
  excluded as bidirectional.
- No wallet survives BH-FDR at 10% in any test month, and the p-value distribution sits *below* the null
  expectation at p ≤ 0.01. This is a real absence of signal, not a resolution artifact. The permutation p
  floor (1/2001) would bind only if many wallets reached it, and they do not.
- Follower edge of non-skilled lots by test month (match-cluster CI) is in `docs/edge/R2_summary.json`. Every
  month's CI includes zero.

## 4. Why the edge model "beats" random and momentum: a degenerate decision rule

- The model acted on **5,585 tokens in 933 matches**, about 6 per match, which is every outcome token. It
  bought **both YES and NO** of 2,786 of 2,799 conditions, and 54% of first actions came within the first
  6 minutes of the grid (kickoff − 6 h).
- Cause: before kickoff the book snapshot is usually stale (> 60 s), so the decision ask `a_obs` is the
  Conservative fallback, last print + 0.001. The model's offset `m` is that same last print. Any small
  positive intercept in f(x) makes q − a − fee > 0 on both sides. With θ = 0 and a first-crossing rule over
  hundreds of instants per token, the rule fires almost surely.
- So the realised edge is essentially −(overround + fee) of buying the whole book, which explains the
  fee-regime pattern in §1. The T1 "pass" compares this against random entries that pay the spread at
  other times. It is not evidence of information, and T2b confirms that q adds nothing over the market
  price (log-loss 0.5521 vs 0.5518).

## 5. Deviations and data decisions (all recorded in the registrations and manifests)

1. **Effect size 0.04 → 0.05 per share** (owner, after the match count and before any reveal).
2. **G2 variant:** R3 ran with market and match features only, per the plan's §7 stop rule. The amendment
   was recorded before the R3 reveal.
3. **Training subsample (memory):** an 11 GB machine cannot fit the full training frames (up to ~23M dense
   rows). Each fold uses a deterministic hash subsample of (token_key, ts_s), independent of labels, capped at
   1.0M rows and weight-corrected. The effective rate per fold is in the manifests.
4. **ESPN:** VAR goal netting is off, because the goal rows already exclude disallowed goals (763/775 finals
   agree without netting, 719 with). The observation lag is 0 per the owner, but ESPN's publication bound is
   30 s after wallclock, so restate the lag before any live use.
5. **Book:** YES = token1 (sii markets; 95.3% of 2026-02 rows within 0.02 of the tape price). Even inside
   the book window, ~69% of acted fills and ~58% of grid rows fall back to Conservative because the newest
   snapshot is older than 60 s.
6. **Copied trades (attribution):** the token is taken from the panel token_id parity (100% on a 5k sample),
   held to settlement, and the cost split is additive (delay = raw vwap − signal; slippage = vwap − raw).

## 6. Attribution and feedback (diagnostic only; `docs/edge/R3_feedback.md`)

- Acted set −0.0036 [−0.0051, −0.0022] and matched random −0.0050 [−0.0067, −0.0034] per share.
  "Anticipated" is undefined: with no skilled set, no row has a skilled buy within Δ.
- Ranked candidates whose match-cluster CI excludes zero: **pre-match phase** in the random set (+0.0213
  [0.0031, 0.0408] relative to in-play) and in the acted set (+0.0192 [0.0004, 0.0394]). Nothing is added to
  a model automatically.

## 7. Candidate directions for a new registration (not run; each needs its own registration and reveal)

1. **A non-degenerate decision rule.** One decision per token at fixed instants (for example kickoff − 1 h,
   kickoff, +15 min), or θ set from the training-fold distribution of the maximum q − a − fee under a null.
   Also require a live book (no fallback asks) at decision time. Without this, any model looks like
   "buy everything".
2. **Pre-match phase effect.** It is the only attribution candidate whose CI excludes zero. Test it
   directly as a registered single hypothesis, with a fixed instant per token and live-book pricing only.
3. **Skill with adequate power.** Restrict to wallets with ≥ 20 resolved lots (about 1.3k per month), so
   BH-FDR over fewer tests can detect a moderate effect, or use a hierarchical model instead of
   per-wallet tests. R2's p-value distribution argues for low priors.
4. **Maker entry (the plan's Wave 4 mechanics).** There is no taker fee from 2026-03-30 onward, which is
   where taker losses grow, but fills are uncertain and adversely selected. It needs a fill model.
5. **Book freshness.** Rebuild the as-of book with a longer staleness window as an explicit, registered
   profile, or study why 58% of grid instants have no snapshot within 60 s. Most of the cost estimate rests
   on the Conservative fallback.

## 8. Reproduce

```bash
uv run python scripts/edge_pipeline.py base --out var/edge
uv run python scripts/edge_pipeline.py power --out var/edge
uv run python scripts/edge_pipeline.py r1-reference --out var/edge --registration docs/edge/R1_registration.json
uv run python scripts/edge_r2.py --base var/edge --out var/edge --registration docs/edge/R2_registration.json
uv run python scripts/edge_features.py --base var/edge --variant base60 --skill-dir var/edge/skill/bb3c450b6893a39e \
  --months <all data months except 2026-10> --reveal-ledger var/edge/holdout_ledger.jsonl --registration docs/edge/R3_registration.json
#   (same with --variant base60_dense)
uv run python scripts/edge_r3.py --base var/edge --features-root var/edge/features --skill-dir var/edge/skill/bb3c450b6893a39e \
  --registration docs/edge/R3_registration.json --out var/edge --variants base60,base60_dense --max-train-rows 1000000
```

Re-running reuses the existing ledger records and appends no new reveal.
