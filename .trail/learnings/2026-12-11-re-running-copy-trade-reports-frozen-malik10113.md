---
title: "Re-running copy-trade reports: frozen-input guard, HTF_VAR hard links, volatility memory"
author: Malik10113
date: 2026-12-11
branch: master
cost: { minutes: 150, tokens: 28337 }
id: l-1bda2ce3
scope: repo
status: active
src: agent
touches:
  - scripts/copy_trade_entry_filter_grid.py
  - scripts/copy_trade_risk_sizer.py
  - scripts/copy_trade_sizing_model.py
  - scripts/copy_trade_volatility_trend.py
  - backend/config.py
---

Learned while re-running the 16 bannered results docs on 2026-12-11 (run 1211-0324).

- entry_filter_grid, risk_sizer (both registrations) and sizing_model refuse to run when their upstream trade rows or stage-3 hash differ from the hash pinned in the frozen registration. After the audit fixes the entry-filter trades changed (87,404 rows against 85,057 published), so these four cannot be re-measured without an amended registration that pins the new input hash. That is the owner's protocol decision. Do not bypass the guard or feed the old published trades to new code.
- The factor data version hashes paths relative to VAR_DIR. A re-run that points HTF_VAR at a scratch dir must hard-link the inputs (symlinks change the hash) and must include lifecycle/match_lifecycle.parquet, or the version will not match the registrations (0016d922… instead of 73c737dd…). Outputs must resolve under ROOT/var because of the output guard. The --settlement override is refused unless it equals config.SETTLEMENT_PATH.
- copy_trade_volatility_trend.py was OOM-killed when other agents shared the 11 GB box. Alone with --workers 2 it took 2,835 s at 4.6 GB peak RSS. sizing_sltp peaks around 4.6 GB too. Run them one at a time, with nothing else heavy running.
- The re-run moved feasibility and price band, which COPY_TRADE_AUDIT_RERUN_2026-12-10.md had said would not move. Treat that doc's no-move claim as superseded.
