# Funding Predicts — archived first-party sources (read 2026-12-18, UTC)

These pages were fetched with `curl` on 2026-12-18. The FAQ answers are not visible in a plain page render; they
are in the page's `FAQPage` JSON-LD (`<script type="application/ld+json">`), and `faq_jsonld_qa.txt` is that
JSON-LD, extracted verbatim: 88 questions, `[n]` = order in the page. The terms PDF is linked from
`/terms` as "Terms and Conditions (PDF, effective May 21, 2026)"; `terms_pdf_excerpts.txt` holds sections 1, 4–5
and 7 as `pdftotext -layout` output. The raw downloads are not committed; their hashes are below.

| URL | Bytes | sha256 |
|---|---|---|
| https://fundingpredicts.com/faq | 229,364 | `9bfa44d147a049a37943a18fe2a0b925c0e42fde7e01d99f65bdb8fbc634fcde` |
| https://fundingpredicts.com/terms | 57,711 | `dc603dd2f132508cd25dab5ca5e3b6a9e919226830a1a87f2e6e507f50f5e573` |
| https://fundingpredicts.com/legal/terms-and-conditions.pdf | 226,950 | `d9480c599123357125dd586e652eb343bd0bf93d0510d31b65a232a89d265fe1` |

## What they settle (FAQ item numbers in brackets)

- 10K rules [25]: target $600, max trailing EOD drawdown $400, daily loss $200, 750 shares per event, no
  minimum trading days, 30-day time limit, consistency 50%, split 90%, weekly payouts, $100 minimum payout.
- Drawdown [7]: trailing EOD; "follows your end-of-day balance until it reaches your starting balance, at which
  point it locks there". Daily reset [9]: 12:00 AM ET, for trading days, daily loss, max drawdown, consistency
  and time limit.
- Extension [13][14]: 30 days, one free 15-day extension (45 total) if the account is at least breakeven; it
  becomes available with 7 days remaining.
- Entry cap [11][48]: only events priced at or below 0.85.
- Open positions [16]: at most 30 distinct market-and-side positions.
- Fees [26]: Polymarket's taker fee, `shares × feeRate × price × (1 − price)`, sports rate 0.05; charged in
  shares on buys and cash on sells; 30% maker rebate. The worked example (1,000 sports shares at 50¢ = $12.50)
  uses 0.05; the table's "0.75%" peak for sports contradicts it and is treated as a typo.
- Prohibited sizing [49][50] and terms §7.1: "outsized single bets", "all-in trading: concentrating a
  substantial portion of allowable risk into a single market or event", "all-or-nothing wagering", martingale.
  "Substantial" is not quantified. FP may void trades or fail accounts at its discretion (terms §5.2–5.3).
- Environment: all accounts are simulated (terms §1; FAQ [26]).

## Not stated in these sources

- How open positions are valued for drawdown (bid, mid or last). **Owner decision 2026-12-18: model the worst
  value (bid).**
- How cancelled, postponed or voided markets settle. **Owner decision: follow Polymarket's rules.**
- Whether one match's three outcome markets are one "event". **Owner decision: follow Polymarket, whose event
  groups a match's markets, so one share cap per match.**
- Terms §5.1 mentions "a minimum number of qualifying trading days"; FAQ [10] and [25] say none for the 10K.
  Terms §5.1 also says the current published parameters control, so the FAQ value is used.
