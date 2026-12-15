---
title: "edge skill: no skilled wallet survives FDR; VAR netting off; 933 test matches"
author: Malik10113
date: 2026-12-15
branch: master
cost: { minutes: 1, tokens: 2062 }
id: l-f9a6a5a9
scope: repo
status: active
src: agent
touches:
  - "backend/data/copy_trade/edge/skill.py#skill_month"
  - backend/data/copy_trade/edge/match_events.py
  - "backend/data/copy_trade/edge/harness.py#power_verdict"
---

R2 found no wallet with q <= 0.10 in any test month (min q 0.275-0.337). In 2026-03, 108 of 19,256 eligible wallets had p <= 0.01, against ~193 expected under the null, so this is a real absence of signal, not the 1/2001 permutation floor. ESPN goal rows already exclude VAR-disallowed goals: netting 'deleted-after-review' lowered final-score agreement from 763/775 to 719, so match_events.NET_DISALLOWED_GOALS defaults to False. ESPN home_score/away_score are null on every row, and publication_latency_s is 30 on every row. The test months hold 940 matches by kickoff month (933 usable), not the plan's ~1,300, so the effect size was amended to 0.05/share before any reveal to be powered (MDE 0.0459).
