# Polymarket-priced prop firms: census and rulebook numbers (as of 2026-12-18)

Scope: part A of the split. Owns the census and the per-firm rulebook numbers. Fill/execution mechanics and reviews/reputation are only noted in passing.

## Reading conventions

- **First-party** = the firm's own domain. **Third-party** = aggregators, review sites, blogs, or competitors' tables.
- "read 2026-12-18" = I fetched or read that page in this session.
- "search excerpt" = text I saw in a search result from the firm's own domain, because a direct fetch failed (HTTP 429) or the page was not usefully fetchable. Treat these as lower-confidence than a full fetch.
- Third-party "checked" dates are the dates those sources state for their own readings.
- Where first-party and third-party sources disagree, both are recorded under Conflicts (Key Question 2).
- Nothing was signed up for, purchased, submitted, or sent to any firm.
- Research went beyond the usual call budget (about 24 calls) because the census needed it. Gaps are listed in each section.

---

## Key Question 1: Which firms sell Polymarket-priced (or Polymarket + Kalshi) simulated accounts?

### Takeaway
At least 17 brands sell or advertise prediction-market simulated accounts. Five have first-party evidence of Polymarket pricing: Funding Predicts, PropMarket (Polymarket + Kalshi), Refract Funding (Kalshi + Polymarket), FundMyPrediction, and PolyFundr. Maven Trading mixes Kalshi and Polymarket through a Match-Trader feed according to third-party sources. Many others have a venue that I could not confirm. The Kalshi-only firm found is GOAT Funded Predictions, which is listed separately and excluded.

### Cited Findings

Census table. "Evidence" shows whether I read the firm's own page. "Venue" is the price source with its basis.

| # | Firm | Entity / jurisdiction | Venue (price source) | Evidence | Status / launch | Sources |
|---|---|---|---|---|---|---|
| 1 | **Funding Predicts** (fundingpredicts.com) | Funding Predicts Holdings, Inc., Delaware; 108 Lakeland Ave, Dover DE | Polymarket. Disclaimer says simulated pricing "modeled by reference to publicly available data from Polymarket"; "not affiliated" except "outside of the Polymarket builders program" | First-party: homepage, /purchase, /terms, Disclaimer (read 2026-12-18). /faq accordion answers not captured | Live. Third-party says launched June 2026 ([Melbo](https://melbo.io/en/blog/prediction-market-prop-firms)). Terms last updated 2026-06-19 ([terms](https://fundingpredicts.com/terms)) | [purchase](https://fundingpredicts.com/purchase), [terms](https://fundingpredicts.com/terms), [disclaimer text on homepage](https://fundingpredicts.com) |
| 2 | **PropMarket** (prop.market) | Site says "affiliate of Prop Account, LLC"; assessments by "Prop Account, LLC"; Trader Agreement with "Prop Account LC" (typo in source). Melbo: Prop Account, LLC (Florida) and Prop Account Cayman, LC | Polymarket and Kalshi (first-party: "We fund skilled traders on Polymarket and Kalshi") | First-party homepage/FAQ (read 2026-12-18) | Live. Press coverage 2026-06-08 ([Finance Magnates](https://www.financemagnates.com/forex/new-york-startup-propmarket-takes-prop-trading-model-into-prediction-markets/)). An embedded waitlist modal still says "launch May 15th" (stale) | [prop.market](https://prop.market/) |
| 3 | **Refract Funding** (refractfunding.com) | Refract Enterprises Inc., 1401 Pennsylvania Ave Unit 105 #5191, Wilmington DE (first-party footer) | Kalshi and Polymarket, one account (first-party) | First-party: [prediction-market-prop-firm](https://refractfunding.com/prediction-market-prop-firm) (updated 2026-12-15), homepage (read 2026-12-18). /app/guide returned an empty JS shell | Live. Launch date not captured | [homepage](https://refractfunding.com/) |
| 4 | **FundMyPrediction** (fundmyprediction.com) | Not captured on the homepage | Polymarket ("Live data powered by polymarket.com"; "not affiliated" with Polymarket) (first-party) | First-party homepage (read 2026-12-18). FAQ/Rules not captured | Homepage reads "Now open". Third-party says FAQ banner still read "launching soon" at the time of their read ([onchainprops](https://onchainprops.xyz/blog/polymarket-prop-firms)) | [homepage](https://fundmyprediction.com/) |
| 5 | **PolyFundr** (polyfundr.com) | Not captured | Polymarket (first-party title: "Trade Polymarket with up to $50,000 in funded capital") | First-party search excerpt only; direct fetch of / and /faq returned HTTP 429 | Live. Excerpt says "Figures updated July 2026" | [polyfundr.com](https://polyfundr.com/) (excerpt) |
| 6 | **Maven Trading / Maven Predictions** | MAVEN EDU-FZCO, UAE free zone, trade licence 60823 (DIEZ), Dubai. Operating since 2022 (third-party) | Kalshi or Polymarket "following" events via a MatchTrade feed; "Data feed powered by Match-Prime" (third-party read of Maven's terms) | Third-party only. First-party URLs (maventrading.com/prediction-markets, /faqs) were cited by others but not fetched by me | Predictions product live since 2026-04-27 ([Firdaus](https://alexfirdaus.com/prediction-markets-prop-firms/)). Terms v2026.3, effective 2026-11-05 ([thegodfunded](https://thegodfunded.com/en/firms/maven/)) | [thegodfunded](https://thegodfunded.com/en/firms/maven/), [melbo](https://melbo.io/en/blog/prediction-market-prop-firms) |
| 7 | **Lux Trading Firm — Prediction Markets** | Lux Trading Firm Ltd, London (company 13160991) and Lux Trading Firm ME L.L.C-FZ, Dubai (2311235.01). Says it carries out no regulated activities | Not named on the firm's page read (first-party excerpt). Melbo: "Not named" | First-party search excerpt of [luxtradingfirm.com](https://luxtradingfirm.com/prediction-markets-funded-accounts/) (2026-05-28 publication) | Live. Launched May 2026 ([Firdaus](https://alexfirdaus.com/prediction-markets-prop-firms/)) | [luxtradingfirm.com](https://luxtradingfirm.com/prediction-markets-funded-accounts/) (excerpt) |
| 8 | **RZR Funded Predictions** | Not captured | Not named. Refract's table: "third-party prediction market prices, in beta" (third-party). propfirmreviews: "RZR Funded web terminal" | First-party excerpts of [rzrfunded.com/prediction-markets](https://rzrfunded.com/prediction-markets/) and help article ([help.rzrfunded.com](https://help.rzrfunded.com/en/support/solutions/articles/158000477153-prediction-1-step), modified 2026-11-16) | Live (beta per Refract's table). Not open to US residents (third-party) | as listed |
| 9 | **Cashed** | Cashed Ltd, UK (Companies House 17256234), per roya-trading | "Polymarket" listed as a reference feed on its status page; the prediction board "mirrors Polymarket markets" (third-party read) | **Third-party only.** Cashed's own rulebook/site not fetched | Live per [PolyMart](https://polymart.app/cashed) (2026-11-25) and roya. roya removed Cashed from its rankings on 2026-11-10 pending verification of a payout (see Key Q2) | [polymart](https://polymart.app/cashed), [roya-trading](https://roya-trading.com/prediction-markets/) |
| 10 | **Propr** (propr.xyz) | Not captured | Polymarket + Hyperliquid HIP-4 (third-party, roya) | **Third-party only.** propr.xyz not fetched | Waitlist. A launch "within ~45 days" was announced 2026-09-10; not confirmed live | [roya-trading](https://roya-trading.com/prediction-markets/), [melbo](https://melbo.io/en/blog/prediction-market-prop-firms) |
| 11 | **Prop Hub** (prop-hub.pro) | Not captured | Polymarket (first-party blog: fills "walk the live Polymarket order book") | First-party blog excerpt (published 2026-11-05, updated 2026-11-13). Not listed on any aggregator I read | Live status not verified | [prop-hub.pro blog](https://prop-hub.pro/blog/get-funded-polymarket) (excerpt) |
| 12 | **PolyFunded** | Not captured | Polymarket (third-party: propfirmreviews table) | Third-party only | Status conflicting: roya says live at its 2026-09-15 read; onchainprops says "site is under maintenance" (undated) | [propfirmreviews](https://propfirmreviews.net/prop-firms/prediction/), [onchainprops](https://onchainprops.xyz/blog/polymarket-prop-firms) |
| 13 | **ForecastFunded** | Not captured | Polymarket (third-party) | Third-party only. Free entry; "pass mark not published" | Listed | [propfirmreviews](https://propfirmreviews.net/prop-firms/prediction/) |
| 14 | **FundedPoly** | Not captured | Polymarket (third-party) | Third-party | Winding down per onchainprops | [onchainprops](https://onchainprops.xyz/blog/polymarket-prop-firms) |
| 15 | **For Traders / ForTraders** | ForTraders founded 2023 (third-party) | "Event contracts"; venue not confirmed | Third-party only (TradeInformer, VettedBrokers) | Prediction product in beta since March 2026. Free-entry competition, not a paid funded product | [TradeInformer](https://tradeinformer.com/prop-weekly/for-traders-launched-the-first-prop-firm-prediction-market-how-does-it-work) (2026-03-13), [VettedBrokers](https://vettedbrokers.net/best-prediction-market-prop-firms/) (2026-08-28) |
| 16 | **Halcyon Predict** (Halcyon Trader Funding) | Halcyon Trader Funding LLC, Michigan (third-party) | "Real-world events"; venue not confirmed | Third-party only ([mypropgenius](https://mypropgenius.com/reviews/halcyon-trader-funding/), saved 2026-10-14 to 11-04) | Live per that review. Primarily a futures firm | as listed |
| 17 | **PropShopTrader** | Not captured | "Polymarket data" (Refract's competitor table, third-party) | Third-party only | Listed in Refract's table | [Refract](https://refractfunding.com/prediction-market-prop-firm) |

Listed by propfirmreviews with no Polymarket or Kalshi confirmation from me. These are census leads and were not researched: **Catalyst** ("Catalyst web platform", from $35, one-step); **L7 Select** (L7 web platform, $20); **Lenium** (web platform, 2-step or 1-step); **Dolvero Prediction Markets** ("Dolvero Predict", $49); **OddsFantasy** (terminal, $19.99, instant); **TheNews.gg** (venue not captured). Also **Funded Prediction Trader** (FundedFast profile; checkout not open per FundedFast). Source: [propfirmreviews](https://propfirmreviews.net/prop-firms/prediction/), [FundedFast](https://fundedfast.com/prediction-market-prop-firms/polymarket).

**Excluded: Kalshi-only**

| Firm | Venue | Evidence | Note | Source |
|---|---|---|---|---|
| GOAT Funded Predictions | Kalshi only (every market and price) | Third-party only (FundedFast, Refract table). goatfundedpredictions.com/pricing not fetched by me | FundedFast gives a Hong Kong legal entity and a $10 "Starter" for a $2,500 account; Refract's table gives "$58 evaluation fee, 8% target within 120 days" for $10K. These conflict. Melbo says it found "no prop firm that works only with Kalshi" because it did not count GOAT | [FundedFast](https://fundedfast.com/prediction-market-prop-firms/polymarket), [Refract](https://refractfunding.com/prediction-market-prop-firm) |

Not a prop firm: Melbo is a prediction-market app that runs no challenges ([Melbo](https://melbo.io/en/blog/prediction-market-prop-firms)).

### Inferences
- The category is young (most launches are between March and June 2026) and changes fast. Several listings already carry status conflicts (PolyFunded, FundMyPrediction, Propr, Cashed).
- Only Funding Predicts, PropMarket, Refract, FundMyPrediction and PolyFundr have a first-party Polymarket claim that I could read. A census at the "Polymarket-priced" level needs those first-party reads to be re-checked before any purchase decision.
- Refract's table claims that PropShopTrader uses "Polymarket data." I found no first-party confirmation, so it stays unverified.

### Gaps
- Entity and jurisdiction are not captured for FundMyPrediction, PolyFundr, RZR, Propr, Prop Hub, PolyFunded, ForecastFunded and FundedPoly.
- Launch dates are not captured for most firms.
- Venue is unverified for RZR, Lux, Cashed, Propr, Prop Hub, Maven (first-party), and the propfirmreviews-only firms.
- Not reviewed at all: Catalyst, L7 Select, Lenium, Dolvero, OddsFantasy, TheNews.gg, Funded Prediction Trader, PropShopTrader.
- A "Halcyon Predict" first-party page was not read.

### Other observations (in passing)
- Melbo counts a firm that prices from Kalshi only as having no Kalshi-only firm; FundedFast lists GOAT as Kalshi-only. The discrepancy is noted above.
- Eligibility (out of scope, one line): Funding Predicts excludes sanctioned countries and, per Melbo, some others including Russia, Ukraine, Japan, Pakistan and Vietnam, and bans VPNs; FundMyPrediction markets itself as "works worldwide"; RZR is not open to US residents (third-party).

---

## Key Question 2: Plans, fees, phases, drawdown, daily loss, time limits, and minimum days, by firm

### Takeaway
Funding Predicts has the most complete first-party rulebook in this set: six sizes, a 6% target, trailing end-of-day drawdown that locks at the starting balance, and a per-size daily loss limit. PropMarket (20% target, 10% trailing equity-high drawdown including open positions) and Refract (no evaluation, 5% trailing drawdown, a profit buffer on withdrawals) have full first-party pages. PolyFundr, FundMyPrediction and Lux have partial first-party reads. Maven, Cashed, Propr, Prop Hub, RZR and Halcyon rely partly on third-party reads.

### Cited Findings

#### Funding Predicts (FP): first-party read 2026-12-18 at [/purchase](https://fundingpredicts.com/purchase), [homepage](https://fundingpredicts.com/), [/terms](https://fundingpredicts.com/terms). The /faq accordion shows only headings; answers were not captured.

Standard evaluation (single phase), first-party:

| Size | Fee (list) | Profit target | Max drawdown | Daily loss | Max shares per event | Consistency (evaluation) | Consistency (funded) | Time limit |
|---|---|---|---|---|---|---|---|---|
| $1K "Claim Free Account" | $0 (limited launch) | $60 (6%) | $40 (4%), trailing EOD | $20 (2%) | 100 | None during evaluation | 50% daily | up to 45 days |
| $10K | $85 | $600 (6%) | $400 (4%) | $200 (2%) | 750 | 50% daily | not captured | up to 45 days |
| $25K | $125 | $1,500 (6%) | $1,000 (4%) | $500 (2%) | 1,250 | 35% daily | not captured | up to 45 days |
| $50K | $209 | $3,000 (6%) | $2,000 (4%) | $1,000 (2%) | 2,500 | 35% daily | not captured | up to 45 days |
| $100K | $359 | $6,000 (6%) | $3,750 (3.75%) | $2,000 (2%) | 5,000 | 35% daily | not captured | up to 45 days |
| $150K | $535 | $9,000 (6%) | $5,500 (3.67%) | $3,000 (2%) | 7,500 | 35% daily | not captured | up to 45 days |

Sources: [purchase](https://fundingpredicts.com/purchase) for prices, targets, drawdown, daily loss, share caps, consistency and time; [homepage](https://fundingpredicts.com/) "Challenge rules": "Max drawdown $40–$5,500 Trailing EOD, locks at starting balance"; "Consistency rule 35%: No single day exceeds 35% of total profit"; "Daily loss limit per calendar day."

- **Drawdown type**: trailing end-of-day, and it **locks at the starting balance** (first-party homepage). Under the earlier FundedFast read, EOD equity sets the floor and the account closes $400 below the high on the $10K size. Treat the lock-at-start behaviour as first-party-stated.
- **Daily loss**: first-party says "per calendar day." Third-party reads say the reset is 00:00 America/New_York ([FundedFast](https://fundedfast.com/prediction-market-prop-firms/polymarket)). The first-party reset time is not confirmed.
- **Time**: first-party "up to 45 days" evaluation deadline. Third-party says 30 days, extendable to 45 ([onchainprops](https://onchainprops.xyz/blog/polymarket-prop-firms)). The first-party FAQ says "Can I extend my evaluation?", but its answer was not captured.
- **Minimum trading days**: not on first-party pages I read. Third-party says 5 minimum trading days during evaluation ([onchainprops](https://onchainprops.xyz/blog/polymarket-prop-firms)).
- **Max open positions**: 30 (third-party, [Melbo](https://melbo.io/en/blog/prediction-market-prop-firms)). Not confirmed first-party.
- **Lifetime payout cap**: $100,000 per trader (first-party, [purchase](https://fundingpredicts.com/purchase)).
- **Elite plan** (third-party only, since the Elite tab content was not captured): 10K at $105, 12% target, 3% daily, 5% static drawdown, 80% split ([Melbo](https://melbo.io/en/blog/prediction-market-prop-firms)). Also $5K–$100K sizes, payouts on demand after 3 qualifying profit days, a per-request cap, and no lifetime cap ([onchainprops](https://onchainprops.xyz/blog/polymarket-prop-firms)). The first-party FAQ has a heading "How does the dynamic share cap work?" that I could not open.
- **Evaluation fee refund**: an unactivated challenge may be refunded within 48 hours of purchase. Fees are non-refundable once a challenge is activated (a trade placed) ([terms §7](https://fundingpredicts.com/terms)).
- **Rule changes**: "Active Challenges will be governed by the rules in effect at the time of activation" ([terms §4](https://fundingpredicts.com/terms), last updated 2026-06-19).

#### PropMarket: first-party read 2026-12-18 at [prop.market](https://prop.market/) (homepage "Full Requirements" and FAQ)

| Item | First-party value | Source |
|---|---|---|
| Plan | "The Evaluation 1-Step" | prop.market |
| Sizes | $5K, $10K, $25K, $50K, $100K; $250K "Coming soon" | prop.market |
| Fee | "Starting at $59 one-time fee," "No activation fee." Per-size fees not on the page I read | prop.market |
| Profit target | 20% (within 30 days) | prop.market |
| Max drawdown | 10%, trailing equity high-water mark ("Tracks from your highest equity point, not starting balance"). FAQ: "live position value is included" | prop.market |
| Daily drawdown | None | prop.market |
| Consistency | 10% of total profit per market (add-on: 20%) | prop.market |
| Price range | 20–80¢ | prop.market |
| Resolve period | Must resolve within 60 days | prop.market |
| Time limit | 30 days (add-on: 60 days, "+10%") | prop.market |
| Inactivity | Closes after 30 days with no trades | prop.market |
| Min payout | 2% profit before a withdrawal | prop.market |
| Withdrawal delay | 7 days for the first, 7 days between later payouts | prop.market |
| Split | 70/30; 90/10 via add-on ("+30%") | prop.market |
| Funded stage | No profit target, no time limit; same drawdown, consistency and inactivity rules; payout eligibility, split and minimum payout apply | prop.market FAQ |
| Failure | "your account is breached, and you can re-evaluate by starting a new challenge" | prop.market FAQ |

- Add-on prices are shown as percent uplifts ("+30%", "+80%", "+10%"). I read these as uplifts on the base fee. This is an inference.
- **Entity**: "PropMarket is an affiliate of Prop Account, LLC. All funding assessments are provided by Prop Account, LLC." Trader Agreement with "Prop Account LC" (sic) ([prop.market footer](https://prop.market/)). Melbo says "Prop Account, LLC (Florida) and Prop Account Cayman, LC" ([Melbo](https://melbo.io/en/blog/prediction-market-prop-firms)).
- **$10K fee**: Refract's competitor table says $119 ([Refract](https://refractfunding.com/prediction-market-prop-firm)). First-party says "starting at $59" and does not state the $10K price in what I read. Unresolved.
- **Payout method**: not disclosed ([onchainprops](https://onchainprops.xyz/blog/polymarket-prop-firms)).

#### Refract Funding: first-party read 2026-12-18 at [prediction-market-prop-firm](https://refractfunding.com/prediction-market-prop-firm) (updated 2026-12-15) and [homepage](https://refractfunding.com/)

| Size | One-time fee | Trailing drawdown | "Profit kept as buffer" (withdrawal floor) | Split |
|---|---|---|---|---|
| $5,000 | $49 | $250 (5%) | $400 (8%) | 90% |
| $10,000 | $89 | $500 (5%) | $800 (8%) | 90% |
| $20,000 | $169 | $1,000 (5%) | $1,600 (8%) | 90% |
| $50,000 | $399 | $2,500 (5%) | $4,000 (8%) | 90% |

- No evaluation, no profit target, no minimum trading days, no time limit, no expiry, no daily loss limit ([prediction-market-prop-firm](https://refractfunding.com/prediction-market-prop-firm)).
- "The one rule that matters: stay above your 5% trailing drawdown" ([same](https://refractfunding.com/prediction-market-prop-firm)).
- Funded instantly on payment ("Live the moment you pay") ([same](https://refractfunding.com/prediction-market-prop-firm)).
- Venue: "Kalshi and Polymarket in one account," including "crypto perpetuals and multi-leg combos" ([homepage](https://refractfunding.com/)).
- **Refund**: first-party links to "Refund terms" (/terms#purchases-and-refunds), not fetched. FundedFast says the fee is not refunded ([FundedFast](https://fundedfast.com/prediction-market-prop-firms/polymarket)).
- Adults 18+; "additional age or location restrictions may apply" ([homepage](https://refractfunding.com/)).

#### FundMyPrediction (FMP): first-party read 2026-12-18 at [homepage](https://fundmyprediction.com/). FAQ and Rules were not captured.

| Item | First-party value |
|---|---|
| Challenges | "from $49"; bankrolls $5K to $150K; "$85" for the "$10K Punter" |
| Profit target | +10% |
| Daily loss | 2% (3% with "Breathing Room," +20%) |
| Trailing drawdown | 3% |
| Minimum trading days | 3 (0 with "Fast Pass," +15%) |
| Price band | 5¢–95¢ |
| Payout consistency cap | 40% |
| Split | 80% standard; 90% with "90% Profit Split" add-on (+30%) |
| Retry | "Free Retry" add-on (+40%): fail once, restart once |
| Funded | "fresh $10K balance, no profit target, risk rules stay on" |

Third-party: fees run $49–$665, $5K–$150K ([onchainprops](https://onchainprops.xyz/blog/polymarket-prop-firms)). Payout minimum $10; decisions "within 24 hours"; one-time KYC; payout method not disclosed (same source).

#### PolyFundr: first-party search excerpt of [polyfundr.com](https://polyfundr.com/) (direct fetch returned HTTP 429, including /faq). Read 2026-12-18.

| Plan | Fee (list) | Profit target (equity, open positions included) | Daily loss (from 00:00 UTC equity) | Total drawdown (from all-time peak) | Consistency | Time |
|---|---|---|---|---|---|---|
| Bronze $5K | $49 (lowest, third-party) | $1,500 (30%) | 10% → $500 at start | 20% → $1,000 initial allowance | Best day ≤30% of winning-day profit | No time limit |
| Silver $10K | not captured | $3,000 (30%) | 10% | 20% | ≤30% | No time limit |
| Gold $25K | not captured | $7,500 (30%) | 10% | 20% | ≤30% | No time limit |
| Diamond $50K | up to $500 (third-party) | $15,000 (30%) | 10% → $5,000 at start | 20% → $10,000 initial allowance | ≤30% | No time limit |

- Activity: at least one trade every 14 days (first-party excerpt). Split: 80%, with a 90% upgrade (excerpt).
- Consistency breach **delays** passing; it does not fail the account ("Exceeding this delays passing; it does not fail the account") (excerpt).
- Third-party: 5% max risk per trade; first payout unlocks at 2% profit; 7-day cooldown; cap ladder starts at 5% of the account and tops out at $5,000 per payout; USDC on Polygon; "No KYC" ([onchainprops](https://onchainprops.xyz/blog/polymarket-prop-firms)). The first-party excerpt also says "no KYC."
- Conflict: propfirmreviews says the first payout needs "a second 30% before payout" ([propfirmreviews](https://propfirmreviews.net/prop-firms/prediction/)), which contradicts the 2%-profit gate above.

#### Lux Trading Firm: first-party search excerpt of [luxtradingfirm.com/prediction-markets-funded-accounts](https://luxtradingfirm.com/prediction-markets-funded-accounts/). Read 2026-12-18.

| Size (USD; GBP and EUR also offered) | Fee | Profit target (closed positions only) | Trailing max loss (4%, from highest **closed** balance) | Max risk per trade (1%) | Max earn per contract (2%) | Time limit |
|---|---|---|---|---|---|---|
| $5,000 | $45 | $500 (10%) | $200 | $50 | $100 | No time limit |
| $10,000 | $85 | $1,000 (10%) | $400 | $100 | $200 | No time limit |

- "Max 1 Trade per Prediction Question" in both evaluation and funded stage (first-party table).
- Third-party: fees up to £350 for £50K; refunded when the trader passes ([Refract](https://refractfunding.com/prediction-market-prop-firm)). Not captured first-party.
- Entities: Lux Trading Firm Ltd, London (company 13160991) and Lux Trading Firm ME L.L.C-FZ, Dubai. "Not a broker, and does not accept deposits."

#### RZR Funded Predictions: first-party excerpts of [rzrfunded.com/prediction-markets](https://rzrfunded.com/prediction-markets/) and help article (modified 2026-11-16). Read 2026-12-18.

- Sizes: $1K, $5K, $10K, $25K, $50K, $100K (prediction page). Cheapest: $18 for $1K (third-party: [Refract](https://refractfunding.com/prediction-market-prop-firm), [propfirmreviews](https://propfirmreviews.net/prop-firms/prediction/)).
- Profit target: 7% within 30 days, with no open positions. Funded account: no target.
- Maximum total loss: 4% of starting balance, trailing equity high. It locks at the starting balance once equity is 4% above start. Example: high $105K → floor $100K.
- Daily drawdown: none. Max profit per trade/market: 1% of starting balance.
- Opening price band: $0.20–$0.80 (positions may be closed outside the band). Markets must resolve within 60 days.
- Time limit: 30 days to pass; no time limit on the RZR Funded Prediction account.
- Split 80% default; 90% via add-on. Reward cycle 7 days. Minimum request 2% of starting balance. First reward can be requested 7 days after the first position.
- Inactivity: one position every 30 days, otherwise a hard breach and deactivation. Commissions: "1% of notional open position" (help article).
- Add-ons: 90% split; 60-day extra time. Weekends allowed.
- Scaling: after passing, a trader may take the same balance or "scale up" to the next size with new credentials.

#### Maven Trading: third-party only (thegodfunded read 2026-12-12; Melbo 2026-10-23; Refract's table; propfirmreviews).

- Essential: $44 for $5K (Refract's table, "list price"); $80–84 for $10K (Melbo). Elite: $133–139 for $10K (Melbo).
- Target 9%; no time limit; no daily loss limit; no minimum trading days; no consistency rule; no news restriction ([thegodfunded](https://thegodfunded.com/en/firms/maven/)).
- Drawdown: Essential 3% trailing and Elite 5% static in the evaluation (thegodfunded). Other sources say 5% evaluation and 8% funded ([Melbo](https://melbo.io/en/blog/prediction-market-prop-firms), [propfirmreviews](https://propfirmreviews.net/prop-firms/prediction/)). **Conflict; not resolved.**
- Split: 70% per thegodfunded, Melbo and propfirmreviews. The product page reportedly says 80% (Refract's table). Conflict.
- Payout frequency: "as soon as there is profit to withdraw" (thegodfunded) vs "10 days" (propfirmreviews). Conflict.

#### Cashed: third-party only (PolyMart 2026-11-25; roya-trading 2026-10-26 and 2026-11-10; onchainprops).

- Model: a deposit from $5 to $1,500 is multiplied into "trading power." Standard = 115× ([PolyMart](https://polymart.app/cashed), [onchainprops](https://onchainprops.xyz/blog/polymarket-prop-firms)) or 120× ([roya](https://roya-trading.com/fr/marches-de-prediction/), dated 2026-10-13 reading). **Conflict.**
- Standard: target 10%, daily loss 3%, static drawdown 6%. Flex: target 8%, drawdown 7%, daily 4% (roya, read 2026-10-13). Instant: no challenge; multiplier 40×.
- Split 80% (Standard, Flex, Instant); Build Your Own 80/85/90%; scaling to 85% then 90%.
- Payouts: $20 USDC minimum; one per account per 24 hours; $10,000 per trader per rolling 24 hours maximum, amended 2026-10-20 ([onchainprops](https://onchainprops.xyz/blog/polymarket-prop-firms), [roya](https://roya-trading.com/fr/marches-de-prediction/)). Paid in USDC on BNB Smart Chain ([roya](https://roya-trading.com/fr/marches-de-prediction/)).
- Account covers perps and prediction markets together ([roya](https://roya-trading.com/fr/marches-de-prediction/)).
- **Unverified allegation**: roya reports an anonymous X thread (2026-11-09) claiming delayed and refused payouts. roya did not verify it, and says it has never received a payout from Cashed. roya removed Cashed from its rankings and froze its score (2026-11-10). This is reported, not confirmed.

#### Propr: third-party only (roya-trading read 2026-10-26; Melbo).

- Prediction product: waitlist. $5K–$100K accounts for $200–$1,600 (waitlist pricing, read 2026-07-25). 80% split, on-chain USDC payouts, KYC before the funded account (roya).
- Melbo: a simulated trade may be copied to the live venue (A-book) or kept in house (B-book); CryptoSlate reported about 5% copied ([Melbo](https://melbo.io/en/blog/prediction-market-prop-firms)).
- Melbo says Propr published a dedicated prediction-market rulebook with a per-position cap (not captured). OnchainProps says Propr's prediction page "now returns a 404" ([onchainprops](https://onchainprops.xyz/blog/polymarket-prop-firms)). **Conflict.**

#### Prop Hub: first-party blog excerpt (prop-hub.pro/blog/get-funded-polymarket, 2026-11-05, updated 2026-11-13).

| Size | Fee | Target (+30%) | Min equity (−20%) | Daily (−10% from start-of-UTC-day equity) | Per-outcome limit (5%) |
|---|---|---|---|---|---|
| $1K | $30 | $1,300 | $800 | −$100 | $50 |
| $10K | $125 | $13,000 | $8,000 | −$1,000 | $500 |
| $25K | $300 | $32,500 | $20,000 | −$2,500 | $1,250 |
| $50K | $500 | $65,000 | $40,000 | −$5,000 | $2,500 |

- Activity: at least one trade every 14 days. No time limit.
- Consistency: best day ≤30% of total profit on the challenge, ≤40% when funded. Consistency does not close the account; it decides when the challenge passes or a payout can be requested.
- Passing moves the account to "Passed," then a funding request, then a new funded account with a fresh balance of the same size.
- The blog says fills walk the live Polymarket order book with Polymarket's taker fee, and "the position sits on our books" (first-party claim).

#### For Traders (ForTraders) and Halcyon: third-party only.

- **For Traders** (beta prediction product, TradeInformer read 2026-03-13): contracts $0.20–$0.80; minimum 10 trades; max risk 1% per trade; max daily drawdown 5%; max drawdown 8%; target 4%; split 90%; max 2 open trades ([TradeInformer](https://tradeinformer.com/prop-weekly/for-traders-launched-the-first-prop-firm-prediction-market-how-does-it-work)). VettedBrokers describes a competition: $100K instant account, 10% max loss, 5% max risk per event, **3** open positions, three weeks ([VettedBrokers](https://vettedbrokers.net/best-prediction-market-prop-firms/)). **Conflict on open positions.** VettedBrokers says real-money withdrawals are not available in the beta.
- **Halcyon Predict** (third-party, [mypropgenius](https://mypropgenius.com/reviews/halcyon-trader-funding/), saved 2026-10-14 to 11-04): predictions $50–$400; one account per user; reward eligibility after five "Qualifying Winning Days" (≥$100 net on one prediction) and balance above $4,600; drawdown locks at $2,600; split 80/20; withdrawal limits $350 (1–5), $600 (6–10), $850 (11+); $10,000 lifetime per account; $25,000 per user. Per-prediction cap: the rules text says "2× original stake" but its example caps a $300 prediction at $300 profit (the review flags this contradiction). Venue not confirmed.

#### Other firms (third-party, propfirmreviews table, read 2026-12): listed for census only.
- **PolyFunded**: $35, $5K–$200K, 10–15% target, 6% trailing drawdown, bi-weekly payouts, split "100% then 90%" (propfirmreviews).
- **PropShopTrader**: $95 for $5K, 10% target within 30 days, 6% trailing, no daily limit, 80% or 90% add-on, payouts every 7 days (Refract's table).
- **Catalyst, L7 Select, Lenium, Dolvero, OddsFantasy, TheNews.gg**: headline numbers only (see Key Question 1).

### Conflicts between sources (cross-checked)
- **FP entry price band**: "Entry at 85¢ or less" ([Melbo](https://melbo.io/en/blog/prediction-market-prop-firms)) vs "10–90¢ entry band" ([onchainprops](https://onchainprops.xyz/blog/polymarket-prop-firms)). Not resolved: the first-party rules page for the band was not captured.
- **FP minimum trading days**: 5 (onchainprops) vs not on first-party pages read.
- **FP split**: first-party purchase says "90% profit split" on $1K and "Up to 90%" on other sizes; the homepage estimator "Assumes base 80% profit split" and "Unlock up to 90% split." The base split is therefore 80%, with 90% unlocked (homepage), or 90% outright on $1K (purchase page). Treat as unresolved.
- **FP consistency at evaluation**: purchase page 50% daily on $10K and 35% on larger sizes; Melbo says "35% best day in cycle (50% on 10K)"; a third-party FP FAQ reading is described as "contradictory" by Melbo.
- **FP funded status**: FP's disclaimer says all accounts are simulated; a 2026-07 PropFirmMap review says the firm trades on real Polymarket order books (cited by Melbo). FP's disclaimer governs as first-party.
- **Refract withdrawals**: homepage says "Withdrawals never count against your drawdown" ([homepage](https://refractfunding.com/)); third-party says each withdrawal raises the buffer ([FundedFast](https://fundedfast.com/prediction-market-prop-firms/polymarket)); first-party compare page says "Payouts you have already taken are yours to keep." The payout-rules page was not fetched.
- **Maven**: drawdown, split and payout frequency conflict between sources (see above).
- **PolyFundr first payout**: 2% profit gate (onchainprops) vs "a second 30% before payout" (propfirmreviews).
- **PolyFunded status**: live (roya, 2026-09-15 read) vs under maintenance (onchainprops, undated).
- **Cashed multiplier**: 115× vs 120×. Cashed's own rulebook was not fetched.

### Inferences
- Among the first-party reads, the drawdown types are: trailing equity-high including open positions (PropMarket; PolyFundr total DD from the all-time equity peak, with its target also counting open positions); trailing end-of-day (FP, locking at the starting balance); trailing from the highest **closed** balance (Lux); trailing equity from peak (Prop Hub, 20%, with the daily limit measured from start-of-UTC-day equity); and trailing-then-lock (RZR, locks at starting balance once equity is 4% above start). Refract's 5% trailing drawdown is also trailing from peak; its page does not say whether open positions count. Static drawdown appears only in third-party reads (Cashed Standard, Maven Elite, Halcyon).
- Daily loss limits are present at FP, PolyFundr, FMP and Prop Hub, and absent at PropMarket, Refract, RZR, Lux and Maven. Third-party Halcyon and Cashed also have daily limits.
- Evaluation targets cluster at 6% (FP), 7% (RZR), 9% (Maven), 10% (Lux, FMP, Cashed Standard), 20% (PropMarket), and 30% (PolyFundr, Prop Hub). Refract has none.

### Gaps
- FP's FAQ answers (daily reset time, share cap, Elite details, prohibited markets, bots, inactivity, extension rules) were not captured. The FP Elite tab was not captured.
- PolyFundr first-party fees beyond the lowest and highest were not captured (search excerpt only, direct fetch 429).
- FundMyPrediction FAQ and Rules not captured.
- Refract /payout-rules, /terms, /risk, /competition-rules and /app/guide not captured (app/guide is a JS shell).
- PropMarket $10K and $5K fees (first-party "starting at $59" only); Terms link (dashboardanalytix.com) not fetched.
- Maven first-party pages not fetched; GOAT not fetched.
- Lux full page not fetched (search excerpt only).
- Cashed rulebook and site not fetched.
- Propr and Prop Hub entity details not captured.

---

## Key Question 3: Position and market rules; sports and football/soccer 1X2 eligibility; in-play; banned categories

### Takeaway
No first-party page I read names football/soccer match markets or moneyline/1X2 explicitly. Several firms list sports as a permitted category (FP, PropMarket, Refract, FMP, PolyFundr, RZR, Lux). The binding constraints for a football 1X2 market are the price band, which excludes near-certain favourites, and the per-event or per-question caps. In-play trading was not addressed by any first-party page I read.

### Cited Findings

| Firm | Price band | Resolution horizon | Per-event / per-question cap | Max open positions | Sports allowed | In-play | Banned categories |
|---|---|---|---|---|---|---|---|
| **FP** | Entry "85¢ or less" (Melbo) vs "10–90¢" (onchainprops). Unresolved | Not captured | Shares per event: 100 (1K) to 7,500 (150K) ([purchase](https://fundingpredicts.com/purchase)) | 30 (third-party) | **Yes.** Disclaimer permitted categories: "sports outcomes; elections and political events; economic data; cryptocurrency-related events." Reserves right to change ([disclaimer](https://fundingpredicts.com)) | Not captured | Not captured (FAQ heading "What markets am I not allowed to trade?" not opened) |
| **PropMarket** | 20–80¢ | Must resolve within 60 days | Consistency: 10% of total profit per market; add-on 20% | Not stated | **Yes**: "Trade any market category on Polymarket and Kalshi"; FAQ lists sports | Not stated | None stated |
| **Refract** | Not captured | Not captured | "caps how many contracts and positions you may hold" (third-party) | Not captured | **Yes**: "Politics, economics, sports, crypto, weather and culture" ([homepage](https://refractfunding.com/)) | Not captured | Not captured |
| **FMP** | 5–95¢ | Not captured | Not captured | Not captured | **Yes**: "Politics, sports, crypto, finance, culture" ([homepage](https://fundmyprediction.com/)) | Not captured | Not captured |
| **PolyFundr** | Not captured | Not captured | 5% max risk per trade (third-party) | Not captured | **Yes**: "politics, sport, crypto and global events" (first-party excerpt) | Not captured | "No news bans" (first-party excerpt) |
| **Lux** | Not captured first-party; 10–90¢ (third-party, Melbo) | Not captured | 1% risk per trade; 2% max earn per contract; **max 1 trade per question** | Not captured | **Yes**: "sports, politics, economics" (first-party excerpt) | Not captured | Not captured |
| **RZR** | Opening price $0.20–$0.80; can close outside band | ≤60 days | Max profit per market/trade 1% of starting balance | Not captured | **Yes**: "crypto, politics, sports, and economics" (first-party) | Not captured | Not captured |
| **Maven** | Not stated | Not stated | Profit per question capped at 3% of starting balance; excess voided (third-party) | Not stated | Kalshi/Polymarket events; no news restriction (third-party) | Not captured | Copying trades prohibited, even between own accounts (third-party) |
| **Cashed** | Not captured | Not captured | Not captured | Not captured | Sports listed ([PolyMart](https://polymart.app/cashed)) | Not captured | Not captured |
| **Prop Hub** | Profit counts only for closed positions bought at 10–90¢ | Not captured | Per-outcome ≤5% of starting balance summed over buys | Not captured | Not captured | Not captured | Not captured |
| **For Traders** (beta) | $0.20–$0.80 | Not captured | 5% max risk per event | 2 (TradeInformer) or 3 (VettedBrokers) | Politics and sports (VettedBrokers) | Not captured | Not captured |
| **Halcyon Predict** | Not captured | Not captured | $50–$400 per prediction; one account per user | Not captured | "sports and commodities" (third-party) | Not captured | Not captured |

### Inferences (football/soccer 1X2 specific)
- **PropMarket and RZR and For Traders** cap entries at 80¢. A 1X2 favourite priced above 80¢ cannot be entered. Lux and Prop Hub's corridors top out at 90¢. FMP's band extends to 95¢.
- **FP**: if the 85¢ reading is right, favourites priced above 85¢ are excluded. The 10–90¢ reading would allow them up to 90¢. The conflict matters directly for this use case.
- Draws (the third 1X2 outcome) are not addressed in any firm's first-party text I read.
- Whether in-play trading is permitted is not stated by any first-party page I read. For a live-match strategy, this is the single most important unresolved question.

### Gaps
- Football/soccer and moneyline/1X2 are not named by any first-party page I read.
- In-play rules: not captured for any firm.
- Banned categories: not captured for FP, Refract, FMP, RZR (beyond the permitted list), Cashed.
- FP's share cap is per event, and the event definition (whether a single match's 1X2 markets count as one event) is not stated.

---

## Key Question 4: Funded stage — split, payout cadence, first-payout gates, caps, buffers, closure, real vs simulated, activation fees, scaling

### Takeaway
Every firm in this set describes its funded account as simulated, with payouts from the firm's own money. Split ranges from 70% to 90%. Payout cadence ranges from daily (Refract, Cashed) to 10–14 days (Lux, Maven third-party). Caps and buffers vary most: FP has a $100K lifetime cap, Lux has per-cycle profit caps (35%, 45%, then 50%), Refract has a profit buffer per withdrawal, and Prop Hub has payout caps of $1K, $2K and $5K.

### Cited Findings

| Firm | Simulated or real capital (per firm) | Split | Payout cadence | First-payout gate | Caps / buffers | Closure rules | KYC | Activation / scaling |
|---|---|---|---|---|---|---|---|---|
| **FP** | Simulated: "No program … involves the deposit, use, or risk of real capital" ([disclaimer](https://fundingpredicts.com)). Payouts are real money from the firm ([terms §8](https://fundingpredicts.com/terms)) | 80% base, up to 90% (homepage). 90% on $1K (purchase page) | Weekly (every 7 days) | 5 trading days in each 7-day cycle (third-party, FundedFast); 7-day wait (third-party) | **$100,000 lifetime cap per trader** (first-party). Elite: no lifetime cap, per-request cap (third-party) | Funded: 7-day inactivity rule (FAQ heading; answer not captured). Trailing EOD drawdown locks at starting balance | Sumsub ID and liveness check before any payout ([terms §8](https://fundingpredicts.com/terms)); audit right | None stated. Scaling not captured |
| **PropMarket** | Funded model "not clearly disclosed" (Melbo). First-party: funded stage uses the same risk rules | 70/30; 90/10 add-on | First withdrawal 7 days after funding; then every 7 days | 7-day wait; 2% minimum payout | Not stated | Breach = new challenge. Inactivity 30 days | Not captured | Not stated |
| **Refract** | Simulated: "All trading, balances, positions, and fills … including in the simulator and funded accounts, are simulated" ([homepage](https://refractfunding.com/)) | 90% | Daily; "a day after the previous request" (third-party). First-party: "Request a payout every day" | "First payout request on day one" (first-party homepage) | **Profit buffer**: $400/$800/$1,600/$4,000 kept on withdrawals; each withdrawal raises the buffer (third-party) | Trailing drawdown $250/$500/$1,000/$2,500 | Identity reviewed per withdrawal (first-party: "reviewed against … eligibility, identity, and fair play") | $49–$399 one-time. Scaling not captured |
| **FMP** | Simulated: "All challenge and funded accounts operate with virtual capital" ([footer](https://fundmyprediction.com/)) | 80%; 90% add-on | Not captured | Not captured | "Payout consistency cap 40%" (first-party). Minimum $10 (third-party) | Trailing 3%; daily 2% | One-time KYC (third-party) | Not captured |
| **PolyFundr** | "Simulated trading. Real USDC payouts" (first-party excerpt) | 80%; 90% upgrade | 7-day cooldown (third-party) | 2% profit (onchainprops) vs 30% (propfirmreviews). Conflict | Cap ladder 5% of account, top $5,000 per payout (third-party) | Total DD from all-time peak; daily from 00:00 UTC | "No KYC" (first-party excerpt) | Not captured |
| **Lux** | First-party: funded stage described as "real rewards." Melbo: "marketed as real money" without explaining mechanics | 70% (first two payouts), then 80% | Every 10 days | First payout 10 days after funded creation | Cap on eligible profit: 35% of initial balance (70% split), then 45% (70%), then 50% (80%). Profit above cap voided. Max $50K total across all accounts per identity | 4% trailing from highest closed balance. All positions closed at payout request | Not captured | Fee refunded on pass (third-party) |
| **RZR** | Not captured (first-party says "RZR Funded Prediction account") | 80%; 90% add-on | Reward cycle 7 days | First reward 7 days after first position | Minimum request 2% of starting balance. Locks max loss at starting balance after first withdrawal (example: $50K account, $3K profit, $2K withdrawal → balance $51K, floor $50K) | 4% trailing max loss; inactivity 30 days | Not captured | Scale-up to next size with new credentials |
| **Maven** | Simulated both stages (Melbo; thegodfunded: "Everything is simulated") | 70% | "As soon as there is profit" (thegodfunded) vs 10 days (propfirmreviews). Conflict | Not captured | Profit per question capped at 3% of starting balance | Inactivity rule applies | Verification required before reward (thegodfunded) | Not captured |
| **Cashed** | Simulated (per PolyMart and roya) | 80% (Standard, Flex, Instant); 80/85/90% Build Your Own | 24 hours (one per account) | $20 USDC minimum | **$10,000 per trader per rolling 24 hours** (amended 2026-10-20) | Not captured | No official ID, selfie or liveness check to trade, activate a funded account, or request an Instant payout (roya's read of rulebook §117, 2026-10-13) | Scaling to 85% then 90% |
| **Prop Hub** | Funds "sit on our books" (first-party blog) | 90% of qualifying profit, paid as half the share per payout | ≥7 days apart | Not captured | Payout caps: $1,000 (1st), $2,000 (2nd), $5,000 (3rd) | Total DD −20% from peak; daily −10% from start-of-UTC-day equity. Passed → funding request → fresh balance | **Didit** ID and face check; approval 180 days (first-party) | Not captured |
| **For Traders** (beta) | Prediction account does not pay out in the beta (VettedBrokers, TradeInformer) | Not applicable | Not applicable | Not applicable | Not applicable | Not applicable | Not applicable | Winners of competition get conventional ForTraders challenges |
| **Halcyon Predict** (third-party) | Simulated | 80/20 | Withdrawal limits $350 (1–5), $600 (6–10), $850 (11+) | 5 Qualifying Winning Days; balance above $4,600 | $10,000 lifetime per account; $25,000 per user | Drawdown locks at $2,600 | Not captured | Not captured |

Notes:
- **Real vs simulated**: every firm whose page I read says the trading is simulated. Several describe payouts as coming from the firm: FP (real money, [terms §8](https://fundingpredicts.com/terms) and Melbo), Refract (USDC to the trader's wallet), Cashed (USDC on BNB Smart Chain), Prop Hub (paid from the company wallet), Maven ("cash reward"). Lux and PolyFundr use "real" wording about the funded stage or payouts without describing the mechanics. Treat "real funded capital" as **not confirmed** for every firm.
- **Activation fees**: none found in first-party reads for any firm. Refract, FP and PropMarket state a one-time fee with "no activation fee" (PropMarket) or a single payment.
- **Fee refunds**: FP refunds only unactivated challenges within 48 hours. Lux fee refunded on pass (third-party).

### Gaps
- FP funded-account FAQ (profits above cap, drawdown on payout, minimum days, payout processing times) not captured.
- Refract /payout-rules not captured. The rule that the buffer rises with each withdrawal is third-party only.
- KYC requirements not captured for PropMarket, Refract, FMP, PolyFundr (first-party says none), Lux, RZR, Maven (third-party: verification).
- Scaling not captured for FP, Refract, PropMarket, FMP, Prop Hub.

---

## Key Question 5: Prohibited strategies (hedging, arbitrage, latency, copy trading, bots/API, news, gambling-like behaviour, max risk per trade)

### Takeaway
FP has the only full first-party prohibited-practices list in this set (terms §6 and the disclaimer). It bans latency and feed exploitation, cross-account coordination, hedging across FP accounts, unapproved bots, and sizing "inconsistent with realistic trading norms." Other firms publish fewer prohibitions on their front pages. Maven bans copy trading. PolyFundr says there are no news bans. Most other items are not captured.

### Cited Findings

**Funding Predicts (first-party, [terms §6](https://fundingpredicts.com/terms) and [disclaimer](https://fundingpredicts.com)):**
- Prohibited, with forfeiture of profits: exploiting platform latency, data feeds or pricing errors; coordinating trades across multiple accounts or with other traders; using automated trading bots, scripts or HFT algorithms "without prior written approval"; **hedging positions across separate FP accounts**; reverse engineering, scraping or interfering with infrastructure; market manipulation; sharing credentials.
- Disclaimer adds: monitoring for "latency-based exploitation, position sizing inconsistent with realistic trading norms, and circumvention of platform risk parameters." FP may void simulated gains, disqualify results and permanently bar a participant, "All such actions are final and not subject to appeal."
- FAQ headings (answers not captured): "Are excessive risk-taking and gambling prohibited?"; "Is trading with bots or automated tools allowed?"; "Can I use trading alerts or signal services?"

**Maven (third-party, [thegodfunded](https://thegodfunded.com/en/firms/maven/)):** copying trades is not allowed, "even between your own accounts."

**PolyFundr (first-party excerpt):** "No news bans."

**Lux (first-party):** max one trade per prediction question. 1% risk per trade. Third-party: Lux may void trades at erroneous prices even days after settlement ([Melbo](https://melbo.io/en/blog/prediction-market-prop-firms)).

**RZR (first-party):** max profit per market 1%; weekends allowed; inactivity hard breach at 30 days.

**Prop Hub (first-party):** per-outcome ≤5% summed over buys; ≥1 trade every 14 days.

**Refract (first-party):** withdrawals reviewed for "fair play." Specific prohibitions not captured.

**PropMarket, FMP, Cashed, Propr, For Traders, Halcyon:** no prohibited-strategy list captured.

### Gaps
- Hedging within one firm, across firms, and within the same account: only FP addresses it (cross-account). Same-account hedging is unknown for all firms.
- Arbitrage: not addressed by any firm I read.
- Copy trading (other than Maven's ban): not captured.
- Automation: only FP addresses it (unapproved bots banned; a written-approval route exists).
- Max risk per trade: stated by Lux (1%), RZR (1% profit per market), Prop Hub (5% per outcome), For Traders (1%), Maven (3% profit per question). No firm states a stake limit on FP.
- Gambling wording: FP FAQ heading only. Not opened.
- Terms and conditions for PropMarket (dashboardanalytix.com link) were not fetched.

---

## Key Question 6: Published pass rates, number of traders funded, payouts totals

### Takeaway
No first-party pass rate or verified payout total was found for any firm in this set. FP, PropMarket and others publish community or marketing counts that I could not verify. Third-party sources cite payout totals that refer to another firm (MyFundedFutures) or to an unverified counter.

### Cited Findings

- **FP (first-party homepage)**: "Join 12,400+ traders" (claim, unverified). Footnote: "Daily active users," "Markets updated daily," "Daily volume" refer to Polymarket and "not FundingPredicts.com." The payout notification ("$5,283.29 payout sent") is illustrative marketing copy. The $180M+ paid out and 114,000+ payouts are MyFundedFutures' figures, which the homepage presents as its backer's record ([homepage](https://fundingpredicts.com/)).
- **FP reputation (in passing)**: Trustpilot 4.8 from 75 reviews as of 2026-10-23 per Melbo; the homepage's 4.9 from 18,000+ reviews refers to MyFundedFutures.
- **PropMarket (first-party)**: "Join 2,000+ prediction market traders" (Discord). Testimonials are not data.
- **FMP (first-party)**: "Most participants will not achieve a funded account" (disclaimer). No pass rate published.
- **Refract (first-party)**: homepage mentions "transparency statistics and payout proof" that "may be inaccurate or out of date." No figures captured.
- **Cashed (third-party)**: "over $384,000 paid out to traders by late November" citing the firm's public counter ([PolyMart](https://polymart.app/cashed)). roya has not verified any Cashed payout.
- **Simulation (third-party, not firm data)**: Melbo's Monte Carlo on 8,266 resolved markets. Under Funding Predicts' Standard 10K rules (as modelled by Melbo), 2% positions on 75–85¢ favourites passed 7.0% of runs. Melbo's note: this shows how rules behave, not a recommendation ([Melbo](https://melbo.io/en/blog/prediction-market-prop-firms)).

### Gaps
- No first-party pass rate for any firm.
- No verified count of funded traders or payouts for any firm.
- Refund and payout records were not verified by any independent source.

---

## Cross-cutting notes for the report writer

1. **Rule-change log**: FP terms updated 2026-06-19; FP T&C PDF effective 2026-05-21; FP disclaimer effective 2026-07-01; Maven terms v2026.3 effective 2026-11-05; Cashed payout limits amended 2026-10-20; PolyFundr figures updated July 2026; Refract prediction page updated 2026-12-15; RZR help article modified 2026-11-16; Prop Hub blog updated 2026-11-13.
2. **Status flags**: Propr (waitlist), PolyFunded (conflicting), FundedPoly (winding down), FundMyPrediction (conflicting), Cashed (removed from roya's rankings on an unverified allegation), For Traders (beta competition only).
3. **Eligibility (out of scope, one line each)**: FP sanctioned-country list and VPN ban; Refract 18+ and region-dependent availability; RZR not open to US residents (third-party); FMP "works worldwide."
4. **Sources most worth re-reading before any decision**: FP /faq answers, FP Elite tab, Refract /payout-rules, PropMarket Terms, PolyFundr /faq (once rate limit clears), FMP /faq, Maven first-party pages, Lux full page, Cashed rulebook.
