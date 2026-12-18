# Challenge math and strategy for Polymarket-priced prop challenges (state as of 2026-12-18)

Scope: theory and practice base for a challenge simulator and stake chooser. Formulas are reproduced as printed in the cited sources. "Recomputed" means I re-derived or re-computed the number from the printed formula. "Inference" means my reasoning, not a source claim. Several sources are vendor or affiliate material; they are flagged in Key Question 5. Full PDFs were not read for most papers; where only an abstract or a secondary walkthrough was available, that is stated.

## Key Question 1: Barrier and gambler's-ruin results (pass probability under each rule type)

### Takeaway
For a driftless participant facing a fixed loss limit L and profit target T, with continuous monitoring and no time limit, the pass probability is L/(T+L) and does not depend on volatility. Every real-world feature (trailing floors, daily brackets, end-of-day checks, time limits, per-trade costs, overshoot of the barrier) moves the realised pass rate, and the direction matters: a trailing floor and a time limit lower it, while end-of-day-only breach checks can push a zero-edge pass rate above the continuous-monitoring ceiling. The simulator must therefore model the monitoring convention explicitly, and it should treat L/(T+L) as an upper bound only under continuous intraday monitoring.

### Cited Findings

**Zero-edge ceiling and its conditions**
- Pass probability for a driftless participant with fixed floor, continuous path and unbounded horizon: `P(passed) = L/(T+L)`; the paper states it is "independent of volatility" and that for trailing floors, overshoot, or bounded horizon `P(passed) ≤ L/(T+L)`. — [Villahermosa, SSRN 7445798](https://papers.ssrn.com/sol3/papers.cfm?abstract_id=7445798) (abstract; DOI https://doi.org/10.2139/ssrn.7445798). Identity attributed by the author to Feller (classical gambler's ruin).
- Worked example in the same paper: L = $2,000, T = $2,500 → 2000/4500 = 44.4%. — [Finetiq walkthrough of Villahermosa](https://ideas.finetiqsystems.com/en/papers/prop-firm-barrier-model/)
- Recomputed for published rule sets (zero edge, pre-cost, no time limit): Lark 1-Step (10% target / 7% static) = 7/17 = 41.2%; FTMO 2-Step (10% then 5% targets, 10% static) = 50% × 66.7% = 33.3%; FundedNext Stellar 2-Step = 55.6% × 66.7% = 37.0%; FundedNext Stellar 1-Step (10%/6%) = 37.5%. — [passthechallenge.com, "The real odds of passing a prop challenge with no edge"](https://passthechallenge.com/blog/real-odds-of-passing-a-prop-challenge-with-no-edge/) (blog; rule values as listed by it, not re-checked against the firms' pages)

**Trailing and drawdown-type formulas (closed form)**
- Tomàs Fernández (SSRN 7260819) gives a closed form for a phase with cumulative profit S_t, running max M_t, floor `F_t = min(M_t − D, δ)`. Trailing segment: `P1 = e^(−L/D)`, with `L = min(D+δ, T)`. Frozen segment: `P2 = D/(D+R)`, with `R = T − D − δ`. Total (no drift) = P1 × P2. δ = −D gives a fixed barrier; δ = 0 trails to the starting balance and freezes; δ ≥ T − D never freezes. — [Tomàs Fernández, SSRN 7260819](https://doi.org/10.2139/ssrn.7260819) (abstract and excerpt; the with-drift version is garbled in the excerpt and should be read in the PDF).
- Same paper's example, T = $3,000, D = $2,000: fixed = 0.400; frozen at start (δ=0) = 0.245; frozen +$100 (δ=100) = 0.241; trailing throughout (δ ≥ T−D) = e^(−T/D) = 0.223. **Recomputed all four: 0.4000, 0.2453, 0.2413, 0.2231.** The paper says the same contract with different δ spans 0.223–0.400, a 79% relative gap.
- Same paper: products with identical target and buffer vary by 62% in success probability; the difference comes from published-elsewhere parameters (δ, update frequency, breach-check frequency, daily limit). Breach-monitoring frequency and floor-update frequency are contractual and independent; the five (m_M, m_B) combinations tested are reproduced within 0.5% by a discrete-monitoring correction. — [Tomàs Fernández, SSRN 7260819](https://doi.org/10.2139/ssrn.7260819)
- Brownian-with-drift formula: `P(passed) = (1 − e^(−2μL/σ²)) / (1 − e^(−2μ(T+L)/σ²))`; limit μ→0 gives L/(T+L). — [Villahermosa, via Finetiq walkthrough](https://ideas.finetiqsystems.com/en/papers/prop-firm-barrier-model/); same formula, Wald form, in [Vesta Capital research paper](https://vestacapital.pro/research-paper) and [TickerSense](https://www.tickersense.org/blog/en/how-to-hedge-prop-models/). TickerSense's equivalent form with b− < 0 < b+: `p = (e^(−2μb−/σ²) − 1) / (e^(−2μb−/σ²) − e^(−2μb+/σ²))`; for μ = 0, `p0 = |b−| / (b+ + |b−|)`. Recomputed: the two forms are algebraically identical.
- Fixed barriers with drift per day (Hall, SSRN 7453580 excerpt): `P(+T before −d) = (e^(θd) − 1)/(e^(θd) − e^(−θT))`, θ = 2m/s², m = fμ, s² = fσ². Hall's cell (μ=5, σ=100, f=10): 0.871 (recomputed 0.8706). — [Hall, SSRN 7453580](https://papers.ssrn.com/sol3/papers.cfm?abstract_id=7453580) (abstract) and [Finetiq walkthrough of Hall](https://ideas.finetiqsystems.com/en/papers/prop-evaluation-gate-design/)
- Hall, trailing versus fixed (same cells, no horizon): 0.871→0.731 (−14.0 pp), 0.841→0.691 (−15.0 pp), 0.746→0.580 (−16.6 pp). With a 90-day horizon, a further 3–5 pp is lost (0.684 / 0.659 / 0.549). Hall's trailing rule: intraday may drop below previous peak "as long as it stays above (peak at close − d)", i.e., breach is checked at closes. — [Finetiq walkthrough of Hall](https://ideas.finetiqsystems.com/en/papers/prop-evaluation-gate-design/)

**Daily brackets, trailing and costs (Villahermosa, one-minute index futures, 1,713 Nasdaq sessions per a LinkedIn summary; six years per the abstract)**
- Decomposition of the gap at a 1.25 L target: 44.4% (bare geometry) → 40.4% (daily bracket and truncation, one full contract) → 34.7% (trailing floor). — [Villahermosa, SSRN 7445798](https://papers.ssrn.com/sol3/papers.cfm?abstract_id=7445798); [Finetiq walkthrough](https://ideas.finetiqsystems.com/en/papers/prop-firm-barrier-model/)
- Size sweep at 2:3 target-to-stop ratio: one full contract 40.4%; three micro contracts 28.4%; one micro contract 0.5%; optimum under trailing 34.7%. Mechanism: at large size the first session's adverse excursion overshoots the barrier (median single-session excursion 1.66 L on one full contract, against a 1 L cushion); at small size, fixed cost per round turn compounds across ~180 steps. — [Finetiq walkthrough](https://ideas.finetiqsystems.com/en/papers/prop-firm-barrier-model/)
- Friction: one round turn costs 0.0035 L commission plus one tick of adverse fill on entry and stop; mean daily result −0.0191 L; commission alone removes about 1.7 pp from the ceiling. — [Finetiq walkthrough](https://ideas.finetiqsystems.com/en/papers/prop-firm-barrier-model/)
- Consistency rule as a knife edge: with a best-day share cap of c = 1/2 the effective target is `T_eff = max(T_base, m/c) = max(T_base, 2m)`; a two-day pass lands exactly on the boundary only if both days are identical. — [Finetiq walkthrough](https://ideas.finetiqsystems.com/en/papers/prop-firm-barrier-model/)

**Time limits and minimum-day rules**
- Lim (SSRN 7178078): "a zero-edge trader passes the frictionless benchmark with probability 0.50 but the baseline contract with probability 0.30"; the time limit is the main source. — [Lim, SSRN 7178078](https://papers.ssrn.com/sol3/papers.cfm?abstract_id=7178078) (abstract; arithmetic Brownian motion, first-passage, Monte Carlo, funded-stage sweeps, customary fee refund modelled)
- passthechallenge (blog, with a calculator whose settings are not published): 0.5% risk with one trade a day for 30 days → 0% pass, 98% out of time, while 2% risk passes about 23%. Static 6%/4% at 0.5% risk, 0.05R costs: ~19% pass; end-of-day trailing locked at start: ~13%. — [passthechallenge.com](https://passthechallenge.com/blog/real-odds-of-passing-a-prop-challenge-with-no-edge/)
- RiskKit 10,000-run study (FTMO-style 100K two-step, 250-trading-day cap): at 40% win, 1:1.5, 0.25% risk, 1.1% passed both phases and 34.8% ran out of time (median 208 days). — [RiskKit](https://www.richcalculation.com/guides/prop-firm-challenge-pass-rate-study/)
- Minimum trading days: FTMO 2-Step needs 4 trading days per phase; FundedNext Stellar 2-Step needs 5 — [TradeReview](https://tradereview.app/blog/how-to-pass-a-prop-firm-challenge/) (vendor blog). Funding Predicts' evaluation gives 45 days to pass — [Funding Predicts homepage](https://fundingpredicts.com/).

**Stage structure and bounds on the funded stage**
- Villahermosa: the floor trails the high-water mark until accumulated profit exceeds Λ (1.10 L), then locks; `P(lock-in) ≤ L/(Λ+L)`; the paper's floor-lock table gives a 1.20 L / 0.96 L bracket with ceiling 0.96/2.16 = 44.4% (recomputed). — [Finetiq walkthrough](https://ideas.finetiqsystems.com/en/papers/prop-firm-barrier-model/)

### Inferences
- **Monitoring convention changes the ceiling.** L/(T+L) bounds pass only if breach is checked continuously (intraday). Hall's model checks breach at close and reports a zero-skill optimum of 0.36–0.47 at large sizes — above the fixed-barrier ceiling 0.400 for the 50K account (T = $3,000, D = $2,000, per Finetiq's walkthrough of Hall's Table 2). Villahermosa's ceiling argument requires that a daily close cannot jump past the floor unobserved. The simulator should therefore test the ceiling on its own output: if a zero-edge run with a fixed floor exceeds L/(T+L) under intraday checks, it has a bug (the paper recommends this test explicitly).
- **Trailing-floor cost is largest for small, frequent winners** (Villahermosa): each win lifts the floor by the amount won, so high-win-rate small-step strategies lose the most to a trailing floor.
- **Time limits and trailing floors cut in different directions for stake choice.** With no time limit, lower risk approaches the ceiling; with a time limit, the same small risk runs out of time (passthechallenge, RiskKit).
- **Min-days and minimum-trade rules are constraints on stopping time, not barrier changes.** No source gives a pass-probability number for them (see Gaps).

### Gaps
- No source gives an exact pass probability for a minimum-trade-count or minimum-trading-day rule combined with a barrier.
- Villahermosa's full PDF (data, code, and full appendix) was not accessed; its numbers come from the abstract and the Finetiq walkthrough, which recounted some tables and found a seed-dependence discrepancy (see Key Question 4).
- The with-drift version of Tomàs Fernández's trailing formula is garbled in the excerpt; it must be read from the PDF before implementation.

---

## Key Question 2: How binary contracts change the problem (jump risk, price bands, favourites versus longshots; Melbo study and similar)

### Takeaway
A binary share bought at price c pays 1 if it wins and 0 if it loses, so the per-dollar edge is (q − c)/c, where q is the true probability. A fair price (q = c) makes any sized position a martingale. What changes between favourites and longshots is the shape of the jumps: favourites lose a whole stake in one jump while winning in many small steps, and longshots do the reverse. Against a fixed or trailing loss limit, the favourite's problem is mainly time-outs and downside overshoot, while the longshot's problem is mainly variance and spreads. The best-documented empirical study is Melbo's 8,266-market analysis (October 2026), but it is from a prediction-market app with a commercial interest in prediction markets; its numbers are used here with that caveat.

### Cited Findings

**Melbo, "Prediction Market Prop Firms: How Polymarket and Kalshi Challenges Work, and What 8,266 Resolved Markets Show" (23 Oct 2026, updated 26 Oct 2026)** — [melbo.io](https://melbo.io/en/blog/prediction-market-prop-firms). Melbo is a prediction-market app and states it "does not run challenges"; it does, however, sell prediction-market accounts to users.

*Data construction (as stated):*
- Polymarket: closed markets with ≥ $10,000 volume, ending on days 8–14 of each month, Oct 2025–Oct 2026; 92,617 markets, 50,077 qualified, stratified random sample of 6,105. Excludes 961 hourly crypto "Up or Down" markets.
- Kalshi: 47 series, six categories, closed 1 Oct 2025–15 Oct 2026, ≥10,000 contracts; 4,000 of 36,176 eligible sampled.
- Result: 4,963 Polymarket and 3,303 Kalshi markets at the 24-hour horizon (17 Sep 2025–15 Oct 2026).
- Entry: last price within three hours of the 24-hour mark (Kalshi: bid/ask midpoint when spread ≤ 10¢). Favourite = side priced ≥ 50¢.

*Favourite loss rates (24 h before resolution):*
- 85–95¢ favourites lost 10.6% on Polymarket (n = 699, 95% CI 8.5–13.1%) against an average implied 9.7%; on Kalshi 8.3% (n = 555, CI 6.3–10.9%).
- 90–95¢ band: 7.9% on Polymarket (n = 391); 6.6% on Kalshi (n = 317).
- Kalshi 10–20¢ contracts (average price 14.9¢) resolved Yes 11.0% of the time (favourite-longshot bias).
- Polymarket sports favourites lost 11.7% (n = 179, implied 10.3%); politics 11.0% (n = 173). Kalshi sports 10.2% (n = 137), mentions 10.4% (n = 115), weather 9.7% (n = 124).

*Fees (as quoted):*
- Polymarket taker fee: `C × feeRate × p × (1 − p)`; rates 0.07 crypto, 0.05 sports/economics/culture/weather, 0.04 politics/finance/mentions/tech, 0 geopolitics; makers pay nothing. 100 crypto shares at 50¢ = $1.75. Polymarket US taker rate 0.0695 for most markets from 19 Oct 2026.
- Kalshi taker fee: `0.07 × C × P × (1 − P)`, rounded up; about 1.75¢ per contract at 50¢; maker fee 0.0175 where applicable.

*Upset arithmetic (Melbo table; I recomputed the win and loss columns):* favourite at 90¢, Polymarket sports fee (0.05):
| Position size | One upset | One win | Upsets to 5% daily limit | Upsets to 10% drawdown | Upsets to FP 2% daily limit |
|---|---|---|---|---|---|
| 1% | −1.0% | +0.11% | 5 | 10 | 2 |
| 2% | −2.0% | +0.21% | 3 | 5 | 1 |
| 5% | −5.0% | +0.53% | 1 | 2 | 1 |

- Recomputed for the 5% row: a 5% stake buys 5/0.9 = 5.556% of account in $1-face-value shares; profit if right = 5.556% × (1 − 0.9) = 0.556%; sports fee = 0.05 × 0.9 × 0.1 per share × 5.556 = 0.025%; net +0.53%.
- Three favourites a day give a 28.5% chance of ≥1 upset at the 10.6% rate; ten favourites give 67.3%.

*Price paths before resolution (Melbo):*
- Of 85–95¢ favourites that won, 43% (Polymarket) and 45% (Kalshi) first traded at least 10¢ below entry; 29% and 28% fell by 20¢ or more.
- Median worst dip: 7.0¢ Polymarket (n = 625), 8.5¢ Kalshi (n = 509); one winner in ten fell 42.5¢ (Polymarket) and 50.6¢ (Kalshi) or more.
- Of 179 Polymarket winners that fell ≥ 20¢: median time below that level 35 min; 42% stayed ≥ 1 hour; 17% were a single 5-minute reading.
- Sports dips: median 10.7¢ (Polymarket), 10.0¢ (Kalshi); politics 5.8¢, 2.0¢.
- Losing favourites gave up at least half their price within one hour 64% of the time (Polymarket, 74 upsets) and 78% (Kalshi, 46 upsets); median largest one-hour drop 54¢ and 62¢. (Small samples; Melbo says treat as indicative.)

*Position-cap arithmetic (Melbo, Funding Predicts Standard 10K):*
- 750 shares per event: $375 at 50¢; $637.50 at 85¢.
- A full position bought above about 27¢ that goes to zero breaks the $200 daily limit; above about 53¢ it exceeds the $400 maximum drawdown (recomputed: 200/750 = 26.7¢; 400/750 = 53.3¢).
- Valuation example: 750 shares bought at a 40¢ ask show −$22.50 at a 37¢ midpoint and −$45 at a 34¢ bid before fees (11–22% of the $200 daily limit). Fees at 50¢ on 750 crypto shares: $13.13 (6.6% of $200).
- None of the four firms publicly states whether open positions are valued at midpoint, bid or last trade (Melbo).

*Simulated challenge results (Melbo; $10,000 account, three trades a day, 20,000 runs per cell, spread half a cent plus fees; rules: +10% target, 5% daily, 10% static drawdown, 60 days, Polymarket):*
- Favourites 85–95¢: pass 0.1%, 7.2%, 29.6% at 1%, 2%, 5% position sizes (Kalshi 0.5%, 16.4%, 44.5%). At 1%, 90% of runs ran out of time; at 5%, worst-price valuation cut 29.6% to 4.0%.
- Longshots 5–15¢: pass 42.2% at 1%, median 4 days.
- Mid-priced 40–60¢: pass 45.5%, 32.0%, 34.9% (Kalshi 58.5% at 1%).
- Under Funding Predicts Standard 10K rules (which ban 85–95¢ entries): 75–85¢ favourites pass 1.3%, 7.0%, 16.7%; mid-priced 25.6%, 26.1%, 33.0%. A 50% consistency rule cuts mid-priced to 24.2%, 11.7%, 11.0%; worst-price valuation to 6.0%, 6.0%, 8.4%.
- Maven's per-question profit cap (3%) cut longshot passes to 0.1–0.3%.

*Expected value per dollar (after spread and fees, same simulation):*
- 85–95¢ favourites: Polymarket −2.0% (95% interval −4.5% to +0.6%); Kalshi −0.3% (−2.8% to +2.2%).
- 75–85¢ Polymarket favourites −8.5% (−12.9% to −4.1%); Kalshi longshots −33% (−55% to −11%); mid-priced +1.2% and +3.9%, within noise.
- Melbo's own caveats: trades treated as independent, same-evening games linked in practice, slippage beyond half a cent ignored, no liquidity or minimum-day modelling, 2026 fees applied to the whole year.

**Polbots, "The high-probability strategy on Polymarket" (9 Nov 2026; 7,250 markets resolved 1–7 Nov 2026; 1.04 million buys at ≥90¢)** — [polbots.com](https://polbots.com/guides/polymarket-high-probability-strategy)
- Buys at ≥90¢: $276.8M spent, 96.4¢ average price, 98.4% won, +1.96% after fees.
- By band (after fees): <50¢ −11.42% (on $198.6M); 50–70¢ −0.60%; 70–90¢ +9.23%; 90–95¢ +5.15%; 95–98¢ +2.02%; 98–99¢ −0.49%; ≥99¢ −0.17%.
- Midterm election markets returned +4.1% on $124M; all other ≥90¢ buys returned +0.19% on $149M.
- Time before close (sports): buys in the last hour returned about 1%; in the last ten minutes 0.12%.
- In one market in nine the losing outcome had traded at ≥ 90¢ at some point; one in sixty had traded at 99¢. Most 99¢ losers were in-play sports.
- Caveat from the source: one week of data, with the total driven by one category.

**Other empirical or analytical items**
- Matilla Serrano (SSRN 7473404, abstract): "higher variance can sharply increase the chance that a zero- or negative-drift trader completes the contract"; negative-drift high-variance type passes 33.84% of evaluations vs 11.71% for negative-drift lower-variance type ($3,000 target, $2,000 drawdown, 20-day horizon per stage). — [SSRN 7473404](https://papers.ssrn.com/sol3/papers.cfm?abstract_id=7473404)
- Lim (SSRN 7178078): contract value "concentrates on a narrow risk-sizing ridge near 2 per cent daily volatility". — [SSRN 7178078](https://papers.ssrn.com/sol3/papers.cfm?abstract_id=7178078) (abstract)
- Polymarket fee and resolution rules, as quoted by Melbo from Polymarket docs: a share pays $1 or $0; a disputed resolution takes 4–6 days; a market can resolve 50/50 at $0.50 per share.

### Inferences
- **Per-dollar edge:** a binary share at price c that wins with probability q gives a payoff of (1−c)/c per dollar staked when right and −1 when wrong, so EV per dollar = (q − c)/c. Fair price is q = c. Fees and spread shift the effective c upward for buys, so the true sign of EV depends on c_eff = c + fee/share + half-spread (inference; Melbo's −2.0% for 85–95¢ is consistent with this).
- **Single-shot bold bet with a binary share (recomputed, inference):** to win target T by one trade with shares n, stake cost K = cn, profit n(1−c). Set n(1−c) = T → n = T/(1−c), K = cT/(1−c). If the whole stake is the cushion L, then K ≤ L ⇔ c ≤ L/(T+L). With Villahermosa's T = 1.25 L, the threshold is 1/2.25 = 44.4¢; with Funding Predicts Standard (T = 6%, trailing EOD 4%), it is 4/10 = 40¢. A 90¢ share cannot win a 6% target in one bet inside a 4% cushion: stake needed = 0.9 × 0.06/0.1 = 54% of account.
- **Why the single-shot bold bet sits exactly on the ceiling (inference):** under fair pricing (q = c) and c = L/(T+L), a single bold bet passes with probability q = c = L/(T+L). That reproduces the geometric ceiling without any monitoring error (one trade, no overshoot). With fees, q < c_eff and the pass rate falls below the ceiling. This is a useful sanity test for the simulator.
- **Favourites vs longshots (inference, consistent with Melbo's pattern):** both lose the whole stake when wrong. The difference is the win size: at 90¢ a win is about 0.11× the stake, so the path is many small up-steps punctuated by full-stake down-jumps; the down-jump is what overshoots a floor, and the small steps make the +T target slow. Favourites therefore fail mainly by time-out at small sizes and by downside overshoot at large sizes. At 10¢ a win is 9× the stake, so the path is many full-stake losses punctuated by large up-jumps; an up-jump that overshoots the target still passes, so the upside overshoot helps, but the high loss frequency drags the path to the floor and exposes it to spread and variance. This is consistent with Melbo's 90% time-outs for favourites at 1% and the 42% pass for longshots at 1%.
- **Under fair prices the ceiling is price-independent in continuous monitoring.** A binary position at a fair price is a martingale for any size, so the price band changes pass rate only via overshoot, time, and costs. Spreads and fees are the likely driver of very negative EV at extreme prices, but Melbo does not decompose its −33% Kalshi longshot figure, so that is a gap.
- **Price bands are structural, not cosmetic.** A 20–80¢ band (PropMarket) removes both tails; a ≤85¢ entry cap (Funding Predicts) removes the favourite grinding region; 10–90¢ (Lux) removes only the extreme tails. Each band changes which jump structure the buyer can take.

### Gaps
- No peer-reviewed or reproducible study of prediction-market challenge pass rates was found. Melbo's data is not public in full; Polbots' window is one week.
- No source reports a per-band pass probability with fees, spreads and trailing floors together in a reproducible form.
- Melbo's Kalshi longshot EV of −33% lacks a decomposition into spread, fee and resolution effects.
- The unequal-odds version of Dubins–Savage (binary payoff with odds (1−c)/c) was not found; the classical theorem is for even-money bets (see Key Question 3).

---

## Key Question 3: Optimal sizing to maximise P(pass) or EV of the attempt (not Kelly growth); dynamic programming and optimal stopping

### Takeaway
Kelly maximises long-run growth, not the probability of hitting a target before a floor or a deadline. For reaching a goal before ruin, the classical theory is Dubins and Savage's red-and-black: in the sub-fair case bold play (stake the whole fortune, or the amount needed to reach the goal, whichever is smaller) is optimal; in the super-fair case the optimal policy is time-dependent, and timid play is optimal without a deadline. Browne (1999) shows that maximising the probability of reaching a goal by a fixed deadline is equivalent to buying a digital option, and that the optimal policy is independent of drift for a single asset with constant coefficients. No source found solves the full prop-challenge problem (trailing floor, daily bracket, deadline, binary payoffs, fees) by dynamic programming. A simulator-based search over stake rules is therefore what the literature supports.

### Cited Findings

**Dubins and Savage (1965/1976) and the bold-play results** (as presented in [Sudderth, "How to Control a Process to a Goal"](http://users.stat.umn.edu/~sudde001/personal_page/Goals.pdf) and [Random Services, Red and Black](https://www.randomservices.org/random/games/RedBlack.html); original book: [Dubins & Savage, *How to Gamble If You Must*](https://hannig.cloudapps.unc.edu/STOR054/handouts/Casino.pdf) (2008 PDF))
- Red-and-black: start x, goal g > x, stake s ≤ x on an even-money bet with win probability p; bold stake `B(x) = min{x, g − x}`.
- Theorem 1: if p ≤ 1/2, bold play is optimal.
- Bold-play value: `F(x) = pF(2x)` for x ∈ [0, 1/2]; `F(x) = p + (1−p)F(2x−1)` for x ∈ [1/2, 1] (normalised g = 1); `V(g/2) = p`, `V(g/4) = p²`, `V(3g/4) = p + (1−p)p`.
- Limited time, sub-fair: bold play remains optimal (Dvoretzky, in Dubins & Savage). Super-fair with limited time: optimal policy is time-dependent ("small bets are good when there is lots of time remaining, but big bets are necessary when time is running short"); exact solution by Kulldorff (1993).
- Super-fair without deadline: timid play (stake one unit) is optimal (Ross, as cited in [Cambridge J. Applied Probability note, j11978](https://www.cambridge.org/core/services/aop-cambridge-core/content/view/C0113D810CB5D515E2BA105620C652DF/S002190020000231Xa.pdf/twoperson_redandblack_games_with_betdependent_win_probability_functions.pdf)).
- Continuous-time version (Pestien & Sudderth 1985, via Sudderth): sub-fair (µ0 ≤ 0) optimal policy is `s_t = X_t` (bold); reach probability printed as `(x/g)^(1 − 2µ0/σ0²)` (the σ0 term is garbled in the PDF extraction; verify from source). Super-fair: reach the goal with probability one using `s_t = α·X_t` with small α.
- Continuous-time red-and-black (JSTOR 3689428, abstract only): maximise µ/σ² at each position; "bold (timid) play is optimal for subfair (superfair)". — [JSTOR 3689428](https://www.jstor.org/stable/3689428)

**Browne (1997, 1999, 2000)**
- Browne 1997, *Survival and Growth with a Liability* (Math. Oper. Res. 22(2):468–493): an investor withdraws continuously; the "danger zone" has positive ruin probability. For the survival problem (maximise P(reach safe region before bankruptcy)), "an optimal policy does not exist for this problem", but ε-optimal policies exist. — [MOR abstract](https://pubsonline.informs.org/doi/10.1287/moor.22.2.468)
- Browne 1999, *Reaching Goals by a Deadline: Digital Options and Continuous-Time Active Portfolio Management* (Adv. Appl. Prob. 31:551–577): "the optimal policy to maximize the probability of reaching a given value of wealth by a predetermined time is equivalent to simply buying a European digital option with a particular strike price and payoff"; for a single stock with constant coefficients "the optimal policy is independent of the underlying drift". — [Cambridge abstract](https://www.cambridge.org/core/journals/advances-in-applied-probability/article/abs/reaching-goals-by-a-deadline-digital-options-and-continuoustime-active-portfolio-management/73CD9DEE7FCCD733988A72AFCE62573A); [PDF](https://business.columbia.edu/sites/default/files-efs/pubfiles/841/reaching_goals.pdf)
- Browne 1999 closed-form value (printed, garbled in the excerpt; verify in PDF): `V(t,x;b) = Φ(Φ^(−1)(x/(b e^(r(T−t)))) + (µ−r)√(T−t)/σ)` (the exact placement of the √ term and the discount factor should be checked).
- Browne (2000), "Can you do better than Kelly in the short run?": compares the Kelly policy with the policy that maximises the probability of reaching a given value by a given deadline; the probability-maximising policy is used as the benchmark. — [Browne 2000 PDF](https://finance.martinsewell.com/money-management/Browne2000.pdf) (excerpt only).

**Challenge-specific sizing evidence (simulations; levels vary by rule set, so only shapes are comparable)**
- Villahermosa's size sweep (one-minute index futures, 1,713 sessions per the LinkedIn summary): single-peaked in size; maximum at one full contract (40.4%); micro contracts far lower (0.5% at one micro). — [Finetiq walkthrough](https://ideas.finetiqsystems.com/en/papers/prop-firm-barrier-model/)
- Hall (SSRN 7453580, abstract): "position sizing alone yields a pass probability near 0.40, against a measured cohort rate of 0.168"; "at a fixed cadence a real edge and aggressive sizing move it by nearly the same amount". Finetiq's walkthrough: at q = 0, the optimal size gives 0.36–0.47, higher with more frequent trading, because at huge size the daily close jumps the barrier. — [Hall, SSRN 7453580](https://papers.ssrn.com/sol3/papers.cfm?abstract_id=7453580); [Finetiq walkthrough of Hall](https://ideas.finetiqsystems.com/en/papers/prop-evaluation-gate-design/)
- RiskKit (10,000 runs per setting; FTMO-style 100K two-step, daily 5%, static 10%, 250-trading-day cap; published 8 Dec 2026). Selected rows (passed both phases / median days / out of time):
  - 45% win, 1:2: 0.25% → 100% / 65 d / 0%; 0.5% → 99.4% / 32 d / 0%; 1% → 90.1% / 15 d / 0%; 2% → 67.6% / 8 d / 0%.
  - 40% win, 1:1: no risk level above 1.3% (2%).
  - 40% win, 1:1.5, 0.25% → 1.1% / 208 d / 34.8% out of time.
  - 55% win, 1:1: 0.25% → 51.8% (46.5% out of time); 0.5% → 75.3%.
  - "In 6 of the 12 win-rate and reward:risk pairs a larger risk passed more often than 0.25%." — [RiskKit](https://www.richcalculation.com/guides/prop-firm-challenge-pass-rate-study/)
- AlphaScala (100,000 runs per setting; 22 Oct 2026; challenge phase only, 10% target, 1–4 trades a day): 40% win 2R: 0.25% >99.9%, 0.5% 98.0%, 1% 87.4%, 2% 54.9%; 50% win 1R (no edge): 0.25% 50.2%, 0.5% 50.4%, 1% 49.9%, 2% 39.3%. — [AlphaScala](https://alphascala.com/blog/ftmo-risk-per-trade-simulation)
- propdesktraders (20,000 per bar; static drawdown): 40% win 1:2 peaks at 0.5% (92%); 33% win 1:2 "no edge" 9% (0.25%), 39% (0.5%), 54% (1%), 53% (1.5%), 54% (2%), 54% (3%). — [propdesktraders](https://propdesktraders.com/learn/prop-firm-risk-study)
- forexthrive (30 trading days): 40% win 2R: 0.25% 8.2%, 0.5% 56.0%, 1% 81.7%, 2% 46.6%. — [forexthrive](https://forexthrive.com/guide/risk-per-trade-prop-firm-challenge)
- dynapips (10,000 per cell): 40% at 2R: 60% (0.25%), 90% (0.5%), 92% (0.75%, peak), 87% (1%); 45% at 1.5R: 27%, 74%, 84%, 83% for the same risk levels (0.25%, 0.5%, 0.75%, 1%). — [dynapips](https://dynapips.com/blog/how-much-to-risk-per-trade-prop-firm)
- EdgeVeris (blog, Sept 2026): "Greater risk may increase the chance of reaching one target while reducing survival to payout." — [EdgeVeris](https://edgeveris.com/blog/expected-value-prop-challenge)

### Inferences
- **Kelly is the wrong objective.** Kelly maximises E[log wealth]; the challenge objective is P(reach +T before the floor, within the time limit), and the evidence above shows the optimal risk for that objective depends on the time limit and the monitoring convention, not just on edge.
- **Vendor tables disagree on levels because their rule sets differ**, not necessarily because one is wrong. AlphaScala tests only the challenge phase; RiskKit tests both phases; forexthrive caps at 30 days (which favours larger risk). Use the table only as a shape check, and calibrate with the simulator's own rules.
- **Stake policy as a control problem (inference).** The stake chooser is a finite-horizon control: state = (balance relative to target and floor, days remaining, daily P&L so far, open exposure), action = stake. Dubins–Savage and Browne say the optimal policy is state-dependent (bold when sub-fair and time-unconstrained; small early and large near the deadline when super-fair). A simulator that searches over stake rules parametrised by (distance to target, distance to floor, time remaining) is the practical route.
- **Binary translation of bold play (inference).** For a single binary share, the bold stake is the one that wins the target in one trade without exceeding the cushion. Feasibility requires c ≤ L/(T+L) (see Key Question 2). Where that fails, the bold rule cannot be implemented as a single trade and the stake rule must split the target across trades, which reintroduces the trailing-floor and daily-bracket costs.
- **Even-money theory does not transfer directly.** Dubins–Savage is for even-money bets. A binary share is an unequal-odds bet with payoff (1−c)/c, win probability q. I did not find the unequal-odds generalisation, so the simulator should not assume bold play is optimal for binary contracts; test it.

### Gaps
- No dynamic-programming or optimal-stopping solution for a challenge with trailing or daily floors, a deadline, and binary payoffs was found.
- Browne (1999)'s value function and policy are printed with extraction errors in the source excerpts; they must be checked from the PDF before implementation.
- Kulldorff (1993) superfair exact solution: cited via Sudderth; not read.
- The "Kelly sizing for prop trading" page from EdgeVeris is titled but its content was not retrieved.
- Ruether (SSRN 7579458) analyses evaluation plus opposing live position; it is not used here because the configuration is one that firms prohibit (see Key Question 4).

---

## Key Question 4: Value of an attempt including the funded stage (payout caps, buffers, splits, repeated attempts, refunds, break-even, option-like fee; parallel attempts and correlation; firm rules)

### Takeaway
A single attempt's expected value is EV = −F + P(pass) × V, where V is the expected payout from the funded stage conditional on reaching it. Break-even pass probability is p* = F/V. Villahermosa is the only source with a full life-cycle model and an explicit seller break-even; its buyer expectation is +0.052 L at the fee it treats as actually paid and −0.018 L at list price, but the paper's own results carry large parameter and implementation uncertainty. Refund and payout-timing rules move EV by amounts comparable to the EV itself, so they must be in the cash-flow model. Parallel attempts are not free diversification: several firms prohibit cross-account hedging and coordinated or multi-account trading, and those rules bound what a simulator should model.

### Cited Findings

**Villahermosa (SSRN 7445798) life-cycle pricing** — [paper abstract](https://papers.ssrn.com/sol3/papers.cfm?abstract_id=7445798); [Finetiq walkthrough](https://ideas.finetiqsystems.com/en/papers/prop-firm-barrier-model/) (full PDF not accessed).
- Parameters (normalised by L): target θ = T/L = 1.25; floor lock-in λ = Λ/L = 1.10; consistency threshold c = 1/2; fee φ = f/L ∈ {0.05, 0.07, 0.10, 0.14}; nominal account A/L = 25; profit share s = 0.9; payout `s × min(0.5 × profit, 1 L)`, at least 0.5 L; qualifying-day threshold 0.10 L; working float 2 L.
- Buyer EV: `EV_buyer = −f + P(passed) × V`. Worked example: V = 0.3501 L, P = 0.3473 → product 0.1216 L. At φ = 0.05: +0.0716 L; φ = 0.07: +0.0516 L; φ = 0.14: −0.0184 L. **Recomputed all three.**
- Headline numbers: "+0.052 L at the fee actually paid and −0.018 L at list price" (abstract). The +0.052 matches φ = 0.07 (0.0516, recomputed), so "fee actually paid" appears to be 0.07 L; the excerpt does not state this explicitly (inference).
- Seller break-even population pass rate: `p* = φ / (V/L)`. With V/L = 0.35: 14.3% (φ = 0.05), 20.0% (0.07), 28.6% (0.10), 40.0% (0.14). Recomputed. At half V, break-even at φ = 0.07 is 40.0%, above the 34.7% best configuration.
- Repeated purchase with a 2 L working float, withdrawals not reinvested (paper's Monte Carlo table):

| Accounts K | Median profit (L) | P(loss) | 5th pct (L) | Evaluations bought | Fees (L) | Runs exhausting float |
|---|---|---|---|---|---|---|
| 3 | +27.946 | 3.5% | +1.79 | 230 | 16.118 | 21.6% |
| 5 | +46.286 | 3.4% | +3.075 | 370 | 25.885 | 25.5% |
| 8 | +73.302 | 3.6% | +4.428 | 584 | 40.868 | 27.1% |
| 10 | +91.105 | 5.2% | −0.882 | 709 | 49.621 | 28.4% |

- Paper's most useful remark: the running minimum of the working balance in the worst 5% of runs passes "practically through zero" at every K, although terminal quantiles are positive.
- Finetiq's recount: Table 8 and Table 11 report the same 5th percentile with different values (K = 3: +1.790 vs +2.175; K = 5: +3.075 vs +2.247; K = 8: +4.428 vs +3.346; K = 10 matches). The cause is a seed difference (4242+K+fee vs 4242+K+fee+float). At N = 3,000 the 5th percentile varies by more than 1 L across seeds; the author says the K = 10 fifth percentile is "not distinguishable from zero".
- Finetiq's recount of the implementation: Python (full contract) 35.6% pass, 0.087 L per evaluation; NinjaScript (micro) 27.8%, 0.051 L; the author calls this "an internal consistency check, not independent replication".
- Operator-side discretion and clawback (per the paper's reading of the agreement): termination "at any time for any reason or no reason"; review of "excessive or unrealistic profit in a single day or a single trade"; clawback of accrued profits. Not priced by the paper (Finetiq notes).

**EdgeVeris, "The Expected Value of a Prop Challenge" (28 Sep 2026)** — [EdgeVeris](https://edgeveris.com/blog/expected-value-prop-challenge). Vendor (sells strategy-testing software; see Key Question 5).
- Formula: `EV = −F + p × q × s × G`, with p = pass probability, q = first-payout probability conditional on pass, G = expected eligible profit conditional on payout, s = trader share, F = fee.
- Worked: F = $500, p = 40%, q = 60%, G = $2,000, s = 80%. Payout probability 24%; expected cash 0.24 × $1,600 = $384; EV = −$116. Event-tree check: fail 60% × −500 = −300; pass-no-payout 16% × −500 = −80; payout 24% × +1,100 = +264; total −116. **Recomputed: −116.**
- Break-even pass probability under the simplified model: `p = F / (q × s × G)` = 500 / 960 = 52.08% (recomputed).
- Refund with first payout (24% × $500 = $120 expected refund) moves EV from −$116 to +$4 (recomputed). The source's warning: "it would be incorrect to remove the entry fee entirely".

**Other formulas and worked examples (vendor or blog sources; reproduced for comparison, not verified)**
- BuildAlpha ([simulator page](https://www.buildalpha.com/prop-firm-simulator/)): `EV = P(pass) × P(paid | pass) × avg payout − expected total fees`. Example: 0.590 × 0.590 × $800 − $100 ≈ +$179; their toy model uses 0.9 per day survival (recomputed: 0.9^10 = 34.9%; 0.349 × 800 − 100 = +179). The 0.9-per-day survival is an assumption, not data.
- NextPips ([calculator](https://nextpips.com/tools/prop-firm-challenge-expected-value-calculator)): expected attempts per funded account = 1/p; `EV per challenge = p × expected payouts − fee`; break-even p = fee / expected payouts (its example: 9.3%, recomputed 250/2,700).
- Forex Mentor ([article](https://forexmentor.org/articles/prop-firm-challenge-fee-vs-expected-profit/), 11 Dec 2026): fee $300, payout $2,400 → break-even 12.5%; EV at 20% = +$180; at 5% = −$180 (recomputed).
- HyroTrader ([blog](https://www.hyrotrader.com/blog/are-prop-firms-worth-it), vendor): fee $500, payout $3,000 → break-even 1/6; EV at 10% = −$200; at 25% = +$250 (recomputed).
- NexusFi ([article](https://nexusfi.com/a/prop-firms/expected-value-prop-firm-evaluations)): `EV = (p × μ) − F`; "the complete version includes discounting for time and opportunity cost" (not reproduced in the excerpt).

**Life-cycle and payout rules (examples; from firm pages as reported by Melbo and FundedFast)**
- Funding Predicts Standard: profit split up to 90%; payouts every 7 days; lifetime payout cap $100,000 per trader; profit above a cycle's cap never becomes withdrawable (Melbo). Standard 10K: target $600 (6%), trailing EOD drawdown $400 (4%), daily limit $200 (2%) — [FundedFast](https://fundedfast.com/prediction-market-prop-firms) (affiliate-style page; figures consistent with Melbo's). Funding Predicts Elite: 12% target, 5% static drawdown, 3% daily, 80% split (Melbo).
- Lux: 70% split, then 80% from the third payout; payouts capped at 35%, 45% and then 50% of the starting balance (Melbo).
- PropMarket: 70% split or 90% as paid add-on; "one market up to 10% of total profit" consistency; on a 10K account a $500 gain from one market raises the required total from $2,000 to $5,000 (Melbo).
- Refunds: FTMO's CFD 2-Step fee refund is linked to the first reward request; FundedNext distinguishes first reward (Stellar 2-Step) from third (Stellar Lite and newer Stellar 1-Step) ([JoinProp](https://joinprop.com/academy/prop-firm-capital-requirements-what-traders-need-to-know/), affiliate-style page; not checked against the firms' pages).
- Lim (SSRN 7178078): the model includes "the customary fee refund"; with transaction-cost drag, the model-implied average value of a $500 challenge is $221 (56% gross margin for the firm), and 7.5% of simulated buyers reach funded status under an illustrative baseline population.
- Lim (SSRN 7184138, "Phantom Generosity", abstract): across one-step contracts pass probability is negatively associated with value, concentrated among contracts with trailing drawdowns and tighter funded-stage terms.
- Ismayilov (SSRN 7764940, abstract): "only about 7 percent of traders are ever paid" (one dataset, no source given); with round-trip costs of 4–8% of risk, the funded rate per attempt for a no-edge trader falls in a 5–14% bracket (author's argument).

**Parallel attempts, correlation, and rules**
- Independent attempts: P(at least one pass in two) = 1 − (1 − p)^2. Villahermosa: two accounts on the same session "win on at least one of them 99.8% of the time, against 83.0% if the outcomes were independent"; the author flags this as an artefact of rule structure and notes that the agreements prohibit "any activity intended to aggregate or hedge the risk of a collection of unrelated accounts".
- Firm rules on cross-account hedging (examples): Funding Predicts Terms (PDF, 21 May 2026): prohibits "cross-hedging or opening opposing or offsetting positions across two or more accounts", "operating multiple accounts from the same device, network", and "copy trading, mirroring, group-coordinated trading ... designed to guarantee that one or more accounts pass"; a separate Funding Predicts terms page prohibits "hedging positions across separate Funding Predicts accounts" and "coordinating trades across multiple accounts" ([FP ToS](https://fundingpredicts.com/terms)). FTMO forbids hedging across accounts; Lucid, Topstep, E8 and Maven prohibit it too ([FundedHunter list](https://fundedhunter.com/lists/prop-firms-that-allow-hedging); [PropDesk News](https://propdesknews.com/rules/hedging), both vendor lists, Nov–Dec 2026).
- Ruether (SSRN 7579458) analyses an evaluation account combined with an "opposing, smaller position on a real brokerage account". That configuration is the one firms prohibit; it is recorded here for completeness and is not used in this note.

### Inferences
- **The fee is a premium for a digital-type claim (inference).** The buyer holds a claim worth V on passing, at premium F. Its break-even pass probability is p* = F/V; Villahermosa's seller break-even uses the same ratio. Recomputed: at F/L = 0.07 and V/L = 0.3501, p* = 20.0%, the paper's figure. Browne (1999)'s digital-option equivalence is the closest theoretical analogue, though it is for a wealth goal, not a payout-bearing product.
- **Payout caps and split shape V.** V ≤ N × cap × s under a cap; with a cycle cap, profit above the cap is not withdrawable, so V is bounded by the cap, not by the trader's skill. Break-even p* = F/V therefore rises as caps tighten.
- **Refund timing is an option on the first payout.** A refund conditional on first payout adds P(payout) × F to EV (EdgeVeris: +$120 on $500 fee). Fee refunds therefore matter most when P(payout | pass) is high; they do not change the failed-attempt losses.
- **Repeated attempts (inference from Villahermosa's table and NextPips' formula).** Expected fees per funded account = F / P(pass), so a policy of buying until funded has expected fees F/p; with p = 12% and F = $250 (NextPips's example), that is about $2,083 per funded account.
- **Parallel attempts are a correlation problem, not free diversification (inference).** Independent attempts raise P(≥1 pass) to 1 − (1−p)^2; same-signal accounts are correlated and can fail together. Several firms prohibit multi-account coordination and offsetting positions. The simulator should treat parallel accounts as a rule-constrained option, not as a way to aggregate risk; this note does not design around those prohibitions.
- **Lock-in speed matters in the funded stage (Villahermosa).** Splitting the lock-in across several days re-exposes the account to the trailing barrier. Diversified multi-strategy books satisfy best-day caps easily but cannot take the target in one trade, so the trailing floor is their main cost.

### Gaps
- No public, verifiable payout-rate dataset for prediction-market challenges was found. The "7% of traders ever paid" and "payout rates 1–3%" figures are unsourced or come from firm marketing (see Key Question 5).
- Villahermosa's full PDF, data and code were not accessed; claimed EV rests on one data window, and the author's second implementation differs by almost 2×.
- Lim's full model was not read beyond the abstract; the $221 and 7.5% figures are as quoted in its abstract and in a secondary summary.
- Lutsak (SSRN 6814738, "The economics of proprietary trading firm challenge models") is cited by a blog as a working paper; it was not retrieved.
- Youngblood (SSRN 7514219, "The Inherent Value of Retail Prop Firms for Fixed-Size Trading Strategies") claims that a fixed-size, no-edge strategy has "positive expected economic value" when simulated through a prop framework. Only the abstract was read; its data and method are unverified and it conflicts with the seller-margin results above.
- No source models a refused or clawed-back payout in a repeated-purchase setting with a full path simulation other than Villahermosa's qualitative remarks.

---

## Key Question 5: Practitioner strategies for Polymarket-priced challenges, and what firms ban in response

### Takeaway
Practitioners and firms are converging on the same pattern: high-probability favourite grinding and late-resolution buying have thin, category-dependent edges after fees and spread, and their failure mode is a single jump that the loss limit cannot absorb. Firms respond with price bands (≤85¢ entry, 20–80¢, 10–90¢), per-event and per-question caps, consistency rules, and prohibitions on hedging, coordination and "gambling-style" or "all-or-nothing" wagering. The sharpest published evidence is the Polbots and Melbo data on ≥90¢ buying; the sharpest practitioner claims (copy-trading, "nothing ever happens" backtests, anecdotal wallets) are not verified.

### Cited Findings

**Practitioner strategies reported for Polymarket-priced challenges or prediction markets (by strategy)**

1. *High-probability grinding (buy 88–98¢, hold to resolution).*
   - Polbots (9 Nov 2026, one week): ≥90¢ buys +1.96% after fees, but +0.19% outside midterm elections; 98–99¢ −0.49%; ≥99¢ −0.17% — [Polbots](https://polbots.com/guides/polymarket-high-probability-strategy).
   - Reddit, "Nothing ever happens" backtest (14 Dec 2026, geopolitics markets, 1,427 bets at 90–98¢ "No" from Jan 2024): 92.0% win rate versus 92.9% break-even at a 92.9¢ average fill; PnL −$14,735 (no costs), −$29,775 at 1¢ cost per share; 17 of 32 months lost money; worst stretch −$23,061 (Feb–Dec 2026); a single 98.8¢ "No" bet on the copied wallet lost $84,739 — [Reddit r/PredictionMarkets](https://www.reddit.com/r/PredictionMarkets/comments/1ykk42y/i_backtested_betting_that_nothing_ever_happens_on?sort=new). Author's own caveats: 12-hour price buckets, no order-book depth, a self-written keyword list.
   - Reddit, copy-trading an "88-cent yield" wallet (May 2026; a single user's 5-week account: $250 → $284, +13.6%, ~340 trades copied, 38 open) — [Reddit](https://www.reddit.com/r/PredictionsMarkets/comments/1tdexma/polymarket_wallet_loses_78_of_its_trades_and_has). Anecdote, no independent verification, and the thread recommends a specific wallet.
   - Reddit (2026, "A 90% probability doesn't automatically make a trade safe"): "one unexpected outcome can erase the profits from nine successful trades at that price" — [Reddit](https://www.reddit.com/r/PredictionsMarkets/comments/1xio4yl/a_90_probability_doesnt_automatically_make_a?sort=new). Opinion, but the arithmetic is correct.

2. *Late-resolution buying and sniping.*
   - Polbots: buys in the last hour of sports markets returned about 1%; in the last ten minutes 0.12% — [Polbots](https://polbots.com/guides/polymarket-high-probability-strategy).
   - Melbo: entries 24 hours before resolution; no late-resolution result reported. Firms: PropMarket requires markets to resolve within 60 days — [PropMarket](https://prop.market/).

3. *In-play sports.*
   - Polbots: most 99¢ losers were in-play sports ("a goal in stoppage time, an overtime winner, a comeback in the fourth quarter").
   - Reddit, Levante example (r/PredictionMarkets, 2026): a trader bought ~52,000 shares at 90¢ ($47,218) with Levante 2–0 up; 3–3 after a late equaliser and a penalty; the thread reports a further $50,000+ loss the same night. Anecdote; the thread's numbers are not verified — [Reddit](https://www.reddit.com/r/PredictionMarkets/comments/1yjk1q7?sort=new).

4. *Diversification across markets to satisfy consistency and to avoid one-jump losses.*
   - Villahermosa: a portfolio "has no way of taking the target in a single trade", so trailing floor cost is set by how fast profit accumulates; diversified books satisfy best-day caps easily (Finetiq walkthrough).
   - Melbo: "Three favourites a day carry a 28.5% chance of at least one upset, and ten carry 67.3%" — diversification by count does not remove the per-market jump; it averages it.

5. *Gabagool-style paired-share arbitrage on 15-minute crypto markets (Reddit, Dec 2025).*
   - Strategy: buy YES and NO when each is cheap; "keep the average cost of YES + average cost of NO < $1.00". Its own text warns: "the binding constraint ... is not math. It is latency and adverse selection." — [Reddit r/PredictionsMarkets, 8 Dec 2025](https://www.reddit.com/r/PredictionsMarkets/comments/1phgdzd/inside_the_mind_of_a_polymarket_bot_100kmonth). Relevant to challenges only as an example of holding both sides of one market, which firms' hedging and one-trade-per-question rules prohibit (Lux; Funding Predicts).

6. *Sports and news trading under a news rule.*
   - PropCritic (general FX/futures, not prediction markets): of tracked challenges, 65% have a weekend holding rule, 50% a news rule, 38% a consistency rule; 60% static drawdown, 25% trailing, 15% end-of-day — [PropCritic](https://propcritic.com/blog/how-to-pass-a-prop-firm-challenge). Vendor site; population and method not stated.

**What firms ban or cap (Polymarket-priced firms, as of late 2026)**

| Firm | Price rule | Position / risk cap | Consistency | Explicit prohibitions | Source |
|---|---|---|---|---|---|
| Funding Predicts | entry ≤ 85¢ (Standard) | 750 shares per event (10K); 30 open positions; daily 2%, trailing EOD 4% | best day ≤ 35% of cycle profit (50% on 10K); FAQ contradictory | "gambling-style behavior, all-or-nothing wagering", "intentional breaching of risk parameters", "profit-framing ... to game the consistency", cross-hedging across accounts, copy trading, "statistical signatures of automation" (ToS PDF); "latency-based exploitation", "position sizing inconsistent with realistic trading norms" voids simulated gains (Disclaimer) | [FP Terms PDF](https://fundingpredicts.com/legal/terms-and-conditions.pdf); [FP homepage/Disclaimer](https://fundingpredicts.com/); [Melbo](https://melbo.io/en/blog/prediction-market-prop-firms) |
| PropMarket | 20–80¢; resolve within 60 days | none stated; open positions in equity | one market ≤ 10% of total profit; trailing 10% from equity high incl. open positions | none listed on the page excerpt | [prop.market](https://prop.market/); [Melbo](https://melbo.io/en/blog/prediction-market-prop-firms) |
| Maven Predictions | none stated | profit per question ≤ 3% of start balance; max drawdown 5% (evaluation) / 8% (funded) | none | exclusive hedging and cross-account hedging prohibited (FundedHunter list) | [Melbo](https://melbo.io/en/blog/prediction-market-prop-firms); [FundedHunter](https://fundedhunter.com/lists/prop-firms-that-allow-hedging) |
| Lux Prediction Markets | 10–90¢ | one trade per question; profit per trade ≤ 2× risk and ≤ 2%; risk ≤ 1% per topic | none | may void trades at erroneous prices, even days after settlement (Melbo) | [Melbo](https://melbo.io/en/blog/prediction-market-prop-firms) |
| Refract Funding | instant funding | not reported | not reported | not reported | [FundedFast](https://fundedfast.com/prediction-market-prop-firms) (affiliate-style) |

**Market-structure notes that firms reference**
- Polymarket resolution disputes take 4–6 days and can resolve 50/50 (Polymarket docs, quoted by Melbo). Lux may void trades at erroneous prices days after settlement (Melbo).
- Funding Predicts' Disclaimer says accounts are simulated with "no orders sent to Polymarket"; a PropFirmMap review (July 2026, quoted by Melbo) says it trades on real order books. Melbo uses the firm's Disclaimer. This conflict is unresolved.

### Source flags (affiliate, vendor and conflict of interest)

- **Melbo** (melbo.io): prediction-market app with its own market products; disclaims running challenges. Its data is the most detailed available, but it is vendor analysis with commercial interest in prediction markets.
- **Villahermosa** (SSRN 7445798; Trading Wyckoff; Finetiq walkthrough): the author "held and traded such accounts" and "sells educational material and indicators to retail" (per Finetiq; the author's disclosure). Finetiq names this a conflict and rates the paper "Trust: Medium". Treat the buyer-expectation numbers as an upper bound only if the author's assumptions hold.
- **Lim** (SSRN 7178078; SSRN 7184138): "independent researcher"; no disclosure of product interest found.
- **Hall** (SSRN 7453580): affiliation not seen in the excerpt.
- **Tomàs Fernández** (SSRN 7260819): affiliation not seen; the abstract claims close agreement with simulation.
- **Matilla Serrano** (SSRN 7473404), **Ismayilov** (SSRN 7764940), **Youngblood** (SSRN 7514219): affiliations and funding not checked; Youngblood's claim of positive buyer EV conflicts with the seller-margin papers.
- **Ruether** (SSRN 7579458): analyses a configuration firms prohibit (see Key Question 4); not used.
- **EdgeVeris** (edgeveris.com): sells a research and prop-simulation tool; its blog EV example is a worked formula, not data.
- **RiskKit** (richcalculation.com): sells calculators and links to them from its study; methodology is stated; numbers are reproducible in principle.
- **FundedFast** and **PolyMart**: affiliate-style comparison pages (source links, "editorial score", "learn more" links to firms). Treat firm terms on these pages as secondary.
- **AlphaScala**, **propdesktraders**, **forexthrive**, **dynapips**, **breakoutsniper**, **octofunded**, **propfundhub**, **bestprops**, **TradeReview**, **PropCritic**, **NexusFi**, **HyroTrader**, **NextPips**, **Forex Mentor**, **Build Alpha**: vendor, broker or prop-firm marketing content; FX or futures rule sets mostly; their pass-rate tables use differing rules and are not comparable to each other.
- **Resolve Markets** (resolvemarkets.io) and **PropMarket** (Reddit r/PropMarket, 2026): firm marketing.
- **Reddit "Serious question" post** (r/PredictionsMarkets, 2026): a user recommends a specific prop firm ("FundedPoly") and reports no financial incentive; treat as promotional.
- **Polbots** (polbots.com): a guide site; its single-week data is driven by midterm markets. Its ≥90¢ "+5.15%" for 90–95¢ conflicts with Melbo's "−2.0%" for 85–95¢ (see Conflicts below).

### Conflicts and inconsistencies across sources (flagged)
- **Price-band returns:** Polbots reports +5.15% (90–95¢, all buys including late ones, taker fee only, no spread); Melbo reports −2.0% (85–95¢, entries 24 hours before resolution, spread and fees). The difference is likely entry timing and spread (inference). Do not mix the two without stating the convention.
- **Pass-rate levels:** AlphaScala (40% win, 2R, 0.5%): 98.0% for the challenge phase only; RiskKit (same win rate and R, 0.5%): 90.6% for both phases with a 250-day cap; forexthrive (30 days): 56.0%. Differences come from phase count and time limit, not from a single true value.
- **Zero-edge ceiling:** propdesktraders reports 54% pass for a 33% win, 1:2 strategy at 1% risk on static drawdown (no edge; expected R is about −0.01). The implied rule parameters are not stated in the excerpt. If the target is 10% and the drawdown 10% with continuous monitoring, L/(T+L) = 50%, so 54% exceeds the ceiling. Either the parameters differ or breach is checked at closes (Hall's convention), which can exceed the continuous ceiling. Unresolved; the simulator should test this.
- **Funding Predicts consistency rule:** Melbo says the FAQ is "contradictory" on the 50% vs 35% best-day cap; FundedFast and Melbo both give 35% (50% on 10K).
- **Funding Predicts terms dates:** Terms PDF effective 21 May 2026; Disclaimer effective 1 July 2026; the terms page is undated in the excerpt. Rules may differ across these documents.
- **PropMarket time limit:** a Reddit comment says PropMarket imposes a 30-day time limit; the firm page excerpt says markets must resolve within 60 days; the Polbots summary says "20 percent profit target within 30 days". Unresolved.
- **Simulated versus live:** Melbo, Funding Predicts Disclaimer, and Propr say accounts are simulated; PropMarket's funded model is "not clearly disclosed" (Melbo); Lux markets funded accounts as real money (Melbo); PropMarket's Reddit post says "trade real capital on Polymarket and Kalshi". This matters for whether the funded stage has market-impact or only simulated P&L.

### Inferences
- **Why ≥90¢ grinding fails the simulator's rules (inference, consistent with sources).** A 90–98¢ share at a fixed dollar stake gives many small up-steps and rare full-stake jumps down; under a ≤85¢ entry cap (Funding Predicts) or a 20–80¢ band (PropMarket), the strategy is not allowed. Where it is allowed, the 1-in-9 "certain" losers and 1-in-60 99¢ losers, plus the 4–6 day dispute window, make the jump risk the dominant term.
- **What firms ban is what the math rewards.** Price bands, per-event share caps, per-question profit caps, consistency rules, and "gambling-style" / "all-or-nothing" prohibitions all target the same structure: many small wins with occasional full-stake losses (for favourites), or one large win that carries the target (for longshots, and for single-shot bold bets). Under a simulator, these rules should be modelled as hard constraints, not as penalties.
- **Diversification does not remove the jump (Melbo, inference).** Across many markets, the portfolio's loss variance falls but the per-market jump remains, and a common-factor event (an election, a single sports slate) can make many positions fail together. The Reddit "nothing ever happens" and Polbots election cases both show this.
- **Late-resolution and in-play strategies face the largest price moves.** Melbo's dip data (43–45% of winning favourites dipped ≥ 10¢; median 35 minutes below 20¢) and Polbots' late-buy returns (0.12% in the last 10 minutes) suggest the time-of-entry convention is a first-order input for any simulator.
- **Copy-trading and "wallet following" are not verifiable as challenge strategies.** The anecdotal wallet returns are on real accounts with unknown sizing and selection bias, and a copy of a wallet is in practice a sample of its trades at a different price.

### Gaps
- No published, reproducible study of late-resolution or in-play strategies inside a prop challenge with the rules above.
- No source documents the actual rate at which prediction-market challenges are passed or paid out. Unsourced claims (e.g., "payout rates ... hover around 1–3%" from a Reddit firm post; "11.8% of two-phase challenges reached a funded account" from TradeReview, "one study of nearly 10,000 traders", without a citation) must not be used as inputs.
- Firm-rule texts change; Funding Predicts' rules, the Melbo table and the FundedFast table were all checked in Oct–Dec 2026 and disagree on some points (see Conflicts). Re-check the firm's own pages before any simulation is parameterised.
- The "positionmath", "chartriaai", "forexop" and "tradebricks" pages named in the brief were not retrieved; no content from them is included.
- No source analysed hedged or offsetting exposure in a way the note should use; the rule prohibitions above are recorded and are not designed around.
