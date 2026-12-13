---
title: "Copy-trade re-registration (run 1211-2019): v2 registrations, overlay rule, settlement filter, capture v2"
author: Malik10113
date: 2026-12-13
branch: master
cost: { minutes: 1, tokens: 3016 }
id: l-2a4b16fd
scope: repo
status: active
src: agent
touches:
  - scripts/copy_trade_risk_sizer.py
  - scripts/copy_trade_sizing_model.py
  - scripts/copy_trade_entry_filter_grid.py
  - backend/data/copy_trade/capture.py
  - scripts/copy_trade_capture.py
  - backend/data/copy_trade/volatility.py
---

Decided 2026-12-11..13 (owner):
- Re-measuring a guarded copy-trade report after upstream input changes = a new *_v2_<date>.json registration pinning the new trade sha/rows (and, for the grid, the stage-3 artifact sha and survivor set), with a supersedes block; v1 keeps refusing new data. Grid v2 pins all 16 Stage-3 survivors the unchanged rule yields on 87,404 rows (was 2); post-selection, so its holdout is not independent.
- volatility.estimate_volatility returns None (not 0.0) for sigma_logit/realized_component/sigma_price with < 2 observations. Risk sizer must then apply the registered 'missing sigma uses overlay 1.0' (whole overlay, as risk_sizer.risk_overlay already did), counted as sigma_missing_overlay_defaulted; skipping those signals (tried on 2026-12-12) contradicted the frozen registration and was reverted.
- Sizing model keeps the settlement filter (_settled_before, commit ba84c6a): 2026-01 has only 4,065 settled training rows < 5,000, so v2 evaluates 2026-02..08; v1's 2026-01 used unsettled trades. Recorded as an erratum in the v2 md; JSON unchanged (digest pinned).
- Capture split-sample selection (deferred in the 2026-12-10 A9 learning) is now implemented as capture v2 (--spec v2): delay 0 excluded, 30 s not a candidate (no (30,30) cell), months numbered over distinct months present (gaps take no number, partial months count), even positions choose, odd report; usable test on the REPORT interval.
- Registration-text errata go in the .md; never edit a JSON whose digest a script pins. Copy-trade studies have no holdout ledger (the only one is backtest-only, backend/jobs/state.py record_reveal), so reveal counts live in the results docs.
