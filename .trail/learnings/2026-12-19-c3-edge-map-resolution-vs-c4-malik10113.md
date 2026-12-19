---
title: C3 edge map resolution vs C4 sensitivity; split and ledger-key decisions
author: Malik10113
date: 2026-12-19
branch: master
cost: { minutes: 1, tokens: 2121 }
id: l-d90cfebf
scope: repo
status: active
src: agent
touches:
  - scripts/challenge_edge_map.py
  - backend/data/challenge/edge_map.py
  - docs/challenge/edge_map_registration.json
  - backend/data/challenge/spreads.py
---

C3 v1 (2025 taker-BUY fills, 1x fee 0.05*p*(1-p), match-cluster bootstrap) gives 95% CIs of roughly +/-5-20c per price x timing cell with ~790 matches, while the C4 edge sweep shows P(pass) moves only 2.2-4.1 pts per 1c of edge; so C3 cannot resolve the edges that matter and 0 cells pass BH q=0.10. Do not feed C3 point estimates into C4 as if they were edges. Decisions that review forced: split by match KICKOFF month (fill-month split put one match in both sets); ledger registration_hash = content hash of the JSON minus status/*_at (file hash let a status edit reset the reveal count); check needs status=registered and validates before record_reveal; stable needs >=3 qualifying months. Half-spread is NOT subtracted from taker BUY prices (fill already crosses); the 0.005 sensitivity is extra friction. 2026 L2 median half-spread is one tick (0.005) in every band; p90 1-1.5c. Dated Polymarket fee is 0 for big-4 before 2026-03-30, so primary uses the current 0.05 rate (owner: fees 1x only, 2x dropped).
