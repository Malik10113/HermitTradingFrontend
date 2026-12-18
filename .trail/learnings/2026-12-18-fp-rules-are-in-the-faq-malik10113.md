---
title: FP rules are in the FAQ JSON-LD
author: Malik10113
date: 2026-12-18
branch: master
cost: { minutes: 27, tokens: 141630 }
id: l-e8484379
scope: repo
status: active
src: agent
touches:
  - docs/challenge/firms/fundingpredicts_10k.json
  - docs/challenge/firms/sources/fundingpredicts_2026-12-18/SOURCES.md
---

fundingpredicts.com/faq hides answers from a plain render (accordion), which is why the first research pass recorded FP rules as uncaptured or third-party. All 88 Q&A are in the page's FAQPage JSON-LD (<script type=application/ld+json>); fetch with curl and parse that instead of re-searching third-party sites. The terms PDF is at /legal/terms-and-conditions.pdf. FP 10K's time limit is 30 days plus a conditional 15-day extension (the 45 on /purchase is the extended maximum). The FAQ fee table's 0.75% sports peak contradicts FP's own worked example at rate 0.05; it is treated as a typo. Owner decisions 2026-12-18: open positions are valued at the bid, Polymarket's published fee is correct, and Polymarket conventions apply where FP is silent.
