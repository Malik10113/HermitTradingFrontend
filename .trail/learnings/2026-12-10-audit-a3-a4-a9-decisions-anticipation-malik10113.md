---
title: "Audit A3/A4/A9 decisions: anticipation positives matched, unfilled stop holds, capture CI labelled only"
author: Malik10113
date: 2026-12-10
branch: master
cost: { minutes: 36, tokens: 202300 }
id: l-94ccafb2
scope: repo
status: active
src: agent
touches:
  - scripts/copy_trade_anticipate.py
  - backend/data/copy_trade/anticipate.py
  - tests/data/test_copy_trade_anticipate.py
  - backend/data/copy_trade/capture.py
  - scripts/copy_trade_capture.py
  - tests/data/test_copy_trade_capture.py
  - backend/data/copy_trade/exits.py
  - tests/data/test_copy_trade_exits.py
  - docs/COPY_TRADE_ANTICIPATION_PREREGISTRATION_V2_2026-12-10.md
  - pyproject.toml
---

## Decided
- A3 (anticipation label leakage): positives must satisfy the negatives' 60 s exclusion (no other cohort fill on the token in [t-60 s, t)); written as pre-registration v2 (`docs/COPY_TRADE_ANTICIPATION_PREREGISTRATION_V2_2026-12-10.md`), schema `copy_trade_anticipation_v2`. v2 asks about isolated fills only.
- A4: `limit_unfilled` holding through a later copied-wallet sell is intended (sizing/SL-TP and stop-policy pre-registrations say an unfilled stop holds to settlement); pinned by `test_limit_unfilled_holds_through_a_later_wallet_sell`.
- A9: label only. `capture.choose_delay` adds `ci_selection = in_sample_selected_max_ci_lo`. The published per-delay table has no selection and the registered pick is always d=0, so no published number moves.

## Tried and ruled out
- A3 by dropping `fills_60s`/`trail_flow_60s`/`secs_since_cohort_fill`: leaves `trail_flow_300s` partly conditioned by the sampling rule and edits a frozen feature list.
- A4 honouring the later wallet sell: contradicts the pre-registration; the headline uses `first_fill_past` anyway.
- A9 split-sample selection now: needs a v2 capture registration (exclude d=0, choose on even months, report on odd); deferred to that registration.

## Watch out
- Any anticipation AUC from v1 sampling (e.g. the 0.93 timing AUC in an earlier learning) is not a measurement of predictability.
