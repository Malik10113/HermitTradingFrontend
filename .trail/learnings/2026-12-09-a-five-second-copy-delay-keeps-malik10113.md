---
title: A five-second copy delay keeps about a third of the 30 s move
author: Malik10113
date: 2026-12-09
branch: master
id: l-c698100e
scope: repo
status: active
src: agent
touches:
  - backend/data/copy_trade/capture.py
---

On cohort A taker fills, capture ratio at a 30 s horizon is 0.358 [0.091, 0.534] at a 5 s delay and 0.332 [0.186, 0.472] at 15 s: roughly two thirds of the wallet's forward move is gone before a copy can execute five seconds later. Two traps: (1) a pre-registration that lets d=0 into a 'highest lower bound' rule is degenerate, because capture equals raw at d=0 and its interval has zero width; exclude d=0 explicitly. (2) the panel's VWAP columns are a single-signal upper bound (each walk consumes nothing), which is right for measurement and wrong for portfolio simulation, which must use the shared print pool.
