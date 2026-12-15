---
title: quiet-book rule cannot price copy decisions right after a fill
author: Malik10113
date: 2026-12-15
branch: pll/1215-0301/F7-DOC
id: l-a6ffd6a1
scope: repo
status: active
src: agent
touches:
  - backend/data/copy_trade/edge/book.py
  - backend/data/copy_trade/edge/response.py
---

The quiet-book state needs no taker print after the snapshot. A copy decision is taken just after a skilled taker buy, and that buy is itself a print after the last snapshot, so the rule never marks it quiet: R6 priced 0 skilled quiet decisions. Quiet only applies to instants with no print since the last snapshot. Probe: docs/edge/QUIET_BOOK_PROBE.md (in-play snapshots follow prints within 60 s 95-97%, pre-match sparse).
