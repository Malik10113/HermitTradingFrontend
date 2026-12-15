---
title: "skill two-group model: skilled-only tau makes skilled a dispersion group"
author: Malik10113
date: 2026-12-15
branch: pll/1215-0301/F7-DOC
id: l-882fc789
scope: repo
status: active
src: agent
touches:
  - backend/data/copy_trade/edge/skill_bayes.py
---

In the two-group empirical-Bayes skill fit, letting tau differ between the skilled and dispersion groups let the skilled group absorb wallet dispersion: mu-hat stayed at 1e-6 in every month (variant r4_skill_v2, var/edge/r4/ad4bc0952c437847). Fix: a common tau for both groups and mu >= 0.01 per share (one tick), run as the counted variant r4_skill_v2b. Check the skilled group's mu-hat is not at the floor before reading pi as skilled share.
