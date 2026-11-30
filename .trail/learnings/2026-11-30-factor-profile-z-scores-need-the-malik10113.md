---
title: "Factor profile z-scores need the full cohort, not one wallet"
author: Malik10113
date: 2026-11-30
branch: master
id: l-25e2398f
scope: repo
status: active
src: agent
touches:
  - backend/data/factors/compute.py
  - backend/data/factors/store.py
  - backend/data/factors/__init__.py
  - frontend/src/pages/FactorsPage.tsx
  - tests/data/test_factors_store.py
---

A trader profile must standardise its z-scores against the whole active cohort, not the single requested wallet.

Why: get_trader_profile called compute_trader_factors_as_of(..., wallets=[wallet]); compute.py computed each *_z from only the rows it returned, so a one-row cohort had zero spread and every z_score (and contribution = beta * oriented_z) was 0.0. The broken value looked numeric and shipped silently because the existing test only checked shape.

Rule going forward: a "wallets=" argument filters output, never the standardisation population. compute_trader_factors_as_of now computes every active wallet, standardises, then filters; get_trader_profile passes wallets=None and picks the row. Any one-wallet slice test must assert at least one non-zero z_score and contribution, else a degenerate cohort passes.

Related unit trap: max_drawdown is dd/peak in 0..1 but FACTOR_DEFINITIONS said "pct"; fmtPct expects 0..100 while fmtRate multiplies by 100. Its unit is now "ratio", and formatFactorValue routes legacy "pct" fractions through fmtRate.
