---
title: Shard reviews so fixes start before the review ends
author: Malik10113
date: 2026-12-06
branch: master
cost: { minutes: 40 }
id: l-3060afa9
scope: repo
status: active
src: agent
touches:
  - ".opencode/skills/parallel/references/protocol.md"
  - ".opencode/skills/parallel/references/reviewer-brief.md"
  - ".opencode/skills/parallel/SKILL.md"
---

A whole-diff reviewer serialises the run: it returns once, so every fix waits for the slowest full read and each finding pays a fresh dispatch. Shard the review by feature plus one semantics shard (registrations/contracts), freeze the reviewed HEAD, and dispatch one fix atom per shard as soon as that shard's blocker/major findings validate; the other shards keep reading. Reviewers run the shard's --group tests, never --domain or --all; the master owns the integration gate. Keep docs and minors out of the fix loop and re-review only the fix diff. In the 1206-1507 run review/fix cycles were roughly 50-70 of 164 minutes; overlap removes the wait for the slowest read and lets contract findings fix first. Helper: review_shards.mjs plan|findings.
