---
title: "DATA_REGISTER.md is render output — hand-added bullets die on the next render"
author: Malik10113
date: 2026-12-01
branch: master
id: l-p0a-register-render-source
scope: repo
status: active
src: agent
touches:
  - docs/data_register.json
  - docs/DATA_REGISTER.md
---

## Decided
- `docs/DATA_REGISTER.md` is generated from `docs/data_register.json` by
  `scripts/data_register.py render`. A bullet added directly to the markdown (as the
  wave-1 docs atom did) is silently deleted by the next render. Register prose belongs
  in the JSON entry's `notes` field (there is no `limitations` key); re-render and keep
  the render idempotent (`git status` clean after a second render is the gate).
- Numbers discipline learned the hard way: pair classifications must state WHICH
  definition the shipped code computes (`tape.wallet_inventory_completeness`,
  ordering-based: 3,622,175 pairs, 2,235,128 no-buy, ≈323,097 both-legs-naked) next to
  any order-independent probe variant (248,160 sells>buys) — the two were mixed in one
  table and the paragraph contradicted its own fill-level total. Every recorded
  derivation command must be bounded (bucketed DuckDB, `memory_limit='4GB'`, <600 s);
  the first recorded one OOMed at 9.4 GB on this 11 GB box.
