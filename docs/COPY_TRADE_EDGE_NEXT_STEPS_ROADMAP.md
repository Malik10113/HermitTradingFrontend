# Copy-trade edge: next-steps roadmap (after R1–R3)

> Plan only; nothing here is implemented, registered or measured. Historical simulation research; nothing
> here says a strategy is or will be profitable. Backtests only. Builds on
> `docs/COPY_TRADE_EDGE_PROGRAMME_PLAN.md` (R1–R3) and `docs/COPY_TRADE_EDGE_PROGRAMME_RESULTS.md`.
>
> **Status (2026-12-15):** phases A–E run as R4–R6 (`docs/COPY_TRADE_EDGE_V2_RESULTS.md`). R4 acceptance not met
> (coverage 15/20, 14/20 vs ≥ 18/20); R6 T0 fails; G4 not available. Latency measured on past recordings only.

## 0. First task of the next session: a low-latency match-event source

**Why.** Every in-play feature and trigger depends on *when* we could have known about a goal, card, VAR
decision or penalty. Our ESPN file stores `publication_bound_utc = wallclock + 30 s` with
`publication_latency_s = 30` on every row. That is a constant assumed bound, not a measured delay. R3 used
lag 0 (owner decision), so in-play results assume news faster than our own data claims to deliver it.

**Task (verification only; do not switch the backtest's data source yet):**

1. Find **free** live football event sources for the four leagues (EPL, La Liga, Bundesliga, Ligue 1) that
   publish goals, red cards, VAR outcomes and penalties. Candidates to check include the ESPN
   scoreboard/summary JSON polled live, other public score APIs and websocket feeds, and the Polymarket or
   sports data feeds the market itself reacts to. Respect each source's terms; no scraping that its terms
   forbid.
2. For each candidate, **measure** latency on live matches: record our local receive time (UTC, NTP-synced)
   for each event and compare it with the official wallclock (broadcast/minute) and with the first Polymarket
   price jump on the match. Target: **median < 5 s, p95 < 10 s**. Record coverage (leagues, event types),
   rate limits, uptime and gaps.
3. Measure ESPN's real delay the same way, so we know whether 30 s is pessimistic or optimistic.
4. **Model update, not a data switch:** we keep the historical ESPN event file (it has the wallclock times).
   What changes is the registered observation lag `ESPN_OBSERVATION_LAG_S`. Replace 0 with the measured
   latency (median, plus a p95 sensitivity variant) of the source we would actually use live. Add it to
   `docs/DATA_REGISTER.md` as a measured property with the measurement method and date.
5. Deliverable: `docs/EVENT_SOURCE_LATENCY.md` (sources tried, method, latency table, recommendation) plus
   a registration amendment for the new lag. Any rerun with the new lag is a counted variant.

Acceptance: at least one free source with measured median < 5 s on ≥ 20 live events across ≥ 2 leagues, or
a documented finding that none exists (then the lag stays the measured ESPN value).

## 1. What we learned that drives this roadmap

| Finding | Consequence |
|---|---|
| R2 tested *follower* edge (after a 5 s delay and our costs), not the wallet's own skill | Split skill from copyability (Phases 2 and 3) |
| The two-way exclusion flagged any wallet that takes profit or flips sides (30k–57k wallets/month) | Make every taker buy eligible; target wash flow narrowly |
| BH-FDR over ~20k wallets with a median of 3 lots cannot detect moderate skill | Beta-prior two-group (empirical-Bayes) skill model |
| The R3 rule (first instant where q − a − fee > 0) bought both sides of nearly every market | Fixed decision instants, live-book prices only, θ calibrated against a null |
| ~58% of grid moments (2026-04) had no book snapshot within 60 s | Book-freshness study; costs only from fresh books in confirmatory tests |
| Football news moves prices in seconds (Croxson & Reade); prices also drift efficiently with the clock | Split each post-trade price move into clock drift, news jump, trader footprint and ripple (Phase 4) |
| Informed Polymarket traders earn mostly through *anticipation*, with little immediate impact (Padmaperuma & Guettler 2026, politics) | Measure how fast the gap closes in football, by state |
| The 2026 book months are revealed | Exploratory on 2026-01..09; confirm once on unseen months (§9) |

## 2. Phase A — skill identification (who is good, at their own prices)

**Module:** `edge/skill_bayes.py` (new), contract `SKILL_V2_SCHEMA`.

- **Unit:** taker buys, scored at the wallet's own fill: `own_edge = Y − entry_price − own_fee` per share.
- **Eligibility:** every taker buy. Drop the two-way cut. Optional narrow filter: wash/self-trades (the
  same wallet on both sides of a fill, or offsetting fills within N seconds at the same price), reported
  separately. Maker share is kept as a descriptive feature, not an exclusion.
- **Model (two-group empirical Bayes):**
  - share of skilled wallets π ~ Beta(a, b);
  - skilled wallets: own edge mean μ > 0 (per share); others: mean 0 (fair price);
  - per-lot noise known from the Bernoulli outcome: sd ≈ √(p(1 − p)) at entry price p;
  - a wallet's lots in one match form one unit (dependence);
  - optional: skill measured against a price-implied calibration curve, so favourite-longshot bias is not
    counted as skill.
- **Point-in-time:** refit at each month start on lots settled before that date (expanding window).
- **Outputs per month:** posterior of π (mean, 90% interval); per wallet: posterior P(skilled), expected own
  edge (shrunk), n lots, n matches.
- **Secondary signal (registered variant):** the Kyle-style "price-sensitive trader" test (Bossaerts et al.
  2024): a wallet's demand reacts negatively to the price gap since its last trade.
- **Diagnostics:** π over time; calibration of P(skilled) (do high-posterior wallets have higher
  out-of-sample own edge?); comparison with R2's BH set.
- **Acceptance:** known-answer tests on simulated wallets (planted π, μ); point-in-time test; the posterior
  covers the planted π in ≥ 90% of seeds.

**Gate A:** if the π posterior sits near 0 (registered threshold) in every month, there is no skill to
follow. Record `no_skilled_population` and go to Phase 5 (state-only strategies).

## 3. Phase B — event table (the bridge between skill and response)

**Module:** `edge/events.py` (new; distinct from `match_events.py`), contract `SKILL_EVENT_SCHEMA`.

- One row per taker buy by a wallet with P(skilled) above a registered floor as of the month start (plus all
  wallets for placebo use): event id, wallet, token, match, t₀, entry price, size USD, P(skilled), expected
  own edge, phase, secs to/after kickoff, score state, price band.
- **Placebo events:** taker buys by low-posterior wallets, matched on phase, price band and size.

## 4. Phase C — market picture per delay

**Modules:** `edge/fair_value.py` (new), `edge/market_picture.py` (new), contract `PICTURE_SCHEMA` (one row
per event × delay).

Delays x ∈ {1, 5, 15, 30, 60, 300, 900 s, kickoff (pre-match only)}.

### 4.1 Fair-price model (football)

- Goals for each team are a Poisson process with rates λ_home, λ_away for the time remaining. The score
  difference is Skellam. Fit (λ_home, λ_away) at t₀ to the three outcome prices (home/draw/away) of the
  match, using mids from a fresh book, else the last prints.
- Roll forward to t₀ + x with no event (**clock drift**), and apply any ESPN event visible in (t₀, t₀ + x]
  under the *measured* lag (§0) (**news jump**; a red card adjusts the rates).
- Pre-match: no clock drift; the fair price is held constant (team-news effects are absorbed in the residual).
- Validation: calibration of fair-price-implied probabilities against outcomes on training months;
  comparison with the market price.

### 4.2 Decomposition per event and delay (per share, log-odds and price space)

```
price move (t₀ → t₀+x) = clock drift + news jump + trader footprint + residual
gap left at x          = Y − price(t₀+x)                (exact once settled)
fair gap at x          = fair(t₀+x) − price(t₀+x)       (model-based, available live)
ripple                 = footprint(x_short) − footprint(x_long)   (transient part)
```

The "realised vs anticipation" split of Padmaperuma & Guettler is used as the exact identity:
`Y − p_before = (p(t₀+x) − p_before) + (Y − p(t₀+x))`.

### 4.3 Market condition at t₀ + x

Spread, ask depth for $10, order-flow imbalance and micro-price minus mid (from consecutive snapshots,
Cont et al., Stoikov), trade intensity relative to its trailing average, book age, and a **moment type**:
`quiet` / `news` (ESPN event in window) / `crowd` (activity burst with no event, Hawkes-style burst
detection or a registered intensity-ratio threshold).

### 4.4 Distortion model (probabilistic)

```
true log-odds    θ = logit(p_before) + δ,          δ ~ N(expected own edge → log-odds, σ²) from Phase A
price at x       logit p(t₀+x) = logit p_before + clock + news + δ·A(x; state) + ripple(x) + ε
absorption       A(x; state) ∈ [0, 1], e.g. 1 − exp(−x/κ_state), κ by moment type / phase / liquidity
ripple           γ·size·exp(−x/ρ)
outcome          Y ~ Bernoulli(sigmoid(θ + clock/news terms))
```

Outputs a predictive distribution (mean and interval) for the gap left at each delay. **Checks:** calibration
of predicted gap left versus realised Y − p(t₀+x) by bin; 90% interval coverage; PIT histogram; all split by
moment type and phase.

## 5. Phase D — response policy (what to do after a skilled buy)

**Module:** `edge/response.py` (new), contract `RESPONSE_SCHEMA`.

- **Registered action set (small):**
  1. take at delay x ∈ {1, 5, 15, 30, 60 s}, hold to settlement;
  2. take at x, exit at +15 min (sell at the bid);
  3. post a maker bid at the trader's entry price for up to T seconds (no fee; fill only if the ripple
     reverts; adverse selection measured);
  4. do nothing.
- **Decision rule:** act at x if `E[gap left at x] − cost(x) > θ`, where cost = fresh-book ask walk − mid +
  fee. θ is set on training folds from the null distribution of the same statistic on placebo events (not
  0). One decision per event; one position per token.
- **Pricing:** only fresh-book asks (≤ 60 s) in confirmatory tests; fallback-priced decisions are reported
  separately and never pooled.
- **Evaluation:** T0/T1/T2 as before, plus **skilled events vs placebo events** (the core test: does skill
  add anything?) and the realised vs predicted gap curve.

## 6. Phase E — attribution feedback

Extend `attribution.py` with the per-event ledger:

```
wallet's own edge                         (Phase A)
 − absorbed before we act (footprint ≤ x)  (Phase C)
 − clock / news movement                   (Phase C)
 − spread + book-walk impact, − fee        (Phase D)
 = our realised edge
```

Report by wallet decile of P(skilled), moment type, phase, delay and price band, with match- and
wallet-cluster CIs. Candidates feed the next registration only by hand.

## 7. Phase F — supporting work (can run in parallel)

1. **Book-freshness study:** snapshot inter-arrival times by month, league, phase and token. Is the store
   sparse by design (change-driven) or missing data? Decide a registered freshness rule.
2. **Fixed-instant state strategy (R3 fix):** one decision per token at registered instants (kickoff − 1 h,
   kickoff, +15 min, half-time), live book only. This tests the pre-match attribution candidate (+0.019
   [0.0004, 0.039]) as a single registered hypothesis.
3. **Surprise-goal follow-up:** test the Angelini et al. pattern (market underrates late longshot leaders)
   with the fair-price model as the reference.
4. **Data:** trader_tape_events register counts refresh (15,582,910 rows); keep the 2026-10 tape for the
   confirmatory window once settled.

## 8. Build plan (parallel waves, same discipline as R1–R3)

```
W0  contracts v2 (SKILL_V2, SKILL_EVENT, PICTURE, RESPONSE), synthetic fixture with known π/μ, κ, ripple
W1  {skill_bayes, fair_value, book-freshness study, event-source latency (§0, docs only)}     parallel
G1  register R4 (skill v2) — exploratory on revealed months; report π posterior
W2  {events, market_picture (decomposition + condition), distortion model}                   parallel
G2  register R5 (market picture + distortion) — calibration checks only
W3  {response policy, attribution ledger, fixed-instant state strategy}                      parallel
G3  register R6 (response) — exploratory verdicts; freeze the chosen policy
G4  confirmatory test on unseen months (§9), one reveal
```

Executors: Haiku subagents, worktree per atom, frozen contracts, data-domain tests, one commit per atom;
the master integrates, runs `scripts/test_domains.sh --domain data`, `trail check`, and pushes after each
gate. Memory: month-by-month processing; training frames capped (as in R3).

## 9. Holdout policy

- Every model keeps strict point-in-time inputs (expanding windows, purge + embargo); no future data enters
  any fit.
- 2026-01..09 are **revealed**: results there are **exploratory**, each variant counted in the ledger.
- **Confirmatory window:** months not yet looked at (2026-10 onward once settled, plus new months as they
  arrive). One pre-registered policy, one reveal, effect size and power fixed before opening. Compute the
  MDE first; if underpowered, wait for more months rather than loosen the bar.

## 10. Open decisions for the owner

1. P(skilled) floor for the event table, and the π "near zero" threshold for Gate A.
2. Delay grid and the maker-bid wait T.
3. The freshness rule for confirmatory pricing (60 s, or stricter).
4. Whether the Kyle-style price-sensitivity test is a variant or a second skill input.
5. Confirmatory window: the minimum number of new matches before opening it (set by the MDE).
