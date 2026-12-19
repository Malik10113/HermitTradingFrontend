---
title: 2025 tape and lifecycle carry two hindsight defects; edge2 gates both
author: Malik10113
date: 2026-12-19
branch: master
cost: { minutes: 1, tokens: 1438 }
id: l-7f580a29
scope: repo
status: active
src: agent
touches:
  - "backend/data/challenge/edge2/inputs.py#lifecycle_plausibility"
  - "backend/data/challenge/edge2/inputs.py#market_decided_keys"
  - backend/data/challenge/edge_map.py
---

Found while running edge2 on 2025 kickoffs (measured 2026-12-19, read-only). (1) match_lifecycle: of 874 matches with kickoff year <= 2025, 177 have actual_end - actual_kickoff outside 100..180 min (170 at 0 min, at impossible clock times such as epl-ars-ast-2025-01-18 kicking off 2025-01-19 04:55 UTC) and 8 have a kickoff date more than 1 day from the key date. Almost every match before 2025-04 fails (2024-10/11 and 2025-02: 0 plausible), so an expanding window over 2024-10..2025-12 effectively starts training in 2024-12 with 4 matches and scores 2025-04, 05, 08..12. (2) trader_tape_events: 73 of the 694 remaining matches (28 in 2025-09, 34 in 2025-10) have a kickoff YES price >= 0.97, always on the eventual winner (73/73), with trades at 0.999 hours before the recorded kickoff (e.g. lal-sev-bar-2025-10-05 home leg). Post-result prices are labelled pre_match, which is hindsight. edge2 drops both (inputs.lifecycle_plausibility, inputs.market_decided_keys with DECIDED_KICKOFF_PRICE 0.97). C3 v1 edge_map and older 2025 copy-trade work did not gate either, so their 2025 pre-match and timing numbers include these rows. The root cause (keyEvents wallclock vs backfill, and tape timestamps in 2025-09/10) is not diagnosed. Do not undo the gates to recover sample size.
