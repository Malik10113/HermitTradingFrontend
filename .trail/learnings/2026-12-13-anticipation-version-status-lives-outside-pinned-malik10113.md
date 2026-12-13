---
title: anticipation version status lives outside pinned registrations
author: Malik10113
date: 2026-12-13
branch: master
cost: { minutes: 1, tokens: 1189 }
id: l-fa520364
scope: repo
status: active
src: agent
touches:
  - docs/COPY_TRADE_ANTICIPATION_STATUS.md
  - "scripts/copy_trade_anticipate.py#REGISTRY"
---

Anticipation pre-registrations (v2-v5) are sha256-pinned in scripts/copy_trade_anticipate.py REGISTRY/REGISTRY_V5; editing one, even to add a 'superseded' banner, makes the runner refuse it. So version status (superseded, not run, stale DRAFT banners on v3/v4) is kept in docs/COPY_TRADE_ANTICIPATION_STATUS.md, not in the registration files. Default registration became v5 in 79d004a; artifacts from then on carry code_sha/code_dirty (null when git fails). trail check flags the status doc as 'brings back published registration' - a false positive, it edits none.
