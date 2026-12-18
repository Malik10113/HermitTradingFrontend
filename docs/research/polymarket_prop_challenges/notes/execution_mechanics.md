# Polymarket-Priced Prop Firms: Execution, Fill, Fee and Mark Mechanics (as of 18 December 2026)

Scope: how each Polymarket-priced prop firm simulates fills, fees, price feeds, marking, settlement and selling, compared with real Polymarket CLOB mechanics. Headline rules (targets, drawdown sizes, splits) are out of scope and only appear where they change mechanics.

Source labels: **(1P)** = firm's own page or Polymarket's own documentation. **(3P)** = third-party review, aggregator or news. Pages marked "search excerpt" were not fetched in full; their text came from search results. Read dates are 18 Dec 2026 unless stated.

Firms covered: Funding Predicts (FP), PropMarket (prop.market), RZR Funded (formerly Hantec Trader), Maven (Match-Trader module), Refract Funding, PolyFundr, Lux Prediction Markets (not found), plus Catalyst (3P only) and PaperMarket (a paper-trading tool, not a prop firm; cited only as a reference for how a simulator can value positions).

Headline finding: **only Funding Predicts and PropMarket publish substantive mechanics** (FP far more) (fees, order types, daily-reset timing, equity-based limits). No firm publishes its fill-price rule, its marking price for open positions, its handling of erroneous or postponed-match prices, or its latency. Every such question below is marked "not disclosed" unless a source says otherwise.

---

## 1. Fill price: best bid/ask, mid, last trade, or walked book?

### Takeaway
No reviewed firm discloses a fill-price rule. FP states its environment is non-executing, does not model slippage or latency, and prices "track live Polymarket markets"; it says limit orders that cross the spread fill as takers, which implies a book-aware match, but it does not say whether fills use best ask, mid or a walked book.

### Cited Findings
- **Funding Predicts (1P):** all accounts "operate exclusively within a simulated, non-executing environment"; "no order of yours reaches" Polymarket; "simulated pricing and settlement ... are modeled by reference to publicly available data from Polymarket" — [FP Disclaimer](https://fundingpredicts.com/disclaimer) (1P, read 18 Dec 2026).
- **Funding Predicts (1P):** the environment "does not involve the entry of orders or execution of actual trades in any live market, and do[es] not expose participants to true market conditions such as slippage, execution latency, capital constraints" — [FP Disclaimer](https://fundingpredicts.com/disclaimer) (1P).
- **Funding Predicts (1P):** "Limit orders that rest on the order book are makers ... A limit order that crosses the spread and fills immediately counts as a taker" — [FP FAQ, "What fees am I charged"](https://fundingpredicts.com/faq) (1P, read 18 Dec 2026, answers taken from the page's JSON-LD).
- **Funding Predicts (1P):** "Pricing tracks live Polymarket markets in real time" — [FP FAQ, "Is Funding Predicts legit?"](https://fundingpredicts.com/faq) (1P).
- **Funding Predicts (3P):** one review says "the prices you trade against come from the same live order books every real Polymarket participant sees" — [Vetted Prop Firms FP review](https://vettedpropfirms.com/funding-predicts-review/) (3P, search excerpt). Melbo reports that a July 2026 PropFirmMap review said the firm "trades on real Polymarket order books" — [Melbo](https://melbo.io/en/blog/prediction-market-prop-firms) (3P). These conflict with FP's own Disclaimer ("non-executing"). Treat as unverified; the firm's own text governs.
- **PropMarket (1P, search excerpt of prop.market):** "trade a simulated account priced from live Polymarket or Kalshi markets" — [prop.market](https://www.prop.market/) (1P, search excerpt, not fetched in full). Fill rule not stated.
- **RZR Funded (3P, quoting terms):** the terms, as reported, state that all positions are simulated and priced against "Polymarket or another third party selected by the company"; the firm does not submit customer orders to the reference platform — [FinanceMagnates on RZR](https://www.financemagnates.com/forex/rzr-funded-adds-prediction-market-challenges-after-hantec-trader-rebrand/) (3P, read via search excerpt, 16 Nov 2026 launch). The reference platform is therefore not fixed to Polymarket.
- **Refract Funding (3P):** a search summary of reviews reports that Refract says it does not place orders on Polymarket — [FundedFast Refract profile](https://fundedfast.com/firms/refract-funding) (3P, search excerpt; not fetched).
- **Maven (3P):** simulated at both stages; a Match-Trader prediction-markets module was added, "Kalshi or Polymarket (Match-Trade feed)" — [Melbo comparison, 23 Oct 2026](https://melbo.io/en/blog/prediction-market-prop-firms) (3P); [Tradeinformer on Maven](https://tradeinformer.com/tech-news/prop-firm-maven-chooses-match-trader-for-its-prediction-markets-expansion) (3P, search excerpt).
- **All four firms compared (3P):** "None of the four firms says publicly whether it values open positions at the midpoint, the bid or the last trade" — [Melbo](https://melbo.io/en/blog/prediction-market-prop-firms) (3P). Melbo's own simulation assumed "half a cent of spread plus taker fees" — this is Melbo's assumption, not firm data.
- **Polymarket's own docs (1P):** "'Market orders' are simply limit orders with a price set to execute immediately against the best available resting orders" — [Order Lifecycle](https://docs.polymarket.com/concepts/order-lifecycle) (1P).

### Inferences
- FP's model is at least partly book-aware: it distinguishes resting (maker) from crossing (taker) limit orders, which only makes sense if it matches against some book. Whether that book is the live Polymarket CLOB snapshot, a synthetic book, or a best-price feed is **not disclosed**.
- A zero-edge trader should bracket FP fills between (a) best-ask/bid plus taker fee and (b) mid. The FP Disclaimer's statement that slippage is not modeled suggests (a) without depth walk, but this is an inference from absence.
- PropMarket and RZR, which describe their price as "from" or "priced against" a venue, give even less detail than FP.

### Gaps
- Fill price rule (best bid/ask, mid, last, walked book) for every firm: **not disclosed**.
- Whether depth or slippage is simulated beyond the Disclaimer's "not modeled" language: **not disclosed**.
- Refract, PolyFundr, Lux, Maven's Match-Trader fill model: **not disclosed / not found**. PolyFundr's firm rulebook was not located; third-party listings disagree on its rules ([Product Hunt, PolyFundr](https://www.producthunt.com/@polyfundr), 3P).
- Lux Prediction Markets: a search returned nothing about the product; Melbo lists it as "Not named" for price source (3P). Not verified.

---

## 2. Order types, partial fills, limit-order fill rule, depth caps

### Takeaway
FP supports market and limit orders with a taker/maker split, and caps size per event and open positions. Partial-fill behaviour and the rule for when a simulated limit order fills (touch vs cross) are **not disclosed** by any firm. Real Polymarket is all limit orders with FAK/FOK market orders and partial fills.

### Cited Findings
- **FP (1P):** "Market orders are always takers and pay a fee"; a limit order that rests is a maker; a limit order that crosses fills as a taker — [FP FAQ](https://fundingpredicts.com/faq) (1P).
- **FP (1P):** max shares per event (Standard): 750 (10K), 1,250 (25K), 2,500 (50K), 5,000 (100K), 7,500 (150K); up to 30 open positions across the account. Elite uses a dollar-risk cap, so its share cap varies with price, and "tapers toward the extremes" — [FP FAQ](https://fundingpredicts.com/faq) (1P).
- **FP (1P):** "You may only trade events priced at or below 0.85. Any market priced above 0.85 is prohibited" — [FP FAQ](https://fundingpredicts.com/faq) (1P).
- **FP (1P):** "A trading day counts when at least one order fills during that New York calendar day" — [FP FAQ](https://fundingpredicts.com/faq) (1P). Confirms fills exist but not how.
- **FP (3P):** review states "Trading from interface: Yes ... on Polymarket's live order book"; no API or SDK live; rule-based orders allowed, outside bots prohibited — [Predictionist](https://predictionist.com/tool/funding-predicts/) (3P).
- **PropMarket (1P, search excerpt):** price band 20–80¢; markets must resolve within 60 days; no order-type or fill rules stated — [prop.market](https://www.prop.market/) (1P, search excerpt).
- **Polymarket (1P):** order types GTC, GTD, FOK, FAK; post-only orders are rejected if they would cross; "if a partial fill leaves less than 0.01 shares open, the exchange cancels only that remainder" — [Place Orders](https://docs.polymarket.com/trading/place-orders) (1P); [Order Lifecycle](https://docs.polymarket.com/concepts/order-lifecycle) (1P).
- **Polymarket (1P):** "A market order never rests on the book: any amount that cannot fill is canceled" — [Place Orders](https://docs.polymarket.com/trading/place-orders) (1P).

### Inferences
- Because FP lets a limit order rest and later "fill" as a maker, the simulator must decide when a resting simulated order is hit. This is the single most important unknown for a passive strategy. It is **not disclosed**.
- The 750-share and 30-position caps are the only practical depth limits FP states; they do not depend on market liquidity.

### Gaps
- Partial fills in simulation: **not disclosed** for all firms.
- Limit-fill trigger (touch vs cross-through): **not disclosed** for all firms.
- Whether FP's simulated resting orders receive queue position: **not disclosed**.

---

## 3. Fees: simulated taker fees, commission, spread markup

### Takeaway
FP states it replicates Polymarket taker fees (taker-only, formula fee = shares × rate × p × (1−p)) and pays a 30% maker rebate on resting fills. Its published category rates match Polymarket's July 2026 table but not the current (Nov 2026) schedule for crypto and politics; its sports peak-fee figure is internally inconsistent with its own formula. PropMarket, RZR, Refract and Maven disclose no trading fee, but also do not say whether they apply none. Polymarket's current taker schedule, sports included, is documented below.

### Cited Findings

**Real Polymarket (for comparison):**
- Formula and taker-only rule: "fee = C × feeRate × p × (1 - p)"; "Makers are never charged fees. Only takers pay fees." Sports, including NFL and college football: taker 0.05, maker 0. Finance 0.05; Tech 0.05; Politics elections 0.05; Politics excluding elections and geopolitics 0.01; Economics 0.01; Culture 0.01; Weather 0.01; Mentions 0.01; Other/General 0.05; Crypto BTC 5/15-min 0.05, all other crypto 0.01; Geopolitics 0; Combos 0.05 — [Polymarket Fees](https://docs.polymarket.com/trading/fees) (1P, read 18 Dec 2026).
- Sports fee at 50¢ per 100 shares: $1.25; at 30¢ or 70¢: $1.05; at 10¢ or 90¢: $0.45 — [Polymarket Fees, Sports tab](https://docs.polymarket.com/trading/fees) (1P).
- Fee rounding: 5 decimal places; minimum 0.00001 USDC — [Polymarket Fees](https://docs.polymarket.com/trading/fees) (1P).
- Fees are "applied at match time" and "Taker fees are calculated in USDC" — [Polymarket Fees](https://docs.polymarket.com/trading/fees) (1P). [Start Polymarket fee calculator](https://startpolymarket.com/tools/fee-calculator/) (3P) states that selling before the end as a taker pays the fee a second time, and holding to resolution pays it once.
- Rates effective date: third-party sources say the current category table took effect 20 Nov 2026 — [Start Polymarket fee calculator](https://startpolymarket.com/tools/fee-calculator/) (3P, "Rates effective November 20, 2026"); [youngidiot fee summary](https://youngidiot.xyz/fees/polymarket) (3P, says it checked the changelog on 9 Dec 2026). The docs page itself does not state an effective date. A July 2026 help-centre table lists different rates (Crypto 0.07; Finance 0.04; Politics 0.04; Economics 0.05; Mentions 0.04; Tech 0.04; Sports 0.05) — [Polymarket Help Center, Trading Fees](https://help.polymarket.com/en/articles/13364478-trading-fees) (1P, dated 10 Jul 2026).
- Maker rebate for sports: "Sports fees v3 ... 0 – 1.25% ... 0 – 1.06% after rebate", which implies a 15% rebate on the taker fee — [Polymarket fees page](https://polymarket.com/fees) (1P, search excerpt). The July help-centre table lists the sports maker rebate as 15% — [Polymarket Help Center](https://help.polymarket.com/en/articles/13364478-trading-fees) (1P). Third-party changelog summary: maker rebates are "by volume tier, 0% to 15%" — [youngidiot](https://youngidiot.xyz/fees/polymarket) (3P).

**Funding Predicts (1P, all from [FP FAQ](https://fundingpredicts.com/faq), read 18 Dec 2026):**
- "we replicate Polymarket's trading fees in our simulated environment. Only takers pay a fee." Formula: "fee = shares × feeRate × price × (1 - price)".
- FP category table: Crypto 0.07; Economics/Culture/Weather/Other 0.05; Finance/Politics/Mentions/Tech 0.04; Sports 0.05; Geopolitics 0.
- FP peak-fee column at 50¢: Crypto 1.75%, Economics/Culture/Weather/Other 1.25%, Finance/Politics/Mentions/Tech 1.00%, **Sports 0.75%**. Its own worked example is 1,000 sports shares at 50¢ = $12.50, which equals 0.05 × 0.5 × 0.5 × 1,000. On the same basis, the Economics row (rate 0.05) shows 1.25%. **The Sports 0.75% figure is inconsistent with the formula and with its own example**; the formula gives 1.25% of payout at 50¢, or 2.5% of the $0.50 stake.
- "Maker rebate: when a limit order you placed rests on the book and then fills, you earn a maker rebate of 30% of the taker fee an equivalent taker would have paid on that fill, credited to your balance instantly."
- "Fees are charged in shares on buy orders and in cash on sell orders, rounded to 5 decimal places."
- Category rates for crypto (0.07), finance/politics (0.04) differ from the current Polymarket docs (crypto 0.01 except BTC 5/15m; politics excluding elections 0.01; finance 0.05). FP's rates match the 10 Jul 2026 help-centre table, not the 2026-12-18 docs table. Sports (0.05) matches both.
- **Third-party corroboration:** [PropFirmMap FP review](https://propfirmmap.com/firms/fundingpredicts) (3P) reports "Trading fees replicate Polymarket taker fees ... makers earn a 30% maker rebate."

**Other firms:**
- PropMarket (1P, search excerpt): "No hidden fees, no surprise deductions" (about payouts); no trading-fee statement found — [prop.market](https://www.prop.market/) (1P, search excerpt).
- Refract, RZR, Maven, PolyFundr: no simulated trading-fee rules located. RZR and Refract list challenge or account fees only (3P: [FundedFast](https://fundedfast.com/firms/refract-funding), [FinanceMagnates](https://www.financemagnates.com/forex/rzr-funded-adds-prediction-market-challenges-after-hantec-trader-rebrand/)).

### Inferences
- **FP's maker rebate is larger than Polymarket's sports maker rebate.** The firm says 30% of the equivalent taker fee; Polymarket's sports rebate is 15% of taker fees (from the Polymarket fees page and help centre), and the changelog summary says tiered rebates run 0–15%. On a sports fill at 50¢, the FP simulated rebate would be 0.375¢ per share, versus about 0.19¢ on Polymarket. A passive strategy is therefore treated more favourably in FP's model than on the venue, **if** its resting orders fill as the firm describes. This is a difference to test, not a confirmed exploit; FP's rules ban "latency-based exploitation" and automated trading.
- For a taker at 50¢ on sports, the fee is 1.25¢ per share. Under FP's own table the sports peak should therefore be 1.25% of payout, not 0.75%. If the simulator applies the table, it understates sports fees by about 40%. Check the fee on FP's trade confirmations.
- The sell-side fee is charged in cash in FP's model, so an early exit pays the fee again, as on Polymarket.

### Gaps
- Whether FP's simulator applies its FAQ table or the current Polymarket table: **not disclosed**.
- Whether FP's taker fee is charged in shares on buys (reducing received shares) as stated, or in cash: the FAQ says shares; **not verified against a trade record**.
- Spread markup or commission beyond the fee: **not disclosed** by any firm.
- PropMarket, RZR, Refract, Maven, PolyFundr trading-fee treatment: **not disclosed**.

---

## 4. Price feed, latency, suspensions, erroneous prices

### Takeaway
No firm publishes feed type (websocket vs polling), latency, or what happens during goals or halts. FP's terms prohibit "exploiting platform latency, data feeds, or pricing errors" and reserve a right to void simulated gains, but do not state a repricing or cancellation rule for erroneous prices. Real Polymarket has a per-market matching delay for live sports and cancels the market's open orders when a clarification is posted.

### Cited Findings
- **FP (1P):** "Exploiting platform latency, data feeds, or pricing errors" is listed as a prohibited practice that "may result in account termination and forfeiture of all profits" — [FP Terms §6](https://fundingpredicts.com/terms) (1P, read 18 Dec 2026).
- **FP (1P):** monitoring includes "inhuman reaction times, highly regular trade timing, identical repeated order behavior" — [FP FAQ, "How do you detect automated trading?"](https://fundingpredicts.com/faq) (1P).
- **FP (1P):** FP "reserves the right, at its sole discretion, to void simulated gains, disqualify results, suspend or terminate access ... All such actions are final and not subject to appeal" — [FP Disclaimer](https://fundingpredicts.com/disclaimer) (1P).
- **Polymarket (1P):** "Live sports markets can also specify a delay in seconds. ... For a delay of one second or more, the exchange acknowledges the order as pending." "You cannot cancel or replace an order during the hold. When the delay ends, the exchange rechecks the order. If the market, balance, allowance, or risk checks fail, the order is rejected." — [Order Lifecycle](https://docs.polymarket.com/concepts/order-lifecycle) (1P).
- **Polymarket (1P):** market field `secondsDelay`: "Delay, in seconds, before a newly placed marketable order can match." — [Market Details, Market Timing](https://docs.polymarket.com/market-data/market-details) (1P).
- **Polymarket (1P):** `acceptingOrders` is "Order book is open for new limit and market orders"; `closed` means "no further trading is possible" — [Market Details, Market Status](https://docs.polymarket.com/market-data/market-details) (1P). No intra-match halt flag other than these is documented.
- **Polymarket (1P):** when a clarification is posted with `clearBook: true`, "Open orders were cleared" — [Market Details, Clarifications](https://docs.polymarket.com/market-data/market-details) (1P).
- **Polymarket delay values (3P):** a third-party guide reports "Premier League markets had a 1-second delay and NBA markets showed none" on 27 Oct 2026, and "the delay is set per market and can change" — [startpolymarket in-play guide](https://startpolymarket.com/strategies/in-play-trading/) (3P, search excerpt, not fetched in full). Treat as unverified.

### Inferences
- An FP trader who trades in-play with manual orders and no automation is, on FP's own terms, the intended user. The firm's detection language implies a human-reaction-time threshold but gives no number.
- For real Polymarket, a marketable sports order placed during a live match may sit in a delay window and cannot be cancelled inside it. Whether FP's simulator applies any comparable hold is **not disclosed**; if it does not, an FP fill at a pre-goal price could be better than real Polymarket would allow.
- The "pricing errors" clause plus the void right implies FP can undo a fill it considers erroneous. The threshold for "erroneous" is not stated, so the risk is one-sided.

### Gaps
- Feed type (websocket/polling) and latency: **not disclosed** by any firm.
- Behaviour during goals, red cards, suspensions or Polymarket halts: **not disclosed**.
- Whether FP or other firms reprice or cancel fills at stale prices: **not disclosed** beyond the void clause.
- Whether FP's sim imposes any delay on marketable orders: **not disclosed**.
- Third-party claim that spreads widen during live play is unverified; the search summary cited an analysis with no URL I could confirm.

---

## 5. Marking open positions for drawdown and daily loss

### Takeaway
PropMarket counts open positions in equity and trails its drawdown from the equity high-water mark. FP's daily loss limit refers to equity, with a "Trailing EOD" maximum drawdown that follows the end-of-day balance. No firm discloses whether open positions are marked at bid, mid, or last. Lux, per a single third-party source, counts only closed positions.

### Cited Findings
- **PropMarket (1P, search excerpt):** "The calculation is equity-based, so live position value is included and the threshold trails upward as the account hits new highs" — [prop.market FAQ](https://www.prop.market/) (1P, search excerpt). Also "Tracks from your highest equity point, not starting balance." (1P, search excerpt).
- **PropMarket (3P):** "the drawdown counts open position value, so a winning trade that swings back can breach you" — [PolyMart PropMarket FAQ](https://polymart.app/propmarket) (3P, search excerpt). PropMarket has no daily loss limit (1P excerpt).
- **Funding Predicts (1P):** "The Trailing EOD drawdown follows your end-of-day balance until it reaches your starting balance, at which point it locks there" — [FP FAQ, "What is the maximum drawdown?"](https://fundingpredicts.com/faq) (1P).
- **Funding Predicts (1P):** daily reset "occurs at 12:00 AM ET" and applies to "Trading Days, Daily Loss Limit, Max Drawdown, Consistency, Time Limit" — [FP FAQ, "When is the Daily Reset?"](https://fundingpredicts.com/faq) (1P).
- **Funding Predicts (1P, 1K account FAQ):** "Your account equity may not decline by more than $20 in a single calendar day. Breaching this amount **at any point** will result in a failed evaluation" — [FP FAQ, "What is the daily loss limit?" (1K Account)](https://fundingpredicts.com/faq) (1P). "At any point" suggests intraday checking for the daily loss limit, but the page does not confirm this for the Standard 10K or 25K accounts.
- **Lux (3P):** "4% trailing from highest closed balance"; "Lux counts only closed positions" — [Melbo](https://melbo.io/en/blog/prediction-market-prop-firms) (3P). Lux's own site was not located.
- **Melbo's comparison (3P):** "PropMarket counts open positions in equity, Funding Predicts applies its daily limit to equity, and Lux counts only closed positions. None of the four firms says publicly whether it values open positions at the midpoint, the bid or the last trade." — [Melbo](https://melbo.io/en/blog/prediction-market-prop-firms) (3P).
- **Melbo's stress test (3P, its own model, not firm data):** valuing all open positions at worst price cut pass rates for mid-priced contracts (FP Standard 10K rules) from 25.6–33.0% to 6.0–8.4%, and cut favourites at 5% size from 29.6% to 4.0% — [Melbo](https://melbo.io/en/blog/prediction-market-prop-firms) (3P).

### Inferences
- Equity-based drawdown with open positions included means a mark that moves against the trader on a headline (a poll, a goal, a red card) can breach the account without a trade being closed. For a football position, the relevant risk is whether the mark uses the bid (which a seller would receive) or mid. The gap between them on a live match is unknown; Melbo assumed half a cent.
- FP's "Trailing EOD" wording suggests the drawdown high is updated only at 12:00 AM ET snapshots, which would allow an unrealised gain to be given back before the high is recorded. Whether unrealised gains count toward the high at all is **not disclosed**.
- The daily-loss wording ("at any point") versus the drawdown wording ("EOD") implies FP may test intraday equity for daily loss but only end-of-day for drawdown. This is an inference from wording.

### Gaps
- Mark price (bid, mid, last) for open positions: **not disclosed** by PropMarket, FP, RZR, Refract, Maven, Lux, PolyFundr.
- Whether unrealised P&L raises the trailing high (FP): **not disclosed**; PropMarket says live position value is included, so yes for PropMarket.
- Intraday vs end-of-day update for PropMarket drawdown: **not disclosed**.
- Lux's closed-position rule: single third-party source; unverified.

---

## 6. Resolution: $1/$0, disputes, voids, postponements, settlement timing

### Takeaway
Real Polymarket resolves through UMA, with a 2-hour challenge window after proposal, and uses last-fair-market-price (LFMP) for cancelled, walked-over or postponed events where the rules say so. No firm publishes its settlement process, its treatment of disputes, LFMP or postponed matches, or its settlement timing. FP says settlement is "modeled by reference to" Polymarket data.

### Cited Findings
**Real Polymarket (1P):**
- "Winning tokens become redeemable for $1.00 each. Losing tokens become worthless ($0.00)." Trading stops at resolution — [Resolution](https://docs.polymarket.com/concepts/resolution) (1P, read 18 Dec 2026).
- Proposal bond "typically $750 pUSD"; "2-hour challenge period"; "Undisputed resolution: ~2 hours after proposal"; "Disputed resolution: 4-6 days total" — [Resolution](https://docs.polymarket.com/concepts/resolution) (1P). The docs do not state how long after the final whistle a proposal is typically posted.
- LFMP applies where the rules say so: a walkover, cancellation, or a postponement "past the postponement window" resolves at last fair market price. A postponement rescheduled inside the window "stays open and resolves on the rescheduled result." An abandoned match "not replayed" resolves at LFMP, except markets "already decided" by completed play — [Last Fair Market Price](https://docs.polymarket.com/concepts/last-fair-market-price) (1P).
- LFMP price is set "just before the event that triggered LFMP first became known", and "Trades placed after the announcement still stand, but they don't affect the resolution price" — [LFMP](https://docs.polymarket.com/concepts/last-fair-market-price) (1P).
- Clarifications: "Polymarket may issue an 'Additional context' update," published onchain — [Resolution](https://docs.polymarket.com/concepts/resolution) (1P).

**Funding Predicts (1P):**
- Settlement is "modeled by reference to publicly available data from Polymarket" — [FP Disclaimer](https://fundingpredicts.com/disclaimer) (1P).
- Prohibited: "resolution arbitrage abuse", defined as exploiting discrepancies between related markets, settlement procedures or resolution sources "in a manner deemed abusive" — [FP FAQ, "What market manipulation ... prohibited?"](https://fundingpredicts.com/faq) (1P).
- No LFMP, postponement, dispute or void-on-cancellation rule is stated in the FAQ, Terms or Disclaimer.

**Others:**
- PropMarket (1P, excerpt): "Resolve Period: Must resolve in 60 days" — [prop.market](https://www.prop.market/) (1P, search excerpt). No settlement-process rules found.
- RZR (3P): 60-day rule reported by an aggregator, unverified — [FinanceMagnates](https://www.financemagnates.com/forex/rzr-funded-adds-prediction-market-challenges-after-hantec-trader-rebrand/) (3P).

### Inferences
- A football match abandoned mid-game is where the sim and real venue are most likely to diverge: real Polymarket can resolve at the last fair price just before the stoppage (for example a 0.90 Team A price after a 1–0 lead). A simulator that settles at $1/$0, or voids, or uses pre-kickoff price, would produce a different outcome. None of the firms says which.
- FP's prohibition on "resolution arbitrage" and its void-gains right mean a trader cannot rely on a favourable settlement handling without a published rule.
- Settlement timing is **not disclosed**: FP's sim could credit at the Polymarket undisputed time (about 2 hours after proposal), at a fixed daily sweep, or at the 7-day payout cycle. These produce different equity paths for drawdown.

### Gaps
- Settlement timing relative to match end, for any firm: **not disclosed**.
- Dispute handling in simulation: **not disclosed**.
- LFMP, postponement, abandonment, walkover in simulation: **not disclosed** by any firm.
- Early resolution (market closes before the match ends): **not disclosed**.
- FP's T&C PDF (effective 21 May 2026, referenced as incorporated into the funded Customer Agreement) could not be read; the fetch returned "Unsupported fetched file content type: application/pdf". It may contain execution or settlement rules. **Gap — must be read directly or by another tool.**

---

## 7. Selling before resolution, exit at bid, minimum hold

### Takeaway
FP's model allows sells (fees are charged "in cash on sell orders"), but the firm states no minimum hold and no exit-price rule. Its funded account has a 7-day inactivity rule. PropMarket and others state nothing on exits. Real Polymarket allows exits at the bid through marketable sells with no minimum hold.

### Cited Findings
- **FP (1P):** "Fees are charged in shares on buy orders and in cash on sell orders" — [FP FAQ](https://fundingpredicts.com/faq) (1P).
- **FP (1P):** "You are required to place at least one trade within any rolling 7-day period" on funded accounts; "no inactivity requirement during the evaluation" — [FP FAQ, 7-day inactivity rule](https://fundingpredicts.com/faq) (1P).
- **FP (3P):** "Min trade duration: Not documented"; "Overnight holding: Not allowed" (as listed by PropFirmMap, the rules page it reviews) — [PropFirmMap FP review](https://propfirmmap.com/firms/fundingpredicts) (3P).
- **PropMarket (1P, excerpt):** "Account closes if no trades placed for 30 days" — [prop.market](https://www.prop.market/) (1P, search excerpt).
- **Polymarket (1P):** "Sell" orders are marketable when their limit is at or below the highest bid; market sells are FAK or FOK — [Order Lifecycle](https://docs.polymarket.com/concepts/order-lifecycle) (1P); [Place Orders](https://docs.polymarket.com/trading/place-orders) (1P). Sell estimates walk the bids — [Place Orders](https://docs.polymarket.com/trading/place-orders) (1P).

### Inferences
- If FP's sim fills market sells at the best bid, its exit price resembles Polymarket's, but the depth walk and partial-fill rule are undisclosed.
- A round-trip in-play trade pays two taker fees on FP's model (one per fill), while a buy-and-hold to resolution pays one.

### Gaps
- Whether sells in FP's sim fill at bid, mid, or last: **not disclosed**.
- Minimum hold or anti-scalping rules for evaluation accounts: **not disclosed**. FP's Terms prohibit "latency-based exploitation" but do not set a hold time.
- Exit rules for RZR, Refract, Maven, Lux, PolyFundr: **not disclosed / not found**.

---

## 8. Sports specifics: mirrored markets, in-play availability, blackouts

### Takeaway
FP says it lists "all markets currently listed on Polymarket" (subject to a liquidity threshold), which includes moneyline, draw and totals. FP's Disclaimer names four permitted categories, which is narrower than its FAQ. No firm discloses a kickoff or live-play blackout. Real Polymarket separates lines (moneyline, draw, spreads, totals, both-to-score) and applies a configurable live delay to some sports.

### Cited Findings
- **FP (1P):** "You can trade all markets currently listed on Polymarket." "To ensure fair pricing, only markets that meet our minimum liquidity criteria are available to trade." — [FP FAQ](https://fundingpredicts.com/faq) (1P).
- **FP (1P, Disclaimer):** "Permitted Event Contract Categories: (i) sports outcomes; (ii) elections and political events; (iii) economic data and indicators; and (iv) cryptocurrency-related events." The firm "reserves the right to modify, add, or remove available categories" — [FP Disclaimer](https://fundingpredicts.com/disclaimer) (1P). The FAQ's "all markets currently listed" and the Disclaimer's four categories are not identical; the firm's own text does not reconcile them.
- **FP (3P):** "only markets with at least $250 order-book depth within 7 cents of the current price" — [PropFirmMap FP review](https://propfirmmap.com/firms/fundingpredicts) (3P, reviewing the firm's rules page; the firm's own FAQ does not state this figure).
- **PropMarket (1P, excerpt):** "Trade any market category on Polymarket and Kalshi"; price band 20–80¢; resolves within 60 days; no category blackout stated — [prop.market](https://www.prop.market/) (1P, search excerpt).
- **Polymarket (1P):** football lines have tick size 0.0025 for "World Cup to advance, moneyline, spreads, and totals" markets — [Market Details, Trading Constraints](https://docs.polymarket.com/market-data/market-details) (1P). Market fields `gameStartTime` and `secondsDelay` exist for sports — [Market Details, Market Timing](https://docs.polymarket.com/market-data/market-details) (1P).
- **Polymarket lines (3P):** "the over/under and both-teams-to-score lines sit under the same fixture but trade on their own books" — [Dune brief on World Cup markets](https://dune.com/blog/digital-asset-brief-4-prediction-markets-world-cup-fifa) (3P, search excerpt).
- **Depth example (3P):** Spain vs Cabo Verde drew about $8.9M in 24-hour volume across three markets (3P); the same source gives no order-book depth or spread data — [Dune brief](https://dune.com/blog/digital-asset-brief-4-prediction-markets-world-cup-fifa) (3P, search excerpt).

### Inferences
- A FP trader buying a Premier League draw at ≤85¢ is within the rule. The 0.85 cap excludes near-certain favourites (for example a 90¢ Team A win after a lead), which is where the real venue's fee is lowest (0.5% of stake at 90¢).
- PropMarket's 20–80¢ band removes the same late-match favourites and longshots, and its 60-day rule constrains which single matches are eligible at all.
- The FP liquidity filter (if the $250 figure is correct) would be checked per market at selection time, not continuously; a match market can thin out during play. Not disclosed.

### Gaps
- Kickoff or live-play blackout, for any firm: **not disclosed**.
- Whether FP's football markets include spreads and totals: FAQ says "all markets"; not verified per market type.
- Football order-book depth and spreads on Polymarket: **no reliable source found** (the Dune brief gives volume only). Start Polymarket's in-play page claims "tens of thousands of dollars" of depth on major football mid-match (3P, search excerpt, unverified).

---

## 9. Real Polymarket CLOB mechanics (comparison baseline)

### Takeaway
Real Polymarket is a limit-order book with price ticks of 0.01 (most markets) and finer for some sports lines (0.0025). Market orders are FAK/FOK marketable limits. Taker fees for sports are 0.05 × shares × p × (1−p), payable only by takers. Some live sports markets have a matching delay of N seconds during which orders cannot be cancelled. Resolution is UMA-based, about 2 hours after an undisputed proposal, with LFMP for voided events.

### Cited Findings
- **Tick sizes:** 0.1, 0.01, 0.005, 0.0025 (World Cup to-advance, moneyline, spreads, totals), 0.001, 0.0001; "Always read the active value from the market" — [Market Details, Trading Constraints](https://docs.polymarket.com/market-data/market-details) (1P).
- **Minimum order size:** the Market Details page says "minimumOrderSize ... minimum USDC notional; orders smaller than this are rejected" (example value 5); the Place Orders page's order-book example says `min_order_size` is "the minimum number of shares the CLOB accepts" (example value 5). The two pages describe the unit differently — [Market Details](https://docs.polymarket.com/market-data/market-details) (1P); [Place Orders](https://docs.polymarket.com/trading/place-orders) (1P). Unresolved in the docs.
- **Order types and matching:** GTC, GTD, FOK, FAK; post-only rejected if crossing; market orders never rest — [Order Lifecycle](https://docs.polymarket.com/concepts/order-lifecycle) (1P); [Place Orders](https://docs.polymarket.com/trading/place-orders) (1P).
- **Delay:** "Selected crypto and finance up/down markets apply a short taker delay. Live sports markets can also specify a delay in seconds." Order status `delayed`; cannot cancel during hold — [Order Lifecycle](https://docs.polymarket.com/concepts/order-lifecycle) (1P).
- **Spreads and depth on football:** no per-market figures found in the docs or any source read. Market Details lists `bestBid`, `bestAsk`, `spread`, `liquidity` as fields to read at run time — [Market Details, Liquidity and Activity](https://docs.polymarket.com/market-data/market-details) (1P). Melbo's 0.5¢ spread is its own assumption (3P).
- **Resolution timing:** 2-hour challenge after proposal; ~2 hours if undisputed; 4–6 days if disputed; bond "typically $750 pUSD" — [Resolution](https://docs.polymarket.com/concepts/resolution) (1P).
- **Fees and rebates:** as in section 3.

### Inferences
- Real sports fills on a 0.5 price cost 1.25¢/share as taker. A zero-edge taker therefore needs the price to move 1.25¢ (plus spread) in its favour to break even on a 50/50 position; a maker pays nothing and may earn a rebate.
- Football spreads are unknown, so the sim-vs-real gap on entry cost cannot be quantified from the sources found.

### Gaps
- Typical spread and depth on football moneyline, draw, totals: **no reliable source found**.
- Frequency of sports delay per match: **not documented**; only a third-party sample.
- Time from match end to UMA proposal: **not documented**.

---

### Other firms and tools noted

- **Catalyst (3P):** "fills are simulated and no real capital is traded"; entry fee lost on failure — [Polymart Catalyst listing](https://polymart.app/catalyst) (3P, search excerpt). No mechanics found.
- **PaperMarket (3P, not a prop firm):** simulated buys reduce cash by "the executed notional", sells increase it; valuation "uses a mid price derived from the order book" — [PaperMarket FAQ](https://papermarket.gitbook.io/papermarket/faq) (3P, search excerpt). Useful only as an example of how a simulator can mark at mid, not evidence about prop firms.

---

### Cross-cutting inferences for a zero-edge or small-edge trader

1. **Entry cost is the first decision.** On Polymarket a sports taker pays 1.25¢/share at 50¢, 1.05¢ at 30¢ or 70¢, and 0.45¢ at 10¢ or 90¢. FP says it mirrors this. Its own table, however, understates the sports peak fee (0.75% vs 1.25% of payout at 50¢). Verify the fee on an actual FP fill record before relying on it.
2. **The passive-order asymmetry is the most significant potential difference, and it is unverified.** If FP's simulated resting orders fill as real resting orders would, a passive trader is credited a 30% rebate of the taker fee it avoided. Real sports makers get at most 15%. Whether FP's resting orders fill when price touches or only when crossed is **not disclosed**; the firm also bans automation and "latency-based exploitation".
3. **Marking is the second decision.** For PropMarket, open positions are in equity, so a mid-match adverse move costs drawdown before a trade is closed. The mark (bid vs mid) is undisclosed. A worst-price mark of a few cents on a 50¢ position is material against a 10% trailing limit.
4. **Settlement at a voided or postponed match is the largest unpriced risk.** Real Polymarket may settle at last fair price; no firm says what its simulator does. A position on a postponed match could be settled at $1/$0, voided, or marked at pre-kickoff price.
5. **Nothing in FP's published rules stops a trader from reading an erroneous or stale price**, but the Terms forbid exploiting "pricing errors", and the firm reserves the right to void gains. The trade-off is one-sided: a trader who benefits from a stale fill can have it voided; the firm's threshold for voiding is not stated.
6. **Sell-side fees mean in-play exits cost twice** (once on entry, once on exit), on both the sim and the real venue.

---

### Stale or conflicting sources to note

- FP's FAQ fee table (Crypto 0.07, Politics/Finance 0.04, Sports peak 0.75%) conflicts with Polymarket's current docs (Crypto 0.01, Sports peak 1.25% of payout). FP's table matches Polymarket's July 2026 help centre.
- PropFirmMap says FP "trades on real Polymarket order books"; FP's Disclaimer says the environment is non-executing. Use the firm's own text.
- Melbo says "Simulated or live" is contested for FP; FP's Disclaimer says both stages are simulated and payouts are real money.
- Several rule figures for RZR (price band 0.20–0.80, 60 days, 7% target), Refract, PolyFundr conflict across aggregators; none verified against a firm page.
- Polymarket's own docs give the minimum order size in two different units (USDC notional vs shares).

### Not read / not found (summary)

- FP Terms & Conditions PDF (effective 21 May 2026): unsupported content type; **not read**.
- prop.market Terms (`/terms`): returned 404; prop.market homepage and FAQ read only as search excerpts.
- Maven Trading's own pages: **not found**.
- Lux Prediction Markets: **not found** in search.
- PolyFundr firm rulebook: **not found**; third-party sources conflict.
- RZR Funded official terms page: **not found**; quoted terms come from FinanceMagnates.
- Refract official rules page: **not found**; FundedFast (3P) only.
- Football order-book depth and spreads on Polymarket: **no reliable source found**.
- Polymarket sports delay schedule per market: only a third-party sample.
