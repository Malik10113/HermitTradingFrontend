# Session master — 2026-12-06 stop-only exit policies with portfolio reporting

## Goal

Close the gap left by Stage 4: its wallet-exit comparison had no protective
stop, so the portfolio diagnostic had no stop variant and `risk_to_stop` never
applied there. Stage 2 already covered stop/take pairs, so this study tests
**stop-only** policies (no take) on both wallet anchors and reports realised
drawdown and utilisation on common entries.

## Gate

One indivisible atom: the registration must be frozen before the run, and the
runner, artifact and note share one output. Gate condition 1 failed (fewer than
two independently mergeable atoms), so no worktree dispatch. `defer` was not
active; implemented directly.

## Finding

On Cohort A the protective stop does what a stop is for: it lowers realised
drawdown in every cell. At 30 s it also reduces the net loss when layered on
the mirrored first sell; at 10 s the net effect is roughly neutral. On the hold
anchor, smaller stops usually cost net.

| Cohort A cell | No stop | Best stop result |
| --- | --- | --- |
| 30 s `first_sell` | net −4,568.17, DD 9,116.13 | 5 % stop: net −2,796.23, DD 3,137.01 |
| 10 s `first_sell` | net −7,972.16, DD 9,953.65 | 20 % stop: net −6,624.86, DD 6,861.27 |
| 30 s `hold` | net −888.32, DD 7,988.06 | 20 % stop: net −984.16, DD 5,119.39 |

Cohort B (hindsight) is mixed: stops improve net at 30 s, but the 20 % stop
raises drawdown there. It is reported separately and never pooled.

No claim: descriptive common-entry contrast, no hypothesis test, no
multiplicity correction, no fee model, equity realised only. Peak utilisation
rises with stops (earlier exits free slots and the equity denominator falls),
which is a capacity observation, not risk reduction.

## Shipped

| Path | Role |
| --- | --- |
| `docs/copy_trade_stop_policy_preregistration_2026-12-06.json` | frozen registration, `sha256:5b227e52…6154` |
| `docs/COPY_TRADE_STOP_POLICY_PREREGISTRATION_2026-12-06.md` | policies, execution, comparison, limits |
| `backend/data/copy_trade/stop_policy.py` | policy validation, engine run, common entries, portfolio mapping |
| `scripts/copy_trade_stop_policy.py` | pinned deterministic runner + note, `--note-only` |
| `tests/data/test_copy_trade_stop_policy.py` | 10 offline tests |
| `tests/groups.json` | new `stop-policy` group |
| `docs/COPY_TRADE_STOP_POLICY_RESULTS_2026-12-06.md` | results |
| `docs/COPY_TRADE_EXIT_POLICY_RESULTS_2026-12-05.md` | Stage 4 links the follow-up |

## Decisions

| Decision | Why | Rejected |
| --- | --- | --- |
| Stop-only, no take | Isolates the protective exit from Stage 2's pairs | Re-running the Stage 2 grid |
| `first_fill_past` | Honest marketable-stop fill | Mixing `trigger_limit` unfilled cases into the headline |
| Two wallet anchors | Separates the stop effect from the mirrored exit | One anchor only |
| 10 s and 30 s | Stage 3 and Stage 4 references; bounds runtime | All seven delays |
| Common-entry portfolio metrics | Removes entry-selection differences from drawdown | Each policy's own sample |
| Reuse the Stage 4 cohort/inventory plumbing | Same engine path; `first_sell_none` reproduces Stage 4's 10,597 / 9,211 counts | Re-implementing cohort loading |
| No formal test | Descriptive, pre-specified contrast | Inventing significance |

## Measured

- Eight policies x 2 delays x 2 cohorts, exit 0 in about two minutes; two
  reruns produced byte-identical JSON and note.
- Common entries: A 8,906 at 10 s and 8,881 at 30 s; B 1,258 and 1,284.
- Cross-check: `first_sell_none` fills 10,597 at 30 s and `hold_none` 9,211,
  matching Stage 4's all-entry counts exactly.
- `--group stop-policy` 10 passed; `--all` green (`data indicators engine api
  frontend tooling`, exit 0, `e2e` skipped as unconfigured).

## Limits

- Fees null; realised equity only; common entries do not remove every
  liquidity interaction.
- Percentage stops fixed at entry; low-priced tokens can clamp to the tick.
- The study does not test `risk_to_stop` sizing at portfolio level; that needs
  its own sizing arm.

## Follow-ups (new registrations)

- `risk_to_stop` sizing with a stop width, reported through the same portfolio
  metrics.
- Marked equity (last-trade marks) would change the drawdown denominator.
- Fees remain unavailable; no model is invented.

## Session boundary

This objective is complete after the docs push. Start a fresh session for a
different research question.
