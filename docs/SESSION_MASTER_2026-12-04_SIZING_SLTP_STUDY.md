# Session master — copy-trade sizing + stop/take study (2026-12-04)

## Objective

Implement `docs/COPY_TRADE_SIZING_SLTP_HANDOFF_2026-12-04.md` end to end:
point-in-time sizing and stop-loss/take-profit exits for the copy-trade
backtest, comparing `trigger_limit` with `first_fill_past`, without future data.

The five owner questions were left blank in the handoff; the frozen defaults
A/A/A/A/A were used and recorded in the registration:

- sizing: fixed stake + fixed fraction + risk-to-stop;
- priority: stop → take → wallet sell → settlement;
- fixed stop/take, full exit only;
- no single headline delay (0 s upper bound, 30 s conservative reference);
- no price band in the primary study.

## Delivered

| Commit | What |
|---|---|
| `826e865` | frozen registration JSON + human note + canonical hash; shared contracts |
| `ae8e190` | `backend/data/copy_trade/sizing.py` + unit tests |
| `12c0fbc` | `backend/data/copy_trade/exits.py` + unit tests |
| `ba094d3` | `backend/data/copy_trade/selection.py` + unit tests |
| `d9ae462` | `backend/data/copy_trade/sltp.py` engine, runner, integration tests |
| `d39e0cf` | result note `docs/COPY_TRADE_SIZING_SLTP_RESULTS_2026-12-04.md` |
| `bc0afd3` | review fixes: baseline candidate, 30 s note table, unresolved bankroll, limit fill, window guard |

Generated, not committed:

- `var/factors/copy_trade_sizing_sltp.json` — 108,832,443 bytes, 1,722
  configs, deterministic across reruns after dropping `provenance`;
- `var/factors/copy_trade_sizing_sltp_note.md` — byte-identical to the
  committed result note.

Registration hash:
`sha256:b71a78bfe9764dab94225df7a7b209ffd9cb085df92071e08629ede6e41e23bb`.
Artifact provenance: `bc0afd3` (the run was repeated on the clean committed
tree after the fix).

## Verification

- `uv run pytest tests/data/test_copy_trade_contracts.py tests/data/test_copy_trade_sizing.py tests/data/test_copy_trade_exits.py tests/data/test_copy_trade_selection.py tests/data/test_copy_trade_sizing_sltp.py -q` — all green.
- `scripts/test_domains.sh --domain data` — green.
- `scripts/test_domains.sh --all` — `passed=data indicators engine api frontend tooling; skipped=e2e` (operator skip), `blocked=none failed=none`.
- Full study: 19:22 wall, 3.87 GiB peak RSS, exit 0.
- Determinism: second run byte-identical after dropping `provenance`; the note
  renderer output equals the committed note.
- Clean-context review R1 (`e29ad66..d39e0cf`): WARN, 2 major, 5 minor. R2
  (`d39e0cf..bc0afd3`): PASS; all requested fixes present and tested.
- `trail check`: no conflicts.

## Results in one paragraph

At the conservative 30 s reference, every prior-month selection
(`rolling_1m` and `expanding`) is negative for Cohort A; the in-sample
`full_sample` upper bound is modestly positive only for `first_fill_past` and
negative for `trigger_limit`. Cohort B is a hindsight set and shows positive
cells, but it is not a tradeable selector. No result is described as
profitable, significant, effective or tradeable. The result note reports every
pair and both fill models; fees are `null`, never zero.

The selection pool includes the wallet-only no-SL/TP baseline as
`Pair(None, None)` after review; the reference table now uses the registered
30 s delay.

## Accepted risks

- A partial exit whose remainder is unresolved still books the full position's
  `raw_proceeds - entry_cost`; only full-unresolved positions use the zero rule.
  No committed cell has this shape (all 42 unresolved are baseline cells).
- Cash capacity for an unresolved position is not released; the total-open-cost
  cap binds first in the committed data.
- `render_note` hardcodes the 30 s heading and reference block rather than
  reading the registration's `conservative_reference_seconds`.
- A protective exit whose walk crosses `window_end` is discarded wholesale
  (no partial in-window truncation) and has no counter; the test pins this.
- The 4-worker merge order is not unit-tested; the two full reruns were
  byte-identical, which is empirical evidence only.
- The artifact is ~104 MiB and only reproducible with an ~20 min run against
  the sibling tape and panel cache.

## Next steps

- Next objective handoff: `docs/COPY_TRADE_VOLATILITY_TREND_HANDOFF_2026-12-04.md`
  (volatility/trend-aware exits + wallet-behavior replication).
- If the owner wants the partial-unresolved and cash-release edges closed, add
  tests and a new registration; do not edit this one.
- Consider a `--note-only` CI check that the committed note equals
  `render_note(artifact)`; the artifact itself remains untracked.
- Start a fresh session for any new research objective; this session's context
  is at its handoff boundary.
