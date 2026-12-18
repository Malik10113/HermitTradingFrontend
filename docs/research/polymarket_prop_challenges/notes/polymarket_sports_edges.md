# Polymarket Sports Price Edges (evidence as of 2026-12-18)

Scope: where Polymarket sports prices (especially football/soccer 1X2, draw and totals) are predictably wrong or slow, and whether any edge survives costs and out-of-sample checks. Public sources only. Sources are tagged where they are secondary, unverified, or from a commercial or affiliate site.

**Headline for the report writer:** The evidence is mostly null. Pre-match soccer prices on Polymarket tie the sharp bookmaker closing line on accuracy, and every systematic-strategy test found in this pass that nets out fees and spreads is negative or null. The positive backtest returns that exist (e.g. Kampakis's +20–25% equal-stake figures) disappear under liquidity weighting or cost deduction. The positive or non-null findings are: (1) a modest soccer-specific under-pricing of mid and longshot outcomes that a single low-quality source reports and says is shrinking; (2) a persistent default-side (first-listed outcome) over-pricing in Reichenbach & Walther; (3) a faint, untradable in-play lead of the sharp book over Polymarket of about one minute; (4) thin, low-volume markets where calibration errors are larger but where execution is not feasible. No published Polymarket study measures in-play goal or red-card reaction latency.

---

## Q1. Calibration and accuracy of Polymarket sports prices vs outcomes and vs sharp bookmakers (pre-match)

### Takeaway
Polymarket pre-match soccer prices are as accurate as Pinnacle/Betfair closing odds and are well calibrated; the gap to the sharp line is tiny (median 0.7¢ per leg) and does not cover costs, so there is no documented pre-match cross-venue edge.

### Cited Findings
- **Reichenbach & Walther (SSRN 7552098):** 1.49bn on-chain trades, 2.65m traders, 779,344 resolved binary markets (V1 exchange, Nov 2022–Apr 2026). At match start, Polymarket's soccer Brier score equals the bookmaker benchmark (0.1922 each); tennis bookmakers are slightly better, not significantly. Paired comparison: bookmakers give longshots about 0.25pp more probability in soccer (significant), 1.27pp in tennis. Uses last transaction prices, not order-book midpoints. — [SSRN abstract/excerpt](https://doi.org/10.2139/ssrn.7552098); [SSRN copy](https://papers.ssrn.com/sol3/papers.cfm?abstract_id=7552098)
- **Lafargue cross-venue soccer study (GitHub, single author, 2026-06-25):** 2,759 Polymarket soccer matches matched to football-data.co.uk closing 1X2 (Pinnacle where available, ~49%; otherwise market average, de-vigged). Usable events with a genuine pre-kickoff (−1h) trade on all three legs: 1,605. Summed 1X2 Brier: Polymarket 0.5864 vs sharp 0.5872 (noise-level gap; no league where the sharp line wins clearly). Median |PM − sharp| 0.0070; p90 0.021; p99 0.044; 0.6% of legs above 5¢. Pre-match calibration: on the diagonal across buckets (e.g. 0.64→0.70, 0.74→0.73, 0.83→0.92). — [Study writeup](https://raw.githubusercontent.com/tlafargue/polymarket-research/main/studies/2026-06-25-soccer-forecasting-crossvenue.md)
- **Glasson (SSRN 7683871, posted 2026-11-08, search-snippet only; SSRN fetch returned 403):** 166,657 eligible sports markets closed Oct 2023–Sep 2026; 1,500 randomly sampled; prices taken 7 days, 1 day and 1 hour before decision; 3 of 28 testable buckets outside their clustered margins; "no favourite-longshot bias in either category at any horizon" (sports and politics). Trading costs were assumed, not measured. — [SSRN](https://papers.ssrn.com/sol3/papers.cfm?abstract_id=7683871)
- **Lafargue calibration pilot (2026-06-10 with Mar–Apr addendum):** 4,512 binary markets with $10k–$1M lifetime volume, resolved Mar–Jun 2026, 24h horizon, Wilson 95% intervals. Mostly sports and crypto; sports not split out. Every bucket's realized rate falls inside its interval after the addendum. — [Study](https://raw.githubusercontent.com/tlafargue/polymarket-research/main/studies/2026-06-10-calibration-pilot.md)
- **Kampakis, Sun & Firoozye (arXiv 2612.15568, v1 dated 2026-09-07; corresponding author affiliated with a private academy, Tesseract Academy):** 766M on-chain trades, 491,202 "frozen" resolved markets (2022–2026, to 4 May 2026 for trades). Brier skill score at T−24h: 0.28 (≤2-day markets), 0.50, 0.69, 0.91 (>30-day). Aggregate reliability (calibration loss) near zero. — [arXiv HTML](https://arxiv.org/html/2612.15568)
- **Decomposing Crowd Wisdom (arXiv 2602.19520, search snippet only):** logistic recalibration slopes for Sports by time-to-resolution (0–1h through 1mo+) range about 0.90–1.74; I did not confirm the table's exact definition, so the direction of any miscalibration cannot be read from the snippet. — [arXiv](https://arxiv.org/html/2602.19520v1)
- **"Where crowds get it wrong" (PDF, host vernimmen.net, author not identified in the excerpt; not peer-reviewed):** 4,363 cleanly resolved NBA, NHL, NCAA basketball and four European soccer leagues moneyline/draw markets, Aug 2025–Apr 2026. Pre-match soccer shows the strongest "inverse longshot" pattern (see Q2). — [PDF](https://www.vernimmen.net/ftp/where_crowds_get_it_wrong__probability_band_mispricing_on_polymarket.pdf)

### Inferences
- The best-supported pre-match finding is parity with sharp books, not a gap. Two independent groups (Reichenbach & Walther on ~1.5bn trades; Lafargue on 1,605 matched soccer events) reach the same conclusion, though Lafargue's sample is much smaller and uses a constructed closing line.
- Last-trade prices (used in Reichenbach and in the Vernimmen thesis) may overstate default-side bias compared with midpoints, as Reichenbach themselves note. Calibration conclusions depend on the price definition.
- Lafargue's pre-match comparison uses a price roughly 1h before kickoff versus the sharp line at kickoff, which slightly favours the sharp side. The authors argue this strengthens the null because Polymarket is staler and still ties.

### Gaps
- No peer-reviewed or out-of-sample study of Polymarket pre-match soccer versus Pinnacle with midpoints and fee-adjusted trading.
- Lafargue's draw-specific comparison was not separated out; the draw leg is in the aggregate only.
- Glasson's full PDF could not be fetched (403); its numbers come from the SSRN abstract.

---

## Q2. Favourite-longshot bias, draw mispricing, default-side overpricing, and lifecycle effects

### Takeaway
The sign and existence of a favourite-longshot bias depends on weighting and on which outcome is the "default." Equal-count weighting shows anomalies that vanish under volume weighting. The one persistent pattern is default-side (first-listed outcome) overpricing. Soccer-specific mid-range under-pricing is reported by a low-quality source and is said to be shrinking. No study tests the draw leg separately against sharp odds.

### Cited Findings
- **Reichenbach & Walther:** no general market-level longshot bias. Early in the lifecycle, low-probability outcomes are underpriced by 1.32pp in the first interval; the late-stage longshot overpricing peaks at 0.42pp in the ninth interval. Default outcomes are overpriced in every lifecycle bin and in nearly all categories. Soccer's apparent longshot pattern depends strongly on which side is the default; in tennis the default side is overpriced whether it is the longshot or the favourite. — [SSRN](https://doi.org/10.2139/ssrn.7552098)
- **Reichenbach & Walther (at match start):** both Polymarket and bookmakers show a longshot bias in the full sample, but it is not statistically significant. Default outcomes are overpriced before match start and more so during live play, especially in tennis. — [SSRN](https://doi.org/10.2139/ssrn.7552098)
- **Kampakis et al. (arXiv 2612.15568):** count-weighted reverse favourite-longshot pattern at T−7d: longshots (0.05–0.10) underpriced +3.4pp (CI +2.7 to +4.2); favourites 0.90–0.95 overpriced −12.3pp (CI −14.6 to −10.2). Volume-weighted, the 0.90–0.95 gap becomes +6.3pp. Sports drive the count-weighted gap (−6.9pp), with a median sports favourite volume of $37 at the snapshot. Liquid categories (politics, macro) are well-calibrated. — [arXiv](https://arxiv.org/html/2612.15568)
- **Cardozo & Rivero-Wildemauwe (arXiv 2609.12878, submitted 2026-09-11):** 588M trades by 2.48M accounts. Purchases below 10¢ lose 19.3¢ per dollar; purchases at or above 90¢ earn 0.83¢ per dollar. Equal-weighting per contract gives a longshot loss of 6.3¢/$; grouping related contracts by parent event flips it to a gain of 4.1¢/$. The two-sided pattern is "robust in Crypto and Politics but surprisingly absent in Sports." The top decile of longshot buyers earns similar returns to others; the top decile of favourite buyers earns less. — [arXiv](https://arxiv.org/abs/2609.12878)
- **Vernimmen PDF ("Where crowds get it wrong", not peer-reviewed):** no classical longshot bias. Instead, a "band-conditional inverse longshot bias": mid-probability contracts underpriced, mean deviation +0.020 across the price range, peak +0.042 at ~0.45. Soccer drives the effect: all 16 soccer league-region cells are positive; longshot and coin-flip regions show about +0.055; LaLiga peaks at +0.076 in the coin-flip region. Heavy favourites in soccer show a small over-pricing of about −0.04. After a February 2026 microstructure break, the pooled longshot edge falls by roughly two-thirds (Δ −0.042). Ten Bonferroni-significant buckets, all at or below an implied price of 0.46. — [PDF](https://www.vernimmen.net/ftp/where_crowds_get_it_wrong__probability_band_mispricing_on_polymarket.pdf)
- **Lafargue calibration (24h, 4,512 markets, mostly sports and crypto):** residuals flip sign across buckets (0.1–0.2 realized 0.181 vs priced 0.151; 0.3–0.4 realized 0.318 vs priced 0.352). No bucket clears its 95% interval. At 1h, 0.9–1.0 priced 0.995 and realized 0.994. — [Study](https://raw.githubusercontent.com/tlafargue/polymarket-research/main/studies/2026-06-10-calibration-pilot.md)
- **Glasson (SSRN 7683871, snippet):** no favourite-longshot bias in sports at 7 days, 1 day or 1 hour. Politics at 7 days shows favourites winning more often than priced, but backing them is profitable only at zero cost and not at 1¢/share. — [SSRN](https://papers.ssrn.com/sol3/papers.cfm?abstract_id=7683871)
- **Draw base rate (secondary, Stokastic via oddsshopper.com; affiliate-style sports content site):** 676 completed three-way soccer markets on Polymarket US; draws resolved 24.56% of the time (95% CI roughly 21–28%); rate varies by league and era. — [OddsShopper](https://www.oddsshopper.com/articles/prediction-markets/how-often-do-soccer-games-end-in-a-draw)
- **Draw prices in practice (anecdote, Lines.com; exact page not recorded):** Polymarket draw contracts priced at 43% and 45% before matches that ended otherwise. Illustrative only. — [Lines.com](https://www.lines.com/prediction-markets/sports)

### Inferences
- Across studies, equal-weighted calibration in sports shows favourite over-pricing and longshot anomalies. Volume-weighted results and well-traded-market results often remove them. The sports anomaly is therefore likely concentrated in micro-volume markets that cannot be traded at size. Kampakis et al. state this directly; Glasson's cost test supports it.
- Reichenbach & Walther's "default outcome overpriced at every lifecycle bin" is the most consistent persistent pattern. It is plausibly a one-sided buy-pressure effect, and a trade that sells the default side could be tested. No study has yet tested that trade net of spreads and fees.
- The Vernimmen soccer inverse-longshot result conflicts with Reichenbach, Glasson, and Kampakis on sports and with Cardozo on soccer-specific absence. Its own data show decay after Feb 2026, which is a warning against assuming persistence.

### Gaps
- No published study tests the draw leg against sharp draw odds, or measures draw mispricing with bid/ask data. The 24.56% draw base rate is from a single secondary source covering Polymarket US, not the global product.
- The Vernimmen PDF's author and peer-review status are not identified. Treat its soccer result as provisional.
- Cardozo's sports numbers in the snippet table are not clearly labelled, so I have not quoted them.

---

## Q3. Behaviour of prices near resolution (for example, 95–99¢ favourites near full time)

### Takeaway
Near resolution in liquid markets, prices are close to realized frequencies (e.g. 0.995 priced vs 0.994 realized at 1h). Calibration does not visibly break near the end of the market. The exception is thin markets, where Kampakis et al. find "near-close learning" is an artifact of administrative close times.

### Cited Findings
- **Lafargue (calibration, 1h horizon):** 0.9–1.0 bucket priced 0.995, realized 0.994. — [Study](https://raw.githubusercontent.com/tlafargue/polymarket-research/main/studies/2026-06-10-calibration-pilot.md)
- **Lafargue blog (6,000 markets, 24h horizon):** markets priced 0.976 realized 0.976; 1-hour bucket 0.90–1.00 priced 0.995, realized 0.994. Author states the first 2,000-market cohort showed wobbles that flattened as the sample grew. — [lafargue.cc](https://lafargue.cc/)
- **Kampakis et al.:** administrative-clock ECE falls from 1.11pp (T−30d) to 0.39pp (T−1h) on a fixed sub-universe, but on outcome-independent clocks (band exit, last material move) calibration is flat or worsens (last-material-move ECE 3.02pp → 5.20pp). The apparent improvement is a clock artifact. — [arXiv](https://arxiv.org/html/2612.15568)
- **Reichenbach & Walther:** prices improve with market maturity and trading activity, especially early; the default side remains overpriced near the end. — [SSRN](https://doi.org/10.2139/ssrn.7552098)
- **Kampakis et al. (resolution-convergence / favourite fade):** favourites in the 0.90–0.95 band are overpriced count-weighted but calibrated volume-weighted; near-certain buckets (≥0.95) show −1.3pp count-weighted. — [arXiv](https://arxiv.org/html/2612.15568)

### Inferences
- Buying 95–99¢ favourites near the end is not a documented edge: calibration is near parity in liquid markets, and the extreme-bucket gaps reverse under volume weighting. Any profit has to come from paying less than the true probability, which the evidence does not show.
- The Lafargue resolution-convergence probe (recorded in the project FINDINGS as "wrong sign: near-certain bands resolve below ask; the gap pays the ~0.5% void tail") suggests a sell-the-near-certain trade loses to the void tail. This is only summarized in FINDINGS.md, not fully reproduced here.

### Gaps
- No sports-specific near-resolution study (for example, 95–99¢ soccer at the 90th minute) was found. The Lafargue resolution-convergence writeup is referenced in FINDINGS.md but is an internal memo, not published.

---

## Q4. In-play reaction to goals and red cards: overreaction, underreaction, speed

### Takeaway
Betfair exchange studies (not Polymarket) find prices update swiftly and fully to goals, with size of reaction depending on goal surprise. No published study measures Polymarket in-play reactions to goals or red cards. Lafargue's 2-match in-play pilot shows only a faint sharp-leads-Polymarket hint at about one minute.

### Cited Findings
- **Croxson & Reade (Economic Journal 124(575), pp. 62–91, DOI 10.1111/ecoj.12033; Betfair exchange data):** goals scored on the "cusp" of half-time identify the market's response to major news; "prices update swiftly and fully." Abstract read from CentAUR; full text not archived in that repository. — [CentAUR](https://centaur.reading.ac.uk/34884/)
- **Croxson & Reade (secondary summaries, search only):** a later paper reports a sample of 53 matches with a goal just before half-time; prices do not drift after a goal before half-time. Not verified against the full text. — [search summary of the Birmingham record](https://research.birmingham.ac.uk/en/publications/information-and-efficiency-goal-arrival-in-soccer-betting/)
- **AFM 2012 study (Betfair, 2,017 international matches, second-by-second data; search summary only):** reaction size depends on how surprising the goal is; goals by underdogs are more surprising, and the study reports over- and under-reactions. Full text not read. — [AFM 2012 PDF](https://acfr.aut.ac.nz/__data/assets/pdf_file/0013/30046/AFM_2012_120.pdf)
- **2003 World Cup in-game market study (Penn State; search summary only):** soccer prices move infrequently but sharply; late meaningful goals move prices more than early goals. Not read in full. — [ACM 2003](https://clgiles.ist.psu.edu:443/papers/ACM-2003-Sports-Betting.pdf)
- **Lafargue in-play pilot (2026-06-27; World Cup, Croatia–Ghana and Panama–England; 780 aligned snapshots, 60-second polls):** |PM − sharp| mean 0.89% in-play vs 0.65% pre-match (p90 1.71% vs 1.31%). In-play Brier: PM 0.0598 vs sharp 0.0620. Lead-lag correlation peaks at lag −1 minute (+0.11), i.e. the sharp book's prior-minute move weakly predicts Polymarket's next move; n = 15 series; not significant. The sharp source is the-odds-api consensus over ~24 books, not Pinnacle alone. — [Pilot writeup](https://raw.githubusercontent.com/tlafargue/polymarket-research/main/studies/2026-06-27-inplay-divergence-pilot.md)
- **Reichenbach & Walther (in-play):** after kickoff, forecast loss falls sharply as information arrives, particularly fast in soccer. Default-side overpricing becomes more pronounced during live play. One possible explanation given is that sudden information moves probabilities faster than resting orders can be updated or cancelled, allowing trades at stale prices, especially in illiquid markets. — [SSRN](https://doi.org/10.2139/ssrn.7552098)
- **Decomposing crowd wisdom (arXiv 2602.19520, snippet):** Sports 0–1h logistic recalibration slope 1.10; 1–3h 0.96; 3–6h 0.90. Read as near-calibrated; not verified. — [arXiv](https://arxiv.org/html/2602.19520v1)
- **Synthesis across the in-play sources:** Polymarket is at least as accurate as the sharp book live (Lafargue pilot), but has short-lived per-trade distortions (Reichenbach & Walther). — [Pilot writeup](https://raw.githubusercontent.com/tlafargue/polymarket-research/main/studies/2026-06-27-inplay-divergence-pilot.md); [SSRN](https://doi.org/10.2139/ssrn.7552098)

### Inferences
- The strongest documented in-play evidence in this area is Betfair's "prices update swiftly and fully." If that holds on Polymarket, there is no slow reaction to exploit at minute-level resolution. Reichenbach & Walther's stale-order explanation implies distortions exist in short windows, but these are inaccessible without sub-second data.
- Overreaction is not documented for Polymarket. The AFM 2012 "over- and under-reaction" claim is from a Betfair sample and a search summary, not verified.
- Red cards are not covered by any source found in this pass.

### Gaps
- No Polymarket study measures reaction to goals or red cards at sub-minute resolution. The Lafargue pilot covers 2 matches with 60-second sampling, which cannot resolve goal-by-goal latency.
- No in-play red-card study was found on any exchange in this pass.
- The Laika Labs claim that Polymarket goal reactions "often overshoot" is a marketing claim; treat as unverified. — [Laika Labs](https://laikalabs.ai/prediction-markets/world-cup-live-trading-polymarket)

---

## Q5. Latency, "sports delay," and informed in-play traders (Padmaperuma & Guettler and similar)

### Takeaway
No public evidence was found of a Polymarket sports-specific betting delay or of informed in-play traders being measured on Polymarket. The one documented in-play delay is a Crypto.com 3-second pause for retail sports wagers (different venue). The Padmaperuma & Guettler 2026 paper could not be located.

### Cited Findings
- **Crypto.com:** a three-second pause on retail sports wagers, while professional market makers are not subject to it, to manage sharp price swings during live games (per the search summary of a Bloomberg headline, 2025-12-08). — [Bloomberg headline](https://www.bloomberg.com/news/articles/2025-12-08/wall-street-gets-a-3-second-head-start-over-retail-in-event-bets)
- **Polymarket and delay:** search results found no Polymarket live-sports delay announcement. Polymarket's sports integrity work is partnership-based (MLB agreement, LaLiga deal with Palantir and TWG, restricting integrity-risk markets); no latency or delay provision. — [FrontOfficeSports](https://frontofficesports.com/polymarket-la-liga-spain-soccer-deal/); [AOL/Palantir summary](https://www.aol.com/finance/polymarket-taps-palantir-ai-police-211613124.html)
- **Lafargue (archive limits):** the archive's received_at timestamps carry a ~12-second batch-write delay, not wire latency; the authors state the archive cannot time sub-minute latency. — [Project FINDINGS](https://github.com/tlafargue/polymarket-research/blob/main/studies/FINDINGS.md)
- **Lafargue event-latency study (macro prints, not sports):** macro-subject markets reprice in 3–98 seconds over 40–60¢, but the window holds no size. Not sports; summarized only in FINDINGS. — [Project FINDINGS](https://github.com/tlafargue/polymarket-research/blob/main/studies/FINDINGS.md)
- **Polymarket UFC anecdote:** one report says a user turned $676 into $67,608 in seconds during a brief live-odds misfire. The originating article was not identified and the source is described as less established; treat as unverified. — [Search summary only, no article URL recovered]
- **Padmaperuma & Guettler 2026 (anticipation):** searches for the authors and for "anticipation" in prediction-market in-play returned only general insider-trading coverage (Fortune, NPR, law-firm pieces). No paper found.
- **Insider-trading context (not sports-specific):** a criminal case tied to Israeli military-related Polymarket bets; CFTC has not brought insider-trading cases in this space per a Fortune-cited analysis. — [NPR](https://www.npr.org/2026/02/12/nx-s1-5712801/polymarket-bets-traders-israel-military); [Fortune](https://fortune.com/2026/04/02/prediction-markets-insider-trading/)

### Inferences
- A pre-kickoff information edge is not documented on Polymarket sports. The Vernimmen and Lafargue sharp-line results suggest informed flow does not leave a persistent pricing residual.
- If Polymarket is faster than a broadcast feed, that would be an advantage only for those with data feeds; no evidence either way.
- A sub-minute book→Polymarket lead of about one minute (Lafargue) is the only quantified in-play lead, and it is too small to trade after spreads.

### Gaps
- No Polymarket-specific latency measurement against TV or data feeds.
- No study of Polymarket's order-matching delay for sports (the crypto.com delay is a different venue).
- Padmaperuma & Guettler could not be verified. Do not cite without the paper.
- The UFC misfire claim rests on one non-established source.

---

## Q6. Microstructure: spreads, depth, volume, staleness, liquidity around kickoff vs in-play

### Takeaway
Sports markets on Polymarket are often very thin. Median sports favourite volume was $37 at the snapshot in the Kampakis sample, and the thin-market calibration gap is about three times the liquid-quartile gap. Taker strategies lose money after a 2% fee and half-spread, and passive market making is only positive at micro capacity.

### Cited Findings
- **Kampakis et al.:** ECE in the lowest-volume quartile is over 3.0pp at T−7d vs under 1.0pp in the highest quartile; 86% of the thin-market gap survives a 48-hour trade-freshness filter, so the gap is not simply stale prices. Median sports favourite volume was $37. — [arXiv](https://arxiv.org/html/2612.15568)
- **Kampakis et al. (taker signals, order-book data):** every taker family (thin-book favourite, order-book imbalance, wide-spread reversal) loses −14.6% to −53.4% out of sample after the 2% fee and half-spread. — [arXiv](https://arxiv.org/html/2612.15568)
- **Kampakis et al. (passive market making):** +11.93% at a $10 per-market cap, +1.27% at $15, −4.94% at $20, −24.43% at $100 under an adverse-selection fill model. — [arXiv](https://arxiv.org/html/2612.15568)
- **Lafargue market-making kill-shot (all markets):** queue-aware fills flip a naive +0.29¢/share to −0.33¢/share in tight books (84% of volume); fills are about 9× more toxic than average. — [FINDINGS](https://github.com/tlafargue/polymarket-research/blob/main/studies/FINDINGS.md)
- **Lafargue soccer:** Polymarket's spread is about 2¢ (stated as the cost that a cross-venue arb would have to cover). Pre-match legs with real pre-kickoff trades: 1,605 events; about 1,150 matched events were dropped because the most liquid legs had post-kickoff pages (the 3,000-trade offset cap censors liquid markets). — [Soccer study](https://raw.githubusercontent.com/tlafargue/polymarket-research/main/studies/2026-06-25-soccer-forecasting-crossvenue.md)
- **Glasson:** trading cost of 1¢ per share is enough to eliminate politics favourite profits; costs were assumed, not measured. — [SSRN](https://papers.ssrn.com/sol3/papers.cfm?abstract_id=7683871)
- **Sports-market volume context (secondary):** the World Cup winner market traded over $4.2bn by 15 July 2026; this is a futures market, not a match-level market. — [DEV/PolyPunter](https://dev.to/polypunter/11-billion-and-counting-what-prediction-markets-say-about-the-2026-fifa-world-cup-4d)

### Inferences
- Liquidity is concentrated in marquee events (World Cup, Champions League). Domestic-league match markets have very small volume, which means their calibration residuals cannot be traded at size. Lafargue's totals sample includes many thin $1k–$40k markets and finds calibration, but also limits the reach of conclusions.
- Staleness is not the main driver of thin-market miscalibration (86% survives freshness filtering), so the apparent edge in thin books is a real liquidity effect that a taker cannot capture.
- Liquidity around kickoff vs in-play is not quantified by any source found; the 2 World Cup in-play matches are the only in-play sample and are not representative.

### Gaps
- No published league-by-league spread, depth or volume table for Polymarket soccer, pre-match vs in-play.
- No quantified stale-quote frequency for sports markets specifically.

---

## Q7. Documented profitable systematic strategies, whale results, and copy-trading tests

### Takeaway
No documented Polymarket sports strategy has out-of-sample net profit after realistic costs. The best-tested systematic family (taker strategies on the favourite-longshot pattern) loses after costs. Copy-trading evidence is negative: past wallet skill does not predict future skill in the largest wallet sample found.

### Cited Findings
- **Lafargue wallet skill / copy-trading (6,119 wallets):** past wallet edge has zero rank correlation with future edge; the only repeaters are market makers that cannot be copied. — [FINDINGS](https://github.com/tlafargue/polymarket-research/blob/main/studies/FINDINGS.md)
- **Kampakis et al. (count-weighted longshot/favourite strategies):** +25.0% (fade favourites) and +20.6% (back longshots) under equal-stake assumptions in 2025–26; liquidity-weighted returns collapse to −50.7% and −25.5%. — [arXiv](https://arxiv.org/html/2612.15568)
- **Kampakis et al. (ML predictor, out-of-sample 2026, 228,809 observations):** GBM AUC 0.9554 vs market-price AUC 0.9563; Brier 0.07784 vs 0.07710. The model does not beat the price. — [arXiv](https://arxiv.org/html/2612.15568)
- **Cardozo & Rivero-Wildemauwe:** top decile of longshot-buying accounts earns about the same as others; top decile of favourite-buying accounts earns less. — [arXiv](https://arxiv.org/abs/2609.12878)
- **Copy-trading general (secondary, affiliate-style blog):** one source claims 87% of copy setups lose money; this is a blog claim, not verified. — [AirdropAlert](https://airdropalert.com/blogs/polymarket-copy-trading/)
- **Whale / trader anecdote (secondary, news aggregator):** a "former top sports bettor" (Mayuravarma) whose winnings were largely wiped out within a week of becoming a "betting whale." Not verified; not a systematic test. — [MEXC news](https://www.mexc.com/news/197072)
- **Crypto-based whale tracker (Lines.com):** profile pages for anonymous wallets with large sports volume; no performance evidence. — [Lines.com whales](https://www.lines.com/whales/profile/0xfa20eb26)
- **World Cup favourites (anecdote):** CryptoSlate and CryptoDaily reported large losses on Polymarket favourite positions after upsets. Single-event anecdotes, not systematic results. — [CryptoSlate](https://cryptoslate.com/world-cup-bettors-are-losing-millions-on-polymarkets-safe-favorites/)

### Inferences
- The strongest out-of-sample tests (Kampakis; Lafargue) find no net-profitable systematic sports strategy after fees and spreads. Equal-stake backtests that look profitable are the ones most likely to be a volume-weighting artifact.
- Copy-trading is not a supported route to edge. Whale results are anecdotal and survivorship-biased (selection on past wins).

### Gaps
- **dev.to "52,429 resolved Polymarket sports markets":** not found in any search. The closest match is an EdgeLab dev.to post, "The Polymarket Paradox," which reports 1,892 sports markets (1,813 resolved), with >75%-implied markets resolving in the favoured direction 93.6% of the time. Its title says 2,490 markets, which conflicts with its body. The 25–75% band result rests on about 20 markets. Low-quality; I did not open the article, so these numbers come from a search summary and need verifying. — [DEV EdgeLab](https://dev.to/edgelab/the-polymarket-paradox-what-2490-sports-prediction-markets-reveal-about-bookmaker-edge-akc)
- **PolyPeek World Cup 2026 analysis:** no PolyPeek result found. The PolyPunter dev.to article and Prediction Frontier review cover volume and tournament odds, not edge. — [DEV PolyPunter](https://dev.to/polypunter/11-billion-and-counting-what-prediction-markets-say-about-the-2026-fifa-world-cup-4d)
- **mulysan.github.io Polymarket traders analysis:** not found. Searches returned Lines.com wallet pages only.
- **edgeormyth.com copy-trading test:** not found. Results were generic copy-trading guides and affiliate/tool pages (not evaluated).
- **Systematic profitable sports strategy with out-of-sample evidence:** none found.

---

## Q8. Sources that could not be verified or were not found (for the report writer)

- Padmaperuma & Guettler 2026: not found; do not cite.
- dev.to 52,429-market study: not found; the closest EdgeLab article is inconsistent internally and was not opened.
- PolyPeek: not found.
- mulysan.github.io: not found.
- edgeormyth.com: not found.
- Glasson SSRN: abstract only (full PDF returned HTTP 403).
- Cardozo arXiv 2609.12878: abstract only; sports-specific table not parsed.
- Croxson & Reade: abstract only; the 53-match detail is from a secondary summary.
- AFM 2012 and 2003 Penn State papers: search summaries only.
- Lafargue's "Smart Wallets" article and the event-latency sports writeup: not read directly; the findings are taken from the project FINDINGS page.
- Lead not yet read: arXiv 2505.21275 "Do Betting Markets Sense a Goal Coming?" (may bear on anticipation); arXiv 2605.16066 (market-calibrated AFT model for in-play football); Cryptonomist "polymarket price repricing delay" (2026-08-10). These could bear on Q4 and Q5.
- Not covered by any source found: red-card reactions on Polymarket or on exchanges (other than the Betfair 2012 summary); Polymarket order-matching delay for sports.

---

### Evidence strength by claim (cross-question summary)

| Claim | Strength | Notes |
|---|---|---|
| Pre-match Polymarket soccer ≈ sharp closing line | Moderate–strong | Two independent groups; one large (Reichenbach ~1.5bn trades), one matched-sample (1,605 events) |
| Equal-weighted sports favourite/longshot anomalies vanish under volume weighting | Moderate | Kampakis; Glasson; limited to these sources |
| Default-side overpricing persists | Moderate | Reichenbach; not tested net of costs |
| Soccer mid-range inverse-longshot bias | Weak | Single non-peer-reviewed PDF; decaying after Feb 2026 |
| In-play lead of sharp book ≈ 1 minute, <1% magnitude | Weak | 2 matches, 60s sampling, not significant; likely untradable |
| In-play goal reaction speed on Polymarket | Not measured | Betfair evidence suggests swift, full updating |
| Taker strategies profitable after costs | Negative | Kampakis OOS, −14% to −53% |
| Passive market making profitable | Only at micro scale | Kampakis +11.9% at $10 cap, negative at $20; Lafargue negative in tight books |
| Copy-trading / whale skill persists | Negative | Lafargue 6,119 wallets, zero rank correlation |
