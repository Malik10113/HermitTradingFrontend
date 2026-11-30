---
title: Mandatory defer mode restricts orchestrator to pure coordination
author: Malik10113
date: 2026-11-30
branch: master
id: l-9cabe3c2
scope: repo
status: active
src: agent
touches:
  - ".opencode/commands/parallel.md"
  - ".opencode/skills/parallel/SKILL.md"
  - ".opencode/skills/parallel/references/protocol.md"
  - AGENTS.md
  - opencode.jsonc
---

When the user says 'defer' (or 'use <model> for everything except orchestration'), the orchestrator must do orchestration only: no direct repo reads, edits, test runs, commits or pushes. Recon goes to recon/explore; edits, verification, trail notes/checks, commits and pushes go to implementer/general pinned to opencode-go/deepseek-v4.1-flash#high. This is stricter than the default /parallel discipline: skeleton commits, single-atom tasks that fail the gate (Tier B, main checkout), merge resolutions and 1-line verification fixes are all delegated too. Recorded in AGENTS.md section 11, parallel SKILL.md gate + non-negotiables, references/protocol.md Phase 2 and Master discipline, .opencode/commands/parallel.md, and the orchestrator description in opencode.jsonc. No permission denials were added to orchestrator: the rule is instruction-level, not a sandbox, so the agent keeps edit tools but must not use them directly.
