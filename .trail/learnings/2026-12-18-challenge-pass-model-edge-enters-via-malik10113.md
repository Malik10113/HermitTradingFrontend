---
title: "challenge pass model: edge enters via optional stopping"
author: Malik10113
date: 2026-12-18
branch: master
cost: { minutes: 1, tokens: 1654 }
id: l-c770b6c7
scope: repo
status: active
src: agent
touches:
  - backend/data/copy_trade/edge/skill_bayes.py
---

Programme pivoted from wallet skill to funded-challenge pass modelling because ranking wallets by settled profit cannot separate skill from luck at 2-3 bets per wallet (profit is 75-300x noisier than closing-line value), and top-wallet persistence is null in our v4 run and in outside studies. For a challenge, optional stopping gives P(pass) ~ (L + O + e*S)/(T + L + O): O is expected overshoot below the floor on failure, S total stake, e net edge per dollar. So with e<0 minimise stake (bold play), never overshoot the target, and expect firm caps (per-event shares, risk per trade, entry bands, unrealistic-sizing voids) to bound O. Zero-edge ceiling L/(T+L); a simulator must report a convention grid because the breach inequality alone moved one FP 10K cell 42.6% -> 29.3%. Skill measurement should use price (CLV), not outcomes. Do not model cross-account hedging; firms ban it.
