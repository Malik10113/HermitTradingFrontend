---
title: kickoff picture rows share delay_s with numeric delays; join on delay_label
author: Malik10113
date: 2026-12-15
branch: pll/1215-0301/F7-DOC
id: l-b6445a28
scope: repo
status: active
src: agent
touches:
  - backend/data/copy_trade/edge/market_picture.py
  - backend/data/copy_trade/edge/attribution.py
---

Picture rows for the kickoff instant carry delay_s values that can equal a numeric response delay (e.g. 60 s), so joining picture rows to response rows on delay_s pairs kickoff rows with the wrong delay. Join on delay_label (PICTURE_KICKOFF_LABEL = kickoff vs numeric labels). Fixed in attribution ledger (3ed4244, 'ignores the kickoff picture row'); the same join must be checked in any new reader.
