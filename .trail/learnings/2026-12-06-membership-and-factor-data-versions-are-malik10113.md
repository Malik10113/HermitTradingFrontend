---
title: membership and factor data versions are different namespaces
author: Malik10113
date: 2026-12-06
branch: master
cost: { minutes: 25 }
id: l-4a52eb77
scope: repo
status: active
src: agent
touches:
  - scripts/copy_trade_portfolio.py
  - tests/data/test_copy_trade_portfolio_runner.py
---

The Experiment C membership artifact's data_version (sha256:044734f0...) fingerprints the panel sources with the walk_forward_cohorts_v3 builder token over tape, settlement, lifecycle, results and markets. factor_data_version() fingerprints the event-frame inputs with trader_factors_v2 over tape, results, markets and lifecycle. The two hashes can never be equal. Do not treat their difference as staleness, and do not rebuild the panel to chase the factor version: Cohort A is frozen by the Stage 1 feasibility registration and a rebuild on unchanged inputs reproduces the same panel version. The portfolio runner now compares the artifact to the frozen Stage 1 pin (data.membership_artifact_data_version) and records both observed and expected versions.
