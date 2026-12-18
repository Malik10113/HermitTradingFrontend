---
title: "--all gate excludes stats_mc Monte Carlo tests; 1032 s to 195 s"
author: Malik10113
date: 2026-12-18
branch: master
cost: { minutes: 75, tokens: 1064 }
id: l-d01805f2
scope: repo
status: active
src: agent
touches:
  - scripts/test_domains.sh
  - pyproject.toml
  - tests/data/test_edge_skill_bayes.py
  - tests/data/test_edge_skill_bayes_exact.py
  - tests/data/test_edge_skill_bayes_perf.py
  - backend/data/copy_trade/edge/skill_bayes.py
---

The planted-parameter Monte Carlo tests in tests/data/test_edge_skill_bayes*.py were 2,700 of 3,228 CPU-s and one test alone was 433 s, so no xdist width could reach --all <= 300 s. Owner decision 2026-12-19: they carry the stats_mc marker and leave --all/--domain/--group/--module/--changed (-m 'not stats_mc', combined with 'not slow' under --fast, because pytest honours only the last -m). --slice edge-stats and --with-stats include them; --changed on skill_bayes source runs an extra -m stats_mc gate, on test-only changes it runs the files unfiltered (data does not own those test files). Do not mark new fast tests stats_mc and do not 'restore' them to --all. --all is now ~195 s (data 112 s). The 20k binned-vs-exact parity runs on a sub-grid in --all and on the full grid under stats_mc. _pi_ll_exact is now linear-domain (owner-approved, <=6.6e-16 rel, pinned by test_edge_skill_bayes_parity.py); _em and _em_pi_exact are bit-identical to before. Exact coverage tests are still ~300 s: _em_pi_exact is elementwise-bound at ~1000 iterations per init.
