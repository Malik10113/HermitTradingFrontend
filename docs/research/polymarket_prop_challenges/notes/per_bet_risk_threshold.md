# Per-bet risk caps across funded challenges, and a proposed FP 10K threshold

Research date: 2026-12-19. Scope: numeric per-bet, per-trade, per-trade-idea or per-event stake or loss caps published by prediction-market, sportsbook-style and (secondary) futures/CFD prop firms. Profit-side caps are listed but excluded from the distribution. Read first: `firm_census_rulebooks.md` and `../REPORT.md`. Nothing here was bought, signed up for or sent to a firm.

## Reading conventions

- **1P**: the firm's own domain, read by me (fetched, or a search excerpt from the firm's domain).
- **1P-Q**: firm text quoted by an aggregator that links the firm's page; the firm page itself was not opened.
- **3P**: third-party review, aggregator or competitor table. Quoted only where the number is needed.
- **CALC**: my arithmetic on cited numbers. "% balance" = cap ÷ account size. "% DD" = cap ÷ the firm's stated max loss or drawdown for that plan. "ND" = not disclosed in any source read.
- Forum or user reports are tier 4.

## 1. Table of numeric caps found

### 1a. Prediction-market firms (Polymarket-priced or prediction-market)

| # | Firm (plan) | Tier | Rule wording (quote ≤ 25 words) | Cap | % of balance | % of DD | Source, read date |
|---|---|---|---|---|---|---|---|
| 1 | PolyFundr (all sizes) | 1P | "5% max risk per trade" (sizes share one rule set) | 5% per trade | 5% | 25% (of 20% total DD) | http://support.polyfundr.com/faq/general, fetched 2026-12-19. The base ("starting balance") is 3P only, polymart 2026-06-18 |
| 2 | Lux Trading Firm (5K / 10K) | 1P | "Max risk per trade (1%)"; $50 at 5K, $100 at 10K | 1% per trade | 1% | 25% (of 4% trailing) | https://luxtradingfirm.com/prediction-markets-funded-accounts/ (search excerpt, read 2026-12-18; census) |
| 3 | Prop Hub (all sizes) | 1P | "Per-outcome limit (5%)": 5% of starting balance summed over buys; $500 at 10K | 5% per outcome | 5% | 25% (of 20% DD) | https://prop-hub.pro/blog/get-funded-polymarket (blog, published 2026-11-05, updated 2026-11-13; census) |
| 4 | Lenium Capital (25K example) | 1P | "Largest position in one event: 5% of the account, fees included"; half for markets resolving within the hour | 5% per event (2.5% within-hour) | 5% | 50% (of 10% static floor) | https://www.lenium.capital/learn/what-is-a-prediction-market-prop-firm (page dated 2026-10-10). Lenium's own $25K evaluation is used as the worked example |
| 5 | Funding Predicts (10K) | 1P | "750 shares per event" at 10K (max share size; FAQ heading "What is the risk per event limit?" answer not captured) | No USD cap. CALC: 750 × price = $375 at 50¢, $637.50 at 85¢ | CALC 6.4% at 85¢ | CALC 159% at 85¢ | https://fundingpredicts.com/purchase (read 2026-12-18 per census). FAQ page read 2026-12-19: headings only. Terms §6.1 (PDF excerpt, 2026-06-15): "applicable loss, drawdown, position, and share limits" |
| 6 | Prime Sports Funded (sports) | 1P | "Stake: The bankroll share staked per bet, between a minimum and a maximum"; 2% to 5% ($200–$500 at 10K) | 5% per bet (2% min) | 5% | 25% (of 20% max loss, 1-step) | https://primesportsfunded.com/ (search excerpt, undated; read 2026-12-19) |
| 7 | BetFunder (sports, 1-phase) | 1P | "Stake limits stop a single result from deciding your challenge"; $200 max at $10K | $200 per pick at $10K (5% at $1K and $2.5K; 2% at $5K–$50K) | 2% | 13.3% (of 15% max overall loss) | https://www.betfunder.com/rules-faq (search excerpt, read 2026-12-19) |
| 8 | BetPro IQ (sports, 1-step) | 1P | "Maximum stake per bet: 5% of account size, subject to acceptance" | 5% per bet | 5% | ND (max overall loss not in the guide) | https://betproiq.com/how-funded-sports-betting-works (guide updated 2026-08-04) |
| 9 | Maven Predictions (3P-only cap) | 3P | Profit per question up to 3%. This is a profit cap, not a loss cap. Excluded from the distribution | — | — | — | Melbo 2026-10-23 |

### 1b. Futures, FX and CFD prop firms (secondary reference)

| # | Firm (plan) | Tier | Rule wording | Cap | % of balance | % of DD | Source, read date |
|---|---|---|---|---|---|---|---|
| 10 | Forexive Instant | 1P (firm blog) | "Instant also caps every trade at 1% risk of the initial balance" | 1% per trade | 1% | 33.3% (of 3% overall, Instant; CALC) | https://forexive.com/blog/how-much-to-risk-per-trade-prop-firm (2026-12-04) |
| 11 | Hola Prime (funded, futures) | 1P-Q | "Max. Risk Per Trade Idea: 2% of initial balance", stop loss required | 2% per trade idea | 2% | ND | holaprime.com text quoted by https://rulesofprop.com/rules/max-risk-per-trade (verified 2026-08-20) |
| 12 | Funding Traders (Pro) | 1P-Q | "Maximum Risk per trade idea = 2% of the initial account balance" | 2% per trade idea | 2% | ND | fundingtraders.com help article quoted by rulesofprop (verified 2026-08-20) |
| 13 | FunderPro (Instant) | 1P-Q | "You may not risk more than 2% of the account balance per trade idea" | 2% per trade idea | 2% | ND | support.funderpro.com article quoted by rulesofprop |
| 14 | Maven Trading (Instant, forex/futures, not the Polymarket product) | 1P-Q | "MAVEN INSTANT has a 1% maximum risk per trade." | 1% per trade | 1% | ND | rulesofprop quote |
| 15 | Alpha Capital Group (<50K) | 1P-Q | "Max Risk per Asset: $5,000, 3% … Alpha Direct, 1%" (open loss per asset, not per trade) | 3% open loss per asset | 3% | ND | rulesofprop quote; kara-trading-tools 2026-11-01 |
| 16 | Blueberry Funded (funded) | 3P (firm quote in article) | "Every funded trader starts with a maximum risk of 1.5% per trade idea." | 1.5% per trade idea (1% Flex 1-step) | 1.5% | ND | ChartLabs, 2026-12-17 |
| 17 | FundingPips (<$50K, funded Master) | 3P | "3% of initial balance for accounts under $50,000" (2% at ≥$50K) | 3% | 3% | ND | tttmarkets, 2026-12-06 |
| 18 | XPips (funded) | 3P | 2% of balance per trade idea per day | 2% | 2% | ND | tttmarkets, 2026-12-06 |
| 19 | Xpert Funding (standard / instant) | 3P | 2.5% standard, 1% instant | 2.5% / 1% | 2.5% | ND | tttmarkets, 2026-12-06 |
| 20 | Dolvero (1-step / 2-step) | 3P | 2% of current balance per trade idea (hard breach) | 2% | 2% | ND | thegodfunded, 2026-10-25 |
| 21 | Fintokei, forTraders, OneFunded, Fundex, Upcomers (4 rows; 1% on some tiers) | 3P | 3% per trade idea or open trade (Upcomers 3%→1% by programme; OneFunded 1% Instant) | 3% (1% on some tiers) | 3% (1% on some) | ND | thegodfunded, 2026-10-25 |
| 22 | FTMO | 3P | "No fixed figure"; recommends 1–1.5% | not disclosed | — | — | tttmarkets 2026-12-06; ChartLabs 2026-12-17 |
| 23 | ForRealFunding | 1P (blog) | Reserves the right to close accounts for reckless risk "even where no numerical limit has technically been breached" | not disclosed | — | — | forrealfunding.com, 2026-07-30 |

### 1c. Prediction-market third-party rows (not first-party)

| # | Firm (plan) | Tier | Rule wording | Cap | % of balance | % of DD | Source, read date |
|---|---|---|---|---|---|---|---|
| 24 | For Traders beta (prediction) | 3P (conflict) | "max risk 1% per trade" (TradeInformer); "5% max risk per event" (VettedBrokers) | 1% and 5% | 1%, 5% | ND | TradeInformer 2026-03-13; VettedBrokers 2026-08-28 |
| 25 | GetBet Funded (sports) | 3P | "1–10% per market" (2-phase, $1K–$50K) | 10% max | 10% | 50% (of 20% total; CALC) | pipvalley compilation, rules read 2026-10-12 |
| 26 | FundingPicks (sports) | 3P | "1–5% of initial balance" per pick | 5% max | 5% | 50% (of 10% trailing; CALC) | pipvalley compilation, 2026-10-12 |
| 27 | BET2FUND (sports) | 3P | "USD 20 to USD 100" per pick, USD 2,000 example | $100 on $2,000 | 5% | 25% (of $400 max loss; CALC) | pipvalley compilation, 2026-10-12 |
| 28 | Halcyon Predict | 3P | "$50–$400 per prediction" | $400 | ND (account size not captured) | ND | mypropgenius, saved 2026-10-14 to 11-04 |
| 29 | Funding Predicts Elite | 3P | "dollar risk cap per event that scales with price" (no number) | not disclosed | — | — | propfirmreviews 2026-11-23; propcritic 2026-11-21 |

### 1d. Profit-side caps (listed, excluded from the distribution)

PropMarket: 10% of total profit per market (add-on 20%), 1P. RZR: 1% profit per market, 1P. Lux: max earn per contract 2%, 1P. Lenium: max win per event 20% of balance, 1P. TradePath: max profit per event 0.5% of plan size, 1P blog, 2026-09-29. Maven Predictions: 3% profit per question, 3P.

### 1e. Share-count caps (listed, not convertible without a price)

Funding Predicts: 100 shares per event at 1K, 750 at 10K, 1,250 at 25K, 7,500 at 150K (census purchase-page read; 3P propfirmreviews agrees on the 25K and 150K values). CALC: at 85¢ the 10K share cap is $637.50 of worst-case loss. At a $100 stake, the share cap binds only below about 13¢ (100 ÷ 750).

### 1f. User reports

- Forum (tier 4), r/PropFirmTester, 2025-12-01: a $50K Instant Funding account was breached under a "1% per trade idea" rule after a single $575 loss, while the daily and overall limits were not hit. Futures/CFD, not Polymarket.
- No user report of a Funding Predicts or other Polymarket-priced account voided for sizing was found in the searches run on 2026-12-19. The FP terms (§5.3, §6.1) and disclaimer allow voiding and termination for "position sizing inconsistent with realistic trading norms" (1P). This is the nearest first-party basis; no number is attached.

## 2. Distribution

Caps are loss-based, per bet, trade, idea or event, and numeric in % of balance. Share-count and profit-side caps are excluded. Rows with a DD figure are used for the DD distribution.

| Cohort | n (balance) | Median % of balance | Range % of balance | n (DD) | Median % of DD | Range % of DD |
|---|---|---|---|---|---|---|
| First-party, all (1P; rows 1–4, 6–8, 10; row 5 has no % value) | 8 | 5% | 1%–5% | 7 | 25% | 13.3%–50% |
| First-party, prediction markets only (rows 1–4) | 4 | 5% | 1%–5% | 4 | 25% | 25%–50% |
| First-party plus 1P-Q (rows 1–4, 6–8, 10–15) | 13 | 2% | 1%–5% | 7 | 25% | 13.3%–50% |
| All numeric rows (1P, 1P-Q, 3P: rows 1–4, 6–8, 10–27; row 21 counts five firms; For Traders counts twice) | 28 | 3% | 1%–10% | 10 | 25% | 13.3%–50% |

Note on the first-party balance median: 5% of $10,000 is $500, which is above FP's own $400 trailing drawdown. A first-party median on the balance basis therefore cannot be carried across to FP 10K as is. The drawdown basis is the binding one for FP.

Sportsbook-style first-party caps (rows 6–8) cluster at 2%–5% of bankroll. Futures/CFD first-party caps (rows 10–15) cluster at 1%–3%.

## 3. Working threshold for FP 10K

**Working threshold, two parts. Both must hold.** It is a working threshold, not an admissible one, until FP answers in writing.

(a) **Risk per bet ≤ $100** (the stake). That is **1.0% of the $10,000 balance** and **25.0% of the $400 trailing drawdown** (CALC: $100 ÷ $10,000; $100 ÷ $400; the 4% trailing EOD and 2% daily figures are REPORT.md:92).

(b) **Cash at risk opened on one FP day stays below the $200 daily loss limit** (2% daily, REPORT.md:92). Cash at risk per bet is the stake plus the 1× taker fee, `fee = shares × 0.05 × p × (1 − p)` (CALC). Per $1 of stake that is a factor of `1 + 0.05 × (1 − p)`. With two bets a day, each stake must be at most $100 ÷ (1 + 0.05 × (1 − p)). The factor is largest as p → 0, at 1.05, so **$95 per bet** keeps two full losses below $200 at every price: 2 × $95 × 1.05 = $199.50 (CALC). At 35¢: fee per share $0.05 × 0.35 × 0.65 = $0.011375; all-in per share $0.361375; shares = $95 ÷ 0.35 = 271.4; cash at risk = 271.4 × $0.361375 = $98.09; two losses = $196.18 (CALC). The basis is the lowest first-party prediction-market balance cap (Lux, row 2: 1%) and the first-party prediction-market median on the drawdown basis (25%, row set n = 4; rows 1–3 at 25%, row 4 at 50%). The $100 figure sits at or below both medians: it is at the balance-basis minimum and exactly at the drawdown-basis median. The balance-basis median (5%, $500 at 10K) is above FP's own $400 drawdown, so it cannot be carried across. Row 4 (Lenium: 50% of drawdown; that ratio applied to FP's $400 drawdown gives $200, not Lenium's $500 cap at 10K) is inside FP's $400 drawdown but above the 25% drawdown median, so it is not used either. The working assumption is that FP's rules contain no per-bet USD cap. The numeric exposure limits captured so far are the 750-share event cap, which does not bind at $100 for any price above about 13¢ (CALC), and a 30-open-position limit (REPORT.md:92; propcritic 2026-11-21, third party). FP's FAQ has the headings "What is the risk per event limit?" and "How many positions can I have open at once?"; the risk-per-event answer was not captured (the 2026-12-19 fetch returned headings only). This threshold is a working assumption until FP answers in writing.

Two boundary checks, both CALC:

- The C4 zero-edge candidate at $150 is 1.5% of balance and 37.5% of drawdown. It exceeds both the balance-basis minimum (1%) and the drawdown-basis median (25%). Two full $150 losses ($300) exceed FP's $200 daily limit, so one loss is allowed and two are not.
- At $100, two full losses are $200 before fees and $206.50 with the 1× fee at 35¢ (CALC: 2 × $100 × 1.0325). That breaches the $200 daily limit under either breach convention, so part (b) fails at $100. At $95, two full losses are $196.18 at 35¢ and at most $199.50 at any price (CALC), below $200 under either reading. The breach convention still matters at the edge, which the census lists as unresolved (up to 13 points on zero-edge pass rates). The FP question below asks for it explicitly.
- Illustration (CALC, not a C4 result): a capped, 35¢, $80, 2/day policy passes both parts: $80 ≤ $100 per bet, and 2 × $80 × 1.0325 = $165.20 < $200. The C4 session master (`docs/SESSION_MASTER_2026-12-18_CHALLENGE_C4.md`) does not list this candidate. Its rank-1 row is fixed 30¢, $150, 1/day, which fails part (a).

## 4. Question to send FP in writing

> What is the maximum USD loss allowed per bet? Does one match's three 1X2 outcomes count as one event for the per-event share cap? Is a $100 stake on one outcome at 10K within your rules, and does a second $100 loss the same day breach the $200 daily limit?

(50 words.)

## 5. Source notes

- FP FAQ (fundingpredicts.com/faq, fetched 2026-12-19): 88 answers across 13 categories. Only headings were readable; answers to "What is the risk per event limit?", "What is the max share size?" and "Are excessive risk-taking and gambling prohibited?" were not captured.
- PolyFundr (support.polyfundr.com, fetched 2026-12-19): this is the only firm whose per-trade cap was read directly from a fetched first-party page this session. Also: "Only realized profit from closed positions counts toward payout eligibility."
- Funding Predicts terms §5.3 (PDF excerpt, 2026-06-15): the firm "may void trades" where it "reasonably believe[s] a rule has been violated". This is a sizing-consequence basis, not a number.
- propcritic (2026-11-21, third-party, says it checked FP's pages on that date): lists "30 open positions" and "Elite … dollar risk cap per event that scales with price". No Elite figure is given.
- Searches run 2026-12-19: funded sports-bettor stake caps; prediction-market max risk per trade; prop-firm max risk per trade; FP account voided for sizing; prediction-market breach reports. No query contained personal data or repo names.

## 6. Caveats

- The distribution mixes firms with different balance and drawdown definitions (static, trailing, end-of-day, open loss per asset, per idea, per event). The DD column is a ratio, so it does not capture those differences.
- Several 1P rows come from search excerpts or undated pages (rows 2, 6, 7). Row 1 is a direct fetch.
- The 1P set has four prediction-market numbers. That meets the brief's threshold of three, so no fallback is needed, but the count is small.
- Lenium is a single learn page; its rule may be an illustrative example rather than the live rulebook.
- FP has no published USD per-bet cap found in any source. The proposal is a conservative transfer from other firms, not a reading of an FP rule.
- No profit claims are made. The threshold limits exposure; it does not imply that any bet or strategy is profitable.
