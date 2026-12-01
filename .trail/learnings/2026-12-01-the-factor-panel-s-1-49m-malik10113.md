---
title: "the factor panel's 1.49M observation rows are by design"
author: Malik10113
date: 2026-12-01
branch: master
cost: { minutes: 55 }
id: l-22660aac
scope: repo
status: active
src: agent
touches:
  - "backend/data/factors/store.py#_observation_rows"
  - "backend/data/factors/regression.py#fit_factor_regression"
---

The point-in-time panel is 1,250 (snapshot, wallet) pairs, but the regression
panel is 1,485,536 rows: at every one of the 26 checkpoints, every later trade
of that checkpoint's 50-wallet cohort is one observation, and the whale
0x2005d16a... alone contributes ~331k fills.  A "top_k / cohort filter is
missing" diagnosis is wrong; measured with a DuckDB join over the exact
predicate (timestamp > cutoff AND wallet IN cohort) the count matches to the
row.  Do not add an upper time bound to shrink it: that changes the fit.

What actually cost 47s + 1.7 GiB was one Python dict per observation inside
_observation_rows, and another 125s + 4.0 GiB from fit_factor_regression's
per-row loop plus its dict(raw) copy.  Building the rows with a Polars join
(factor block namespaced -- markout_6h is both a factor id and an observation
column, so an unaliased join silently picks the event column) and reading the
design matrix from float64 columns through a small _Rows view cuts the build
to 287s/7.84 GiB -> 156s/3.86 GiB on the production cache with a byte-identical
frame and fit.

Two traps when vectorising this path: CPython's builtin sum() applies Neumaier
compensation to floats, so the composite target must be accumulated with the
same compensation or a singular 28-row fold swings coefficients by 20%; and a
missing factor/control cell is imputed to 0.0 itself, not to the standardized
mean.  Verify a rewrite by diffing the whole fit payload against the old
module on the real 1.49M-row frame, not just on the fixture.
