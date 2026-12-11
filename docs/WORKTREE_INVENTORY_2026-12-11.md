# Stale registered worktrees: inventory

Read-only inventory; nothing was removed.

- Date: 2026-12-11
- Master: `4bc4d6068ac3877c8348a302e8578205ba95e319` (4bc4d60)
- Scope: the 26 registered worktrees named `1127-1958-*`, `1204-1120-*` and `1209-*`, plus the main checkout `/root/HermitTradingFrontend` (flagged "other"). Worktree `1211-2019-f4-e1` (current session) is excluded.

## Commands used

Run from `/root/HermitTradingFrontend` unless noted. Each command bounded by `timeout 60`.

- `git worktree list --porcelain`: worktree set and HEADs.
- `git branch --show-current` in each worktree: branch name (empty means detached).
- `git rev-list --left-right --count master...H`: behind (left) and ahead (right) against master.
- `git -C <W> status --porcelain --untracked-files=all`, with `__pycache__`, `.pyc`, `node_modules` and `.venv` lines removed: tracked changes are lines not starting with `??`; untracked are lines starting with `??`.
- `git cherry -v master H`: `+` = commit not on master by patch identity; `-` = equivalent commit already on master.

Classes:

- `NOTHING-UNIQUE`: zero `+` commits, zero tracked changes, zero untracked files.
- `UNIQUE-COMMITS`: one or more `+` commits, no local changes.
- `LOCAL-CHANGES`: no `+` commits, one or more tracked or untracked changes.
- `UNIQUE-COMMITS+LOCAL-CHANGES`: both (no worktree in this set).

## Summary

| Worktree | Branch | HEAD | Behind / ahead vs master | Unique (`+`) commits | Equivalent on master (`-`) | Tracked changes | Untracked | Class |
|---|---|---|---|---|---|---|---|---|
| HermitTradingFrontend (other) | master | 4bc4d60 | 0 / 0 | 0 | 0 | 0 | 0 | NOTHING-UNIQUE (main checkout, not a candidate) |
| 1127-1958-f1-e1 | pll/1127-1958/f1-e1 | 3e41863 | 517 / 0 | 0 | 0 | 5 | 1 | LOCAL-CHANGES |
| 1127-1958-f1-e2 | pll/1127-1958/f1-e2 | 3e41863 | 517 / 0 | 0 | 0 | 6 | 0 | LOCAL-CHANGES |
| 1127-1958-f1-e3 | pll/1127-1958/f1-e3 | d3c458a | 517 / 1 | 1 | 0 | 0 | 0 | UNIQUE-COMMITS |
| 1127-1958-f2-e1 | pll/1127-1958/f2-e1 | 3e41863 | 517 / 0 | 0 | 0 | 5 | 0 | LOCAL-CHANGES |
| 1127-1958-f2-e2 | pll/1127-1958/f2-e2 | 3e41863 | 517 / 0 | 0 | 0 | 2 | 0 | LOCAL-CHANGES |
| 1127-1958-f2-e3 | pll/1127-1958/f2-e3 | 3e41863 | 517 / 0 | 0 | 0 | 2 | 0 | LOCAL-CHANGES |
| 1127-1958-f3-e1 | pll/1127-1958/f3-e1 | 3e41863 | 517 / 0 | 0 | 0 | 9 | 0 | LOCAL-CHANGES |
| 1127-1958-f3-e2 | pll/1127-1958/f3-e2 | 3e41863 | 517 / 0 | 0 | 0 | 3 | 0 | LOCAL-CHANGES |
| 1127-1958-f3-e3 | pll/1127-1958/f3-e3 | 3e41863 | 517 / 0 | 0 | 0 | 3 | 0 | LOCAL-CHANGES |
| 1204-1120-f1-e1 | pll/1204-1120/f1-e1 | 76bd9bf | 282 / 1 | 0 | 1 | 0 | 0 | NOTHING-UNIQUE |
| 1204-1120-f1-e2 | pll/1204-1120/f1-e2 | 9b07c6d | 282 / 1 | 0 | 1 | 0 | 0 | NOTHING-UNIQUE |
| 1204-1120-f1-e3 | pll/1204-1120/f1-e3 | 4e53031 | 282 / 1 | 0 | 1 | 0 | 0 | NOTHING-UNIQUE |
| 1204-1120-f1-e4 | pll/1204-1120/f1-e4 | 80ffc15 | 282 / 1 | 0 | 1 | 0 | 0 | NOTHING-UNIQUE |
| 1204-1120-f1-e5 | pll/1204-1120/f1-e5 | 4f72da4 | 282 / 1 | 0 | 1 | 0 | 0 | NOTHING-UNIQUE |
| 1204-1120-f1-e6 | pll/1204-1120/f1-e6 | 6533bf4 | 277 / 1 | 0 | 1 | 0 | 0 | NOTHING-UNIQUE |
| 1204-1120-f1-e7 | pll/1204-1120/f1-e7 | 7aef92b | 277 / 1 | 0 | 1 | 0 | 0 | NOTHING-UNIQUE |
| 1204-1120-f1-e7b | pll/1204-1120/f1-e7b | ab79cdb | 275 / 1 | 0 | 1 | 0 | 0 | NOTHING-UNIQUE |
| 1204-1120-f1-fix1 | pll/1204-1120/f1-fix1 | 75ead9f | 274 / 1 | 0 | 1 | 0 | 0 | NOTHING-UNIQUE |
| 1204-1120-f1-fix2 | pll/1204-1120/f1-fix2 | 304ae3e | 273 / 1 | 0 | 1 | 0 | 0 | NOTHING-UNIQUE |
| 1204-1120-f1-fix3 | pll/1204-1120/f1-fix3 | aedbc32 | 272 / 1 | 0 | 1 | 0 | 0 | NOTHING-UNIQUE |
| 1204-1120-f1-fix4 | pll/1204-1120/f1-fix4 | b73adcc | 270 / 1 | 0 | 1 | 0 | 0 | NOTHING-UNIQUE |
| 1209-f2 | pll/1209/F2 | 29bea5a | 161 / 1 | 0 | 1 | 0 | 0 | NOTHING-UNIQUE |
| 1209-f3 | pll/1209/F3 | 998773e | 149 / 1 | 0 | 1 | 0 | 0 | NOTHING-UNIQUE |
| 1209-r2 | pll/1209/R2 | a4bc122 | 149 / 1 | 0 | 1 | 0 | 0 | NOTHING-UNIQUE |
| 1209-w1 | pll/1209/W1 | ed6acde | 156 / 1 | 0 | 1 | 0 | 0 | NOTHING-UNIQUE |
| 1209-w2 | pll/1209/W2 | e2ac2dc | 154 / 1 | 0 | 1 | 0 | 0 | NOTHING-UNIQUE |

Totals for the 26 old worktrees: 17 NOTHING-UNIQUE, 1 UNIQUE-COMMITS, 8 LOCAL-CHANGES.

Each NOTHING-UNIQUE worktree has one commit ahead of master by count, and that commit's patch is already on master (`-` line in `git cherry`).

## Detail (classes other than NOTHING-UNIQUE)

Status paths are from `git status --porcelain --untracked-files=all`. `M` = modified, `A` = staged addition, `??` = untracked. All lists are complete (each has 9 or fewer entries).

### 1127-1958-f1-e1 (LOCAL-CHANGES, 5 tracked + 1 untracked)
- `M` backend/data/readmodel.py
- `M` backend/data/sources.py
- `M` backend/data/versions.py
- `M` tests/data/test_readmodel.py
- `M` tests/data/test_versions.py
- `??` tests/data/test_sources.py

### 1127-1958-f1-e2 (LOCAL-CHANGES, 6 tracked)
- `M` backend/data/bars.py
- `M` backend/data/lifecycle.py
- `M` backend/data/settlement.py
- `M` tests/data/test_bars.py
- `A` tests/data/test_books.py
- `M` tests/data/test_lifecycle.py

### 1127-1958-f1-e3 (UNIQUE-COMMITS, no local changes)
- `+` d3c458a test(indicators): add golden fixtures for all 10 v1 indicators and clean up parity tests

### 1127-1958-f2-e1 (LOCAL-CHANGES, 5 tracked)
- `M` backend/engine/rule_strategy.py
- `M` backend/engine/signals.py
- `M` backend/rules/schema.py
- `M` tests/engine/test_rule_strategy.py
- `M` tests/engine/test_signal_cache.py

### 1127-1958-f2-e2 (LOCAL-CHANGES, 2 tracked)
- `M` backend/engine/analytics.py
- `M` backend/engine/runner.py

### 1127-1958-f2-e3 (LOCAL-CHANGES, 2 tracked)
- `M` backend/api/routes.py
- `M` backend/api/services.py

### 1127-1958-f3-e1 (LOCAL-CHANGES, 9 tracked)
- `M` frontend/src/api/normalise.test.ts
- `M` frontend/src/api/normalise.ts
- `M` frontend/src/components/results/HoldoutPanel.test.tsx
- `M` frontend/src/components/results/HoldoutPanel.tsx
- `M` frontend/src/components/results/ResultsDrawer.test.tsx
- `M` frontend/src/components/results/ResultsDrawer.tsx
- `M` frontend/src/components/results/TradeTable.test.tsx
- `M` frontend/src/components/results/TradeTable.tsx
- `M` frontend/src/hooks/useRun.ts

### 1127-1958-f3-e2 (LOCAL-CHANGES, 3 tracked)
- `M` frontend/src/components/MarketBar.tsx
- `M` frontend/src/components/PriceChart.tsx
- `M` frontend/src/components/StrategyRail.tsx

### 1127-1958-f3-e3 (LOCAL-CHANGES, 3 tracked)
- `M` frontend/src/pages/PresetsPage.test.tsx
- `M` frontend/src/pages/WorkspacePage.test.tsx
- `M` frontend/src/pages/WorkspacePage.tsx

## Candidates for removal (owner decides)

These 17 worktrees are NOTHING-UNIQUE: no commit missing from master by patch identity, no tracked changes, no untracked files. The main checkout is not a candidate.

- 1204-1120-f1-e1 (`pll/1204-1120/f1-e1`)
- 1204-1120-f1-e2 (`pll/1204-1120/f1-e2`)
- 1204-1120-f1-e3 (`pll/1204-1120/f1-e3`)
- 1204-1120-f1-e4 (`pll/1204-1120/f1-e4`)
- 1204-1120-f1-e5 (`pll/1204-1120/f1-e5`)
- 1204-1120-f1-e6 (`pll/1204-1120/f1-e6`)
- 1204-1120-f1-e7 (`pll/1204-1120/f1-e7`)
- 1204-1120-f1-e7b (`pll/1204-1120/f1-e7b`)
- 1204-1120-f1-fix1 (`pll/1204-1120/f1-fix1`)
- 1204-1120-f1-fix2 (`pll/1204-1120/f1-fix2`)
- 1204-1120-f1-fix3 (`pll/1204-1120/f1-fix3`)
- 1204-1120-f1-fix4 (`pll/1204-1120/f1-fix4`)
- 1209-f2 (`pll/1209/F2`)
- 1209-f3 (`pll/1209/F3`)
- 1209-r2 (`pll/1209/R2`)
- 1209-w1 (`pll/1209/W1`)
- 1209-w2 (`pll/1209/W2`)
