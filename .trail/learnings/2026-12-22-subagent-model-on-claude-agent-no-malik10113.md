---
title: "Subagent model on claude-agent"
author: Malik10113
date: 2026-12-22
branch: master
cost: { minutes: 5, tokens: 1111 }
id: l-d71c75f1
scope: repo
status: active
src: agent
touches:
  - AGENTS.md
  - opencode.jsonc
---

Owner correction: when the parent model runs on the claude-agent provider, launch every DeepSeek-pinned subagent role (explore, general, recon, implementer, reviewer) with model claude-agent/haiku#high. opencode.jsonc cannot pin a model per parent provider, so the rule lives in AGENTS.md section 11 and the parent passes it explicitly on each launch.
