---
title: "R5 recalibration: fitted beta 0.23-0.39, news kappa still at the 6 h grid edge"
author: Malik10113
date: 2026-12-16
branch: master
cost: { minutes: 1, tokens: 2560 }
id: l-b8c463bb
scope: repo
status: active
src: agent
touches:
  - "backend/data/copy_trade/edge/distortion.py#fit_distortion"
---

Fitting a scale beta >= 0 on the skill prior mean (closed form jointly with gamma) and widening the kappa grid to 21,600 s took the skilled predicted gap from ~0.37 to 0.012-0.021 against realised 0.009-0.014. Quiet/crowd kappa are identified at 6-32 s; news kappa sits at the new maximum in every month (flagged in kappa_at_edge), so treat it as >= 6 h, not an estimate. Each synthetic grid fit costs ~150 s on 21k rows, so its tests are marked slow; real R5 ran 31 min. Zero-row moment types inherit the pooled kappa and are not flagged.
