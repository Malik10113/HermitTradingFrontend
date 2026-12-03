# Session master — adaptive-q 1/3/5 fragility + strategy tape recon (2026-12-03)

## 1. Objective

Execute the last handoff's first action
([`EXPERIMENT_B_ADAPTIVE_Q_TO_STRATEGY_HANDOFF_2026-12-03.md`](EXPERIMENT_B_ADAPTIVE_Q_TO_STRATEGY_HANDOFF_2026-12-03.md) §9):

1. **A** — a post-hoc, explicitly unregistered fragility check of the stored
   1/3/5 adaptive-q result, frozen before the numbers were produced.
2. **C's read-only recon** — map wallet fills to `(condition, token,
   settlement)` for the future strategy backtest.

The handoff's rule held: A decides whether a strategy is worth building. It
does not. B/C were not started.

## 2. Status

**DONE — A says stop before B/C.** The raw 1/3/5 headline is concentrated in
one month and small cohorts. The tape recon note exists and gates a future
strategy spec. No adaptive-q run, grid, warm-up, registration or backtest was
changed or added.

## 3. Commits

| Commit | What landed |
|---|---|
| `47d971d` | Frozen fragility spec (post-hoc, before the numbers) |
| `29483eb` | Strategy tape recon note |
| `edb4cb6` | Fragility script + tests + result note + CHANGELOG |
| `f7020a8` | Review fixes: raw + winsorized cuts, per-month gate, tests |
| `11f056a` | Recon note reference/provenance corrections |
| `f16182c` | Fragility note pinned to the hardened run |
| `9d0e470` | Fragility run provenance + cache-version wording |
| this commit | Session master + trail learning |

## 4. Fragility result (post-hoc, not registered)

Data version `sha256:044734f0…808c5a`; 18 evaluation months, 12 with a
non-null paired difference. The raw primary mean is `32.20` pp (sd `60.50`,
NW lag-1 t `1.98`), but it is not a stable monthly rate:

| cut | n | mean pp | sd pp | t | power |
|---|---:|---:|---:|---:|---:|
| primary raw | 12 | 32.20 | 60.50 | 1.98 | 0.36 |
| primary winsorized 1/99 | 12 | 18.04 | 19.56 | 2.81 | 0.84 |
| `cohort_size >= 20` raw | 6 | 9.02 | 15.32 | 1.82 | 0.13 |
| `cohort_size >= 20` winsorized | 6 | 8.55 | 11.32 | 2.47 | 0.24 |
| drop-largest (`2026-01`) | 11 | 15.65 | 20.20 | 2.20 | 0.63 |

`2026-01` alone contributes `214.31` pp. The 18-month cohort-size median is
`14.5` (five months below 10 members, four zero-pool); the 12 primary months
have median `19.5`, none below 10. The four pooled bounds are reported in the
note. This is arithmetic on existing data, not a verdict; no profitability or
significance claim.

**Recommendation:** stop before B/C. Any resumption is a new pre-registered
question with its own spec hash, data version and holdout.

## 5. Tape recon (read-only)

[`EXPERIMENT_B_STRATEGY_TAPE_RECON_2026-12-03.md`](EXPERIMENT_B_STRATEGY_TAPE_RECON_2026-12-03.md)
maps the event contract, token/settlement rule, joins, monthly coverage and
blocking gaps. It records the stale event cache, the absence of an authoritative
settlement timestamp, the missing-settlement failure mode, the YES/NO
orientation assumption, zero-notional fills and the price-basis mismatch. It
chooses no strategy expression and contains no backtest result.

## 6. Verification

- `scripts/test_domains.sh --all` green (`data indicators engine api frontend
  tooling`; e2e skipped by operator default).
- Fragility heavy run: exit 0, `144.9 s` / `7.13 GiB` in the review-fix
  worktree; canonical rerun `185.5 s` / `7.61 GiB`. Reproduction gate: all 18
  membership sizes exact and all 12 per-month raw differences within `0.10` pp;
  mean/sd/t within the frozen tolerances.
- Clean-context review: wave 1 `BLOCK` (1 blocker: winsorized cuts; 4 major),
  fixed in `f7020a8`; wave 2 `APPROVE` (0 blocker, 0 major, 2 minor, both
  fixed in `9d0e470`).
- `trail check`: no conflicts; 14 worth-a-look notes, none a real conflict.

## 7. Accepted risks / open work

- Unpinned tests: settings rejection, panel-vs-artifact data-version abort,
  `_reproduces` sd/t failure, `>=20` same-bounds equality, missing gap outcome.
  The arithmetic is pinned; these are failure-mode gaps, not wrong results.
- The fragility artifact is gitignored under `var/factors/`; the note carries
  the numbers and the command.
- The tape recon counts were measured with read-only scans and are not a
  committed query/fixture; the note says so.
- B (wallet-level within-month estimator) and C (strategy backtest) remain
  unimplemented by design, because A says stop.

## 8. Next

Start a fresh session. Do not resume B/C on this result. If a new question is
worth the data, write a new frozen spec with a new hash first; keep the tape
recon note as the input contract and rebuild the event cache against the current
bundle data version.
