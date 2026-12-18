# Session master — 2026-12-19 · test-suite speed

## Goal

Make the merge gate `scripts/test_domains.sh --all --jobs auto` finish in ≤ 300 s on the 6-core box
(it took 1032 s at the end of C4), so the next objective's verification loop is fast. Run as a
`/parallel` run (`run-1218-testspeed`, base `f7f9ac1`), subagents on `claude-agent/haiku#high`.

## What shipped

| Commit | Change |
|---|---|
| `a644f42` | TESTING.md / CHANGELOG: `stats_mc` gate docs |
| `08e157e` | `stats_mc` marker on 8 planted-parameter Monte Carlo items (v1 coverage ×3, heterogeneous null, p_skilled, exact coverage ×3); 20k binned-vs-exact perf on a 6×3 mu/tau sub-grid (118 s → 13 s each) |
| `eace382` | r4 null population 400→150 wallets, max_lots 200→60 (claims unchanged) |
| `187ccc1` | FactorsPage test uses `user.paste` (2.5 s → 0.6 s; was flaking at the 5 s timeout under load) |
| `851fc18` | `test_domains.sh`: `-m "not stats_mc"` everywhere except `--slice`; `--with-stats`; `--changed` stats gate; per-domain `took Ns` |
| `eb98900` | `skill_bayes`: `_em` hoist and batched `_em_pi_exact` inits (bit-identical); linear-domain `_pi_ll_exact` with logaddexp fallback (≤ 6.6e-16 rel); `tests/data/test_edge_skill_bayes_parity.py` |
| `7cd02c3` | Review fix tests-001: full-grid 20k parity kept under `stats_mc` |
| `69c8f63` | Review fix tooling-001/002/003/006: test-only skill_bayes changes run the files unfiltered; gate skipped under `--fast`; gate timing; negative tests |

## Decisions

| Decision | Why | Alternative rejected |
|---|---|---|
| Monte Carlo coverage tests leave the default gate (`stats_mc`) | 2,700 of 3,228 CPU-s; slowest single test 433 s exceeds the 300 s target alone | Fewer seeds / smaller N (weakens the claim); per-seed xdist split (≈285 s, no margin) |
| Linear-domain `_pi_ll_exact` | Owner allowed ~1e-16 drift with parity tests | Bit-identity only |
| No concurrent frontend in `--all` | Saves ~30 s only; load caused the FactorsPage flake | — |

## What was measured

- Profile (base): one pytest invocation 801 s wall, 3,228 s summed; `--all` 1032 s.
- `--all --jobs auto` after: 195 s (data 112, frontend 35, api 21, tooling 18, engine 6, indicators 3), green, e2e skipped.
- `stats_mc` gate (`-m stats_mc -n auto`): 549 s, 5 passed, 3 xfailed (exact coverage 247–299 s; v1 coverage 117–138 s, was 203–297 s).
- Full-grid 20k parity: 2 passed, ~51 s each.
- Reviews (3 shards): APPROVE; majors tests-001 and tooling-001/002/003 fixed. Accepted minors: semantics-001..005, tests-002..009, tooling-004/005/007.

## Open questions

- Exact coverage tests are still ~250–300 s each: `_em_pi_exact` is elementwise-bound at ~1000 iterations per init. A faster update would need a different algebraic form and would break bit-identity.
- `test_exact_fit_recovers_planted_pi_and_mu` (~7 s) is a recovery test still in the default gate (tests-003).

## Next step

Start a fresh session for the next objective. Use `--all --jobs auto` as the gate (~3 min). Run `--slice edge-stats --jobs auto` (or `--all --with-stats`) only when `skill_bayes` or its tests change; `--changed` does this automatically.
