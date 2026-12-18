---
title: "C4 challenge optimiser: strict-breach oracle and books staleness scope"
author: Malik10113
date: 2026-12-18
branch: master
cost: { minutes: 1, tokens: 919 }
id: l-a65061b7
scope: repo
status: active
src: agent
touches:
  - tests/data/test_challenge_optimiser_acceptance.py
  - backend/data/challenge/optimiser.py
  - "backend/data/books.py#_files"
---

Zero-edge ceiling L/(T+L) holds only for inclusive breach on a fee-free lattice; under strict breach the floor moves one lattice step (risk 100: gamblers_ruin_pass(5,11); risk 200: (3,6)). The first C4 acceptance oracle asserted the ceiling for strict too and blocked a correct executor; check against the step-shifted closed form instead. books.py was deliberately NOT given a 60 s staleness or 6 h quiet-book cap: staleness is enforced per fill in backend/engine/execution.py:715 and a quiet cap would contradict AGENTS 7.1 (stale -> Conservative); only _files' month window was widened to include the month after the event (in-play past month end). C4 edge is a scenario input until C3 exists; never pass an estimated edge in.
