I would build this as a **multi-factor trader skill model**, where each of the 50 traders receives a dynamically updated score based on their historical performance, trading behaviour, specialisation and ability to anticipate market movements.

There are considerably more interesting factors than simply looking at PnL, win rate and trading volume. In particular, I think you can exploit three characteristics of Polymarket football markets:

1. Markets have a natural closing price before kick-off, giving you a way to measure whether traders consistently beat the eventual market consensus.
2. Markets trade continuously, so you can measure whether individual traders anticipate price movements or simply follow them.
3. Football markets have identifiable segments (leagues, market types, price ranges, pre-match/in-play), allowing you to measure specialisation rather than treating every trade as equivalent.

I'd divide the model into eight factor groups.

# **1. Historical trading skill**

These are probably the most important factors. The objective is to establish whether a trader has demonstrated genuine predictive ability rather than simply accumulated a large PnL through volume or favourable variance.

| Factor                   | Quantitative construction                                                     | What it measures                                                 |
| ------------------------ | ----------------------------------------------------------------------------- | ---------------------------------------------------------------- |
| Net ROI                  | Net realised PnL / capital deployed                                           | Overall profitability                                            |
| Risk-adjusted return     | Rolling Sharpe or Sortino of daily PnL                                        | Quality of returns relative to risk                              |
| Closing line value (CLV) | Direction-adjusted difference between entry price and pre-match closing price | Ability to anticipate where the market eventually settles        |
| Short-term markout       | Direction-adjusted price movement 5m, 30m, 1h and 6h after trading            | Whether trades anticipate subsequent price movements             |
| Resolution accuracy      | Actual outcome relative to the probability implied by their entry prices      | Whether predictions are better than market-implied probabilities |
| Brier score improvement  | Difference between trader-implied and benchmark Brier scores                  | Quality of probability estimation                                |
| Profit factor            | Gross profits / gross losses                                                  | Balance between winning and losing trades                        |
| Average trade expectancy | Average net PnL per trade                                                     | Expected profitability of an individual trade                    |
| Consistency              | Percentage of profitable weeks/months                                         | Persistence of performance                                       |
| Performance persistence  | Correlation between historical and subsequent rolling returns                 | Whether skill survives across time                               |

**Two factors deserve particular attention.**

### **A. Closing line value**

I think this could be one of your strongest factors.

For a football market, you have a natural reference point: the price immediately before kick-off.

For each trade:

\\[ CLV_j=s_j(P\_{\text{close}}-P\_{\text{entry}}) \\]

Where:

- \\(s_j=+1\\) for buying an outcome.
- \\(s_j=-1\\) for selling an outcome.
- \\(P\_{\text{close}}\\) is the pre-match closing midpoint.
- \\(P\_{\text{entry}}\\) is the execution price.

Aggregate this across a trader's trades, weighted by traded notional.

A trader consistently buying outcomes at 0.42 that subsequently close at 0.48 is demonstrating something potentially valuable, even if some of those outcomes eventually lose.

This is particularly useful because it reduces the influence of short-term outcome variance.

I'd calculate CLV separately for different trading horizons, such as trades made 7 days, 24 hours, 6 hours and 1 hour before kick-off.

### **B. Short-term markout**

CLV only really works for pre-match trading. For in-play markets, I'd use forward markouts.

For example:

\\[ M\_{i,h} = \frac{\sum_j w_j s_j(P\_{j,t+h}-P\_{j,t})} {\sum_j w_j} \\]

Calculate this at several horizons.

A trader who consistently buys before the market moves in their direction has potentially valuable information or execution ability.

I'd keep the different horizons separate initially rather than combining them into one factor.

# **2. Trading timing and behavioural factors**

These factors are particularly interesting because they can identify *how* a trader generates their returns.

| Factor                         | Quantitative construction                                                         | What it measures                                               |
| ------------------------------ | --------------------------------------------------------------------------------- | -------------------------------------------------------------- |
| Pre-match timing               | Distribution of trades by hours until kick-off                                    | Preferred trading window                                       |
| In-play participation          | Percentage of volume traded after kick-off                                        | Dependence on live markets                                     |
| Momentum sensitivity           | Regression of trade direction against trailing market returns                     | Whether they chase momentum                                    |
| Contrarian activity            | Signed trade direction against recent price movements                             | Whether they trade against market movements                    |
| Price acceleration sensitivity | Trading activity following unusually large recent price changes                   | Reaction to market shocks                                      |
| Early mover score              | Time difference between trader's trade and subsequent significant market movement | Whether they anticipate price movements                        |
| Trade-price reversal           | Price movement following their trades, measured at multiple horizons              | Whether their trades precede temporary or persistent movements |
| Exit timing                    | Price movement after a trader closes or reduces a position                        | Quality of exit decisions                                      |
| Trading frequency              | Trades per hour/day and average time between trades                               | Activity and trading style                                     |
| Holding period                 | Average and median holding period                                                 | Whether they favour short-term or longer-term positions        |

### **Particularly interesting: lead-lag behaviour**

This is one I'd strongly recommend developing.

For each trader, calculate their net buying/selling activity over short intervals.

Then measure how their activity relates to subsequent market returns.

For example:

\\[ Flow\_{i,t}=\frac{BuyVolume\_{i,t}-SellVolume\_{i,t}} {BuyVolume\_{i,t}+SellVolume\_{i,t}} \\]

You could then estimate:

\\[ R\_{m,t+h} = \alpha+\beta_1 Flow\_{i,t} +\beta_2 R\_{m,t-1:t} +\epsilon \\]

This tells you whether a trader's activity has predictive information beyond the market's recent price movement.

I'd test multiple horizons and control for market-wide activity.

You could also measure whether their trades consistently precede activity from the rest of the top 50.

That gives you a measure of whether they are an early mover or a follower.

# **3. Position sizing and conviction**

This group attempts to identify whether a trader knows when they have a particularly strong opportunity.

The actual size of a position is not necessarily a good indicator of conviction because you don't know each trader's bankroll. However, you can calculate relative sizing measures.

| Factor                        | Quantitative construction                                                           | What it measures                                   |
| ----------------------------- | ----------------------------------------------------------------------------------- | -------------------------------------------------- |
| Relative trade size           | Log trade notional relative to trader's rolling median                              | Whether a trade is unusually large                 |
| Size consistency              | Variance of trade size relative to median                                           | Consistency of capital allocation                  |
| Size-performance relationship | Correlation between trade size and subsequent markout                               | Whether larger trades are better trades            |
| Conviction calibration        | Difference in predictive accuracy between largest and smallest trade-size quantiles | Whether they size correctly                        |
| Position concentration        | Percentage of capital deployed in largest positions                                 | Concentration of risk                              |
| Scaling behaviour             | Number and size of additions to existing positions                                  | Whether they build positions systematically        |
| Averaging-down behaviour      | Frequency of adding to positions after adverse price movements                      | Whether they increase exposure to losing positions |
| Winner accumulation           | Frequency of increasing exposure after favourable price movements                   | Whether they add to profitable positions           |
| Trade selectivity             | Average edge per trade relative to their total trading frequency                    | Whether they concentrate on stronger opportunities |

### **A factor I particularly like: conviction calibration**

Divide each trader's trades into size deciles.

Calculate their average subsequent markout for each decile.

For example:

Illustrative conviction calibration

Average forward markout by trade-size decile; hypothetical data, not actual Polymarket results.

0 pp0.35 pp0.7 pp1.05 pp1.4 ppD1D2D3D4D5D6D7D8D9D10

A consistently increasing relationship would suggest that the trader allocates more capital to better opportunities.

This is much more informative than simply measuring average trade size.

# **4. Market and league specialisation**

I would expect this to be particularly useful in football markets.

A trader could be exceptionally good at Premier League match-winner markets but mediocre at European competitions or in-play totals.

You don't want their performance in one area to be diluted by their performance elsewhere.

| Factor                   | Quantitative construction                                    | What it measures                                               |
| ------------------------ | ------------------------------------------------------------ | -------------------------------------------------------------- |
| League expertise         | Risk-adjusted returns by league                              | Whether they specialise in particular competitions             |
| Market-type expertise    | Performance by market category                               | Strength in particular market structures                       |
| Team expertise           | Historical performance in markets involving individual teams | Team-specific knowledge                                        |
| Price-bucket expertise   | Performance across entry-price ranges                        | Whether they specialise in favourites or outsiders             |
| Liquidity expertise      | Performance across liquidity/volume quantiles                | Whether they perform better in particular liquidity conditions |
| Pre-match expertise      | CLV and realised returns for pre-match trades                | Pre-match skill                                                |
| In-play expertise        | Forward markout and realised returns for in-play trades      | Live trading skill                                             |
| Market complexity        | Performance across simple and complex market types           | Ability to price less straightforward outcomes                 |
| Specialisation index     | Concentration of trading activity across segments            | How specialised their activity is                              |
| Specialisation advantage | Segment-adjusted alpha relative to their overall performance | Whether specialisation actually adds value                     |

For market type, I'd separate at least:

- Match winner / 1X2.
- Both teams to score.
- Over/under goals.
- Asian handicap / spreads.
- Exact score.
- Outright competition markets.

The important thing is not just to calculate performance in these categories, but to compare it against the difficulty of each market.

For example, a trader making money on 80% probability favourites isn't necessarily displaying skill. Their returns should be assessed against what the market price already implied.

### **Specialisation factor construction**

For each trader, calculate their performance in each segment and shrink estimates with low sample sizes towards their overall performance.

A simple empirical Bayes approach would be:

\\[ Skill\_{i,k}^{shrunk} = \frac{n\_{i,k}}{n\_{i,k}+\lambda}Skill\_{i,k} + \frac{\lambda}{n\_{i,k}+\lambda}Skill_i \\]

Where \\(k\\) represents a league or market category.

This avoids giving someone an exceptionally high score for winning 3 out of 3 trades in an obscure market.

# **5. Market information and crowd behaviour**

This is arguably the most interesting group if your end goal is to use the top 50 as a predictive signal for your own simulator.

Rather than simply evaluating how profitable individual traders are, you're evaluating how their activity relates to the activity of other market participants.

| Factor                        | Quantitative construction                                                               | What it measures                             |
| ----------------------------- | --------------------------------------------------------------------------------------- | -------------------------------------------- |
| Smart-money alignment         | Correlation between trader direction and aggregate top-50 direction                     | Whether they follow other successful traders |
| Early consensus               | Time between their trades and the formation of broader trader consensus                 | Whether they lead the group                  |
| Consensus disagreement        | Frequency of trading against the top-50 consensus                                       | Contrarian behaviour                         |
| Consensus predictive accuracy | Historical accuracy when they agree with other top traders                              | Whether collective agreement is informative  |
| Unique information            | Predictive ability of their trades after controlling for other traders' flow            | Independent information                      |
| Crowd following               | Correlation between their flow and previous aggregate market flow                       | Whether they follow the market crowd         |
| Trader influence              | Price movement following their activity relative to their traded volume                 | Potential market impact                      |
| Herding sensitivity           | Probability of trading in the same direction following a large aggregate flow imbalance | Susceptibility to following others           |

### **A. Consensus disagreement**

Suppose the 50 traders are split:

- 35 are buying the home team.
- 15 are buying the away team.

You could construct a weighted consensus measure:

\\[ Consensus\_{m,t} = \frac{\sum_i w\_{i,t}Flow\_{i,m,t}} {\sum_i w\_{i,t}|Flow\_{i,m,t}|} \\]

You can calculate historical predictive accuracy conditional on the strength of this consensus.

More interestingly, individual traders who consistently trade correctly *before* the broader group agrees may deserve higher weights.

### **B. Unique information**

I'd also measure whether a trader actually adds anything to the group.

For each trader, estimate their predictive contribution after controlling for aggregate top-50 activity.

For example:

\\[ R\_{m,t+h} = \alpha+\beta_1 Flow\_{i,m,t} +\beta_2 Consensus\_{-i,m,t} +\epsilon \\]

A trader who has strong predictive power conditional on everyone else's activity is especially valuable.

This could help avoid giving excessive weight to 10 traders who all follow the same information source.

# **6. Risk management and portfolio behaviour**

These factors measure the quality of a trader's risk-taking, rather than just their ability to find profitable trades.

| Factor                   | Quantitative construction                       | What it measures               |
| ------------------------ | ----------------------------------------------- | ------------------------------ |
| Maximum drawdown         | Maximum peak-to-trough PnL decline              | Historical downside risk       |
| Downside deviation       | Standard deviation of negative returns          | Negative-return volatility     |
| Expected shortfall       | Average PnL in worst 5% of observations         | Tail risk                      |
| Return volatility        | Rolling standard deviation of daily returns     | Stability of performance       |
| Exposure concentration   | HHI of exposure across individual matches       | Dependence on a few matches    |
| League concentration     | HHI of exposure across leagues                  | Diversification                |
| Concurrent exposure      | Maximum simultaneous open exposure              | Capital utilisation            |
| Capital efficiency       | PnL relative to average capital deployed        | Return on capital              |
| Turnover efficiency      | PnL relative to total traded volume             | Efficiency of trading activity |
| Cross-market correlation | Correlation of their returns with other traders | Diversification contribution   |

I would particularly focus on two factors:

**Drawdown-adjusted performance:** Two traders may have identical cumulative returns, but one may have experienced considerably larger drawdowns.

**Unique portfolio contribution:** You might find that a trader has slightly lower standalone Sharpe than another but generates returns that are much less correlated with the existing traders you follow.

That trader could be more valuable to your overall strategy.

# **7. Liquidity and execution quality**

These are more useful if your simulator intends to replicate the traders' activity rather than simply use their trading direction as a signal.

| Factor                     | Quantitative construction                                                                | What it measures                         |
| -------------------------- | ---------------------------------------------------------------------------------------- | ---------------------------------------- |
| Average market liquidity   | Average liquidity when the trader enters                                                 | Preferred liquidity conditions           |
| Trade size / market volume | Their notional volume divided by market volume                                           | Relative market participation            |
| Trade size / depth         | Trade size relative to available order-book depth                                        | Potential execution difficulty           |
| Spread sensitivity         | Performance across different bid-ask spreads                                             | Ability to trade in difficult conditions |
| Execution cost             | Difference between execution price and contemporaneous midpoint                          | Entry cost                               |
| Price impact               | Price movement following their trade relative to trade size                              | Market impact                            |
| Liquidity-adjusted returns | Net returns adjusted for spread and estimated slippage                                   | Actual replicable profitability          |
| Maker/taker proxy          | Whether fills occur nearer the bid or ask, where historical order-book data is available | Execution style                          |

One important distinction: a trader might have excellent historical returns but operate in thin markets where copying them would be extremely expensive.

I'd therefore include a separate **replicability score** rather than treating their profitability as entirely achievable by your simulator.

# **8. Activity and data-quality factors**

These are less directly related to predictive skill, but useful for dynamically determining how much trust to place in a trader.

| Factor                         | Quantitative construction                        | What it measures                            |
| ------------------------------ | ------------------------------------------------ | ------------------------------------------- |
| Trading activity               | Number of trades over the last 7/30/90 days      | Recent activity                             |
| Activity consistency           | Percentage of weeks with at least one trade      | Consistency of participation                |
| Recency                        | Time since last trade in relevant markets        | Whether their signal is current             |
| Historical sample size         | Number of independent matches traded             | Statistical reliability                     |
| Performance stability          | Rolling correlation of their factor scores       | Stability of their behaviour                |
| Strategy drift                 | Change in trading characteristics over time      | Whether their trading approach is changing  |
| League participation stability | Changes in their league/market-type distribution | Whether their area of expertise is changing |

I would use activity and sample size primarily as confidence adjustments, rather than treating them as alpha-generating factors.

# **9. My recommended initial factor model**

The preceding factors give you a fairly extensive library. However, I wouldn't throw all of them into one regression immediately.

Some are highly correlated, some measure similar things, and others will require more historical data.

For the initial version, I'd select the following 18 factors.

Recommended starting set

| Group            | Factor                            | Priority  |
| ---------------- | --------------------------------- | --------- |
| Historical skill | Net CLV                           | Very high |
| Historical skill | 1-hour forward markout            | Very high |
| Historical skill | 6-hour forward markout            | Very high |
| Historical skill | Net ROI                           | Very high |
| Historical skill | Risk-adjusted returns             | High      |
| Historical skill | Probability calibration           | High      |
| Timing           | Early mover score                 | Very high |
| Timing           | Momentum sensitivity              | High      |
| Timing           | Pre-match vs in-play skill        | High      |
| Sizing           | Conviction calibration            | Very high |
| Sizing           | Relative trade size               | Medium    |
| Specialisation   | League-specific alpha             | Very high |
| Specialisation   | Market-type-specific alpha        | Very high |
| Specialisation   | Price-bucket-specific alpha       | High      |
| Crowd behaviour  | Lead-lag against top-50 consensus | Very high |
| Crowd behaviour  | Unique predictive contribution    | Very high |
| Risk             | Maximum drawdown                  | High      |
| Execution        | Liquidity-adjusted returns        | High      |

I would then derive additional variables as the dataset develops.

## **10. How I would actually construct the regression**

This is arguably more important than the exact factor selection.

You want to avoid a situation where the regression simply discovers that traders with high historical PnL tend to have high future PnL because you've inadvertently included overlapping periods or information from the future.

I'd construct a panel dataset.

### **A. Dataset structure**

Each observation should represent a trader's trading activity at a particular point in time.

For example:

| Trader   | Market             | Observation time | CLV (prior) | Markout (prior) | Specialisation | Conviction | Future return |
| -------- | ------------------ | ---------------- | ----------- | --------------- | -------------- | ---------- | ------------- |
| Trader A | Arsenal vs Chelsea | 12:00            | 0.08        | 0.04            | 0.12           | 0.75       | 0.06          |
| Trader B | Arsenal vs Chelsea | 12:00            | 0.03        | 0.02            | 0.05           | 0.45       | -0.02         |
| Trader C | Arsenal vs Chelsea | 12:00            | 0.11        | 0.07            | 0.14           | 0.88       | 0.09          |
| Trader A | Liverpool vs Spurs | 14:00            | 0.08        | 0.04            | 0.12           | 0.75       | 0.04          |

The numbers are illustrative.

Crucially, the factor values should be calculated using information available *before* the observation time.

### **B. Dependent variable**

I would experiment with three possible regression targets.

**1. Future markout**

Predict the signed price movement following a trade.

\\[ Y\_{i,m,t}=s\_{i,m,t} (P\_{m,t+h}-P\_{m,t}) \\]

This is probably the best initial target for identifying predictive traders.

**2. Future net trading return**

Predict net PnL per unit of capital deployed over a subsequent period.

This is more economically meaningful but can be affected by position sizing, capital constraints and settlement mechanics.

**3. Future closing line value**

Predict whether a trader's future trades will beat the market's eventual pre-match price.

This is especially attractive for pre-match markets.

I'd test all three separately. They capture different types of skill, and the model might ultimately benefit from having separate pre-match and in-play scores.

### **C. Regression specification**

A basic model could look like:

\\[ Y\_{i,m,t} = \alpha + \sum\_{k=1}^{K}\beta_k F\_{i,k,t} +\gamma X\_{m,t} +\mu\_{\text{league}} +\mu\_{\text{market type}} +\epsilon\_{i,m,t} \\]

Where:

- \\(F\_{i,k,t}\\) are the trader factors.
- \\(X\_{m,t}\\) contains market controls.
- \\(\beta_k\\) are the factor weights.
- The fixed effects control for systematic differences between leagues and market types.

Useful controls include:

- Current market probability.
- Time to kick-off.
- Market trading volume.
- Liquidity.
- Recent market volatility.
- Recent price momentum.
- Pre-match versus in-play status.

I'd use **Ridge regression or Elastic Net** rather than ordinary least squares initially.

You have only 50 traders, and many of the factors will be correlated. Regularisation should make the estimated factor weights more stable.

I'd also consider a hierarchical model later, allowing individual trader-specific ability to be partially pooled towards the broader population.

### **D. Converting factor predictions into trader weights**

Once the model is trained, it should output an estimated forward alpha for each trader:

\\[ \widehat{\alpha}\_{i,t} = \widehat{\beta}\_0+ \sum_k\widehat{\beta}\_kF\_{i,k,t} \\]

You can then turn those estimates into portfolio weights.

For example:

\\[ w\_{i,t} = \frac{ \max(0,\widehat{\alpha}\_{i,t})\cdot C\_{i,t} }{ \sum_j\max(0,\widehat{\alpha}\_{j,t})\cdot C\_{j,t} } \\]

Where \\(C\_{i,t}\\) is a reliability adjustment based on sample size and recent activity.

I would initially prevent negative predicted alpha from automatically creating counter-trading positions. A trader being bad at trading does not necessarily mean their opposite position is profitable.

# **11. Data availability: what you can actually obtain**

Fortunately, most of the proposed model is achievable using public Polymarket data.

| Data source    | Information                                         | Factors supported                           |
| -------------- | --------------------------------------------------- | ------------------------------------------- |
| Data API v2    | Wallet trades and activity                          | Timing, sizing, lead-lag, trading behaviour |
| Data API v2    | Positions and PnL                                   | ROI, risk, concentration, exposure          |
| Data API v2    | Historical wallet PnL                               | Sharpe, drawdown, performance persistence   |
| Gamma API      | Market and event metadata                           | League, team, market type, kick-off time    |
| CLOB API       | Historical prices, midpoint, spread and order books | CLV, markout, liquidity, execution          |
| CLOB WebSocket | Live order-book updates                             | Real-time execution and flow features       |

The newer Data API v2 is particularly useful. It exposes wallet-level trading and activity feeds, positions with entry prices and PnL fields, and historical PnL series. It also has a ranked leaderboard.&#x20;

[image](https://www.google.com/s2/favicons?domain=https://data-api.polymarket.com\&sz=32)

data-api.polymarket.com



Gamma provides event and sports metadata, while the CLOB interface provides price history, order-book data and spread information. Public read access is available for these interfaces.&#x20;

[image](https://www.google.com/s2/favicons?domain=https://github.com\&sz=32)

GitHub



There are two limitations worth bearing in mind:

**Historical order books:** You can retrieve order books, but you should not assume you have complete historical depth snapshots. Start recording CLOB order-book updates yourself if you want reliable historical execution-quality factors.

**Historical data coverage:** The Data API v2 documentation states that user-filtered trade history defaults to a three-year window when the start parameter is omitted or zero. It documents `start=1` for requesting full history. This is worth accounting for in your data ingestion.&#x20;

[image](https://www.google.com/s2/favicons?domain=https://data-api.polymarket.com\&sz=32)

data-api.polymarket.com



# **12. A few things I would be particularly careful about**

There are some potential problems that could make an otherwise sophisticated model perform poorly.

**Survivorship bias.** Selecting the top 50 traders using their entire historical PnL and then backtesting their earlier performance is invalid. Ideally, reconstruct the top 50 at each historical observation date using only information available then.

**Market exposure versus genuine skill.** A trader who predominantly buys favourites will naturally have a higher win rate than someone trading outsiders. Use price-conditioned performance, CLV and probability calibration rather than win rate alone.

**Correlated trades.** Ten traders might all be following the same information. Don't assume their agreement represents ten independent signals.

**Sample size.** Someone with a 30% ROI over 10 trades should not necessarily receive more weight than someone with a 12% ROI over 500 trades. Shrinkage and minimum sample thresholds are essential.

**Market impact.** A large trader's historical performance may be partly self-generated. Their own trade can move the price, making their apparent subsequent markout less informative about the price other traders can obtain.

**Fees and execution.** Ultimately, you want to model replicable net returns, not just whether the trader's directional prediction was correct.

# **My overall recommendation**

I think the most valuable aspect of this project would be to build two interconnected models rather than one.

**Model 1 — Trader skill model**

Identifies which wallets have demonstrated predictive ability and what type of skill they possess.

**Historical trader data**

Trades · Prices · Positions · PnL

**Factor extraction**

Skill · Timing · Sizing · Specialisation · Risk

**Regularised regression**

Predicts future trader alpha

**Dynamic trader weights**

**Model 2 — Market-specific consensus model**

Determines which traders to follow in a particular market, rather than blindly following the overall best traders.

**Current trader activity and positions**

Wallets · Direction · Size · Timing

**Apply trader weights**

Adjust for recency, specialisation and confidence

**Weighted market signal**

Directional consensus · Disagreement · Unique information

**Trading simulator signal**

The distinction matters. A trader might be exceptionally good at pre-match Premier League totals markets but relatively poor at in-play Championship match-winner markets. Their overall trader score should not prevent you from recognising where they are particularly valuable.

**My first five factors to implement would be CLV, forward markout, conviction calibration, league/market-type-specific alpha and unique predictive contribution.** Together, these give you a much more interesting signal than simply copying the wallets with the highest historical PnL.

I would also retain a completely untouched forward test period and assess the resulting weighted consensus against both the raw top-50 consensus and the underlying Polymarket price. That will tell you whether the factor model actually adds predictive information rather than just repackaging market activity.
