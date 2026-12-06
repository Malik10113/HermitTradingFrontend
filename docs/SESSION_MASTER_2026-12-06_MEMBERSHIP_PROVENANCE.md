# Session master — 2026-12-06 membership provenance correction

## Goal

Continue the copy-trade implementation from the Stage 3 / portfolio session. The
handoff named one next step: "rebuild the stale membership artifact and rerun the
portfolio". Investigation showed the premise was wrong, so the session corrected
the provenance guard and reran the portfolio instead of rebuilding a frozen input.

## Finding

`var/factors/walkforward_consistency.json` carries
`data_version = sha256:044734f0…808c5a`, the value pinned for the frozen
Experiment C membership by
`docs/copy_trade_feasibility_preregistration_v2_2026-12-03.json`
(`data.membership_artifact_data_version`). Its file SHA-256 is
`sha256:b47d4999…22e63`, the recorded frozen file.

The portfolio runner compared that version to `factor_data_version()`
(`sha256:73c737dd…1ba3c2`). They are different namespaces:

| Version | Builder token | Inputs |
| --- | --- | --- |
| membership / panel | `walk_forward_cohorts_v3` | tape, settlement, lifecycle, results, markets |
| factor inputs | `trader_factors_v2` | tape, results, markets, lifecycle when present |

Recomputing `_provenance()` on the current inputs reproduced `044734f0…`, so the
panel was current for its own sources. A rebuild would not change it; the default
portfolio run could therefore never pass, and the "rebuild" advice would have
broken the Stage 1 rule that Cohort A is frozen and never recomputed.

## Change

- `scripts/copy_trade_portfolio.py`
  - added `FROZEN_MEMBERSHIP_DATA_VERSION` (`sha256:044734f0…`, sourced from the
    Stage 1 registration);
  - `read_membership_provenance` now compares the artifact to that pin and
    returns `membership_expected_data_version`;
  - the default run passes on the frozen file and fails closed on any other
    membership, naming the Stage 1 pin; `--allow-stale-membership` remains the
    explicit opt-in that records `membership_stale: true`;
  - the note states that the panel and factor version namespaces differ by
    design and quotes the pre-registration instead of calling the file stale;
  - `--note-only` requires the new provenance key.
- `tests/data/test_copy_trade_portfolio_runner.py`: default fixture version is
  the frozen pin; asserts the pin equals the Stage 1 registration value (drift
  guard); stale cases assert the new message; the factor-version difference is
  explicitly not staleness.
- `docs/COPY_TRADE_PORTFOLIO_RESULTS_2026-12-06.md`: provenance section,
  reproducer, hashes and limitations corrected.
- `docs/CHANGELOG.md`: new entry; the prior portfolio entry's stale claim is
  annotated as corrected.
- `docs/SESSION_MASTER_2026-12-06_STAGE3_PORTFOLIO.md`: next-step correction.

## Measured

- `scripts/test_domains.sh --group portfolio`: 70 passed.
- default `uv run python scripts/copy_trade_portfolio.py`: exit 0, 4 evaluable
  cells, 2 `not_applicable`, 24,368 trade rows, `membership_stale: false`.
- a second run reproduced JSON, note and trade parquet byte-for-byte.
- metrics unchanged from the Stage 3 session: cohort A `fixed_stake` final
  92,962.22 USD (−7.04 %), drawdown 9,070.19 USD (9.07 % of base / 8.90 % of
  peak), peak utilisation 11.12 %, time-weighted mean 0.90 %; cohort B
  `fixed_stake` (hindsight) 100,910.75 USD (+0.91 %), drawdown 5,837.86 USD.
- new artifact hashes: JSON `60308616…92f4`, note `c87a596e…27b6`; trades
  parquet unchanged `6f2fa989…8592`.
- `scripts/test_domains.sh --changed --fast`: `group:portfolio tooling`, green.
- `scripts/test_domains.sh --all`: green — `data indicators engine api frontend
  tooling`, exit 0, `e2e` skipped as unconfigured.

## Decisions

| Decision | Why | Rejected |
| --- | --- | --- |
| Compare membership to the frozen Stage 1 pin, not to the factor version | The two versions use different builder tokens and input sets; equality is impossible and meaningless | Treat a namespace difference as staleness |
| Keep `--allow-stale-membership` | A rebuilt or foreign membership must still be reportable, explicitly flagged | Remove the escape hatch and hard-fail every variant |
| Do not rebuild the panel | Stage 1 pre-registers Cohort A as frozen; a rebuild reproduces `044734f0…` on unchanged inputs, so it fixes nothing | Regenerate the membership to chase the factor version |
| Record `membership_expected_data_version` in the artifact | A reader can see both the observed and the pinned value without the source | Store only the observed version |

## Follow-ups

- The Stage 1 `event_frame_requirement` still expects the event-frame sidecar to
  equal `factor_data_version()`; that check is separate and remains valid.
- Results documents from Stages 1–4 quote the factor version and the panel
  version side by side; they are consistent with this correction and were not
  rewritten.
- The earlier Stage 3 session master keeps its historical text with a dated
  correction note; do not extend its context.

## Session boundary

This objective is complete. Start a fresh session for the remaining research
questions (grid-wide multiplicity, marked equity, fees, filter combinations).
Do not reopen the membership-provenance work unless the Stage 1 pin changes.
