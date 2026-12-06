# Session master — 2026-12-06 Stage 3 entry filters and portfolio reporting

## Goal

Complete two diagnostic research features on the frozen copy-trade matrix: Stage 3
entry filters (price bands and point-in-time wallet ROI, tested one family at a
time with expanding and full-sample selection) and portfolio reporting (realised
equity, drawdown, utilisation, concurrency and daily returns). Both are
historical simulation output only: no profitability claim, no order placement,
no fee estimate and no engine change.

## What shipped

| Path | Role |
|---|---|
| `backend/data/copy_trade/entry_filter_contracts.py` | frozen band ids, edges and display labels |
| `backend/data/copy_trade/entry_filters.py` | band matrix, expanding/full-sample selection, Newey–West paired test, condition-clustered interval |
| `backend/data/copy_trade/portfolio.py` | realised equity path, drawdown against base and peak, event-tick utilisation, concurrency, daily returns |
| `docs/copy_trade_entry_filter_preregistration_2026-12-06.json` + `.md` | frozen Stage 3 registration, `sha256:be0d9f5d…d5ae3` |
| `docs/copy_trade_portfolio_preregistration_2026-12-06.json` + `.md` | frozen portfolio registration, `sha256:7bb227c6…31c2d` |
| `scripts/copy_trade_entry_filters.py` | Stage 3 runner, atomic JSON + note, `--note-only` |
| `scripts/copy_trade_portfolio.py` | portfolio runner, atomic JSON + trade parquet + note, `--allow-stale-membership`, `--note-only` |
| `docs/COPY_TRADE_ENTRY_FILTER_RESULTS_2026-12-06.md` | Stage 3 results |
| `docs/COPY_TRADE_PORTFOLIO_RESULTS_2026-12-06.md` | portfolio results |
| `tests/data/test_copy_trade_entry_filter_contract.py`, `…_entry_filters.py`, `…_entry_filters_runner.py` | offline contract, library and runner tests |
| `tests/data/test_copy_trade_portfolio_preregistration.py`, `…_portfolio.py`, `…_portfolio_runner.py` | offline registration, library and runner tests |
| `scripts/test_domains.sh` | Stage 3 and portfolio paths routed to the `data` domain (`e1bef7e`) |

Landed commits: `6d613ff`, `73e3acd`, `5c38d12`, `1016c94`, `7a98020`
(entry filters); `5d93067`, `7d16238`, `d319aed`, `580e599`, `3612c78`,
`f42908f` (portfolio).

## Decisions

| Decision | Why | Alternative rejected |
|---|---|---|
| Filter only on `signal_price` and point-in-time `wallet_settlement_roi` | Both are known at or before the decision instant | Filtering on `entry_price_bucket` or `copy_entry_vwap`, which are post-delay outcomes |
| Five fixed wallet-ROI buckets; exclude `wallet_insufficient_history` | The expanding wallet history is the only point-in-time score; an excluded row is not a zero | Using post-signal wallet behaviour or filling missing history |
| `expanding` selects a month only when prior months hold at least 10 closed trades and positive cumulative net; the first month is `insufficient_prior` | Chronological selector with an explicit history floor | Selecting on the same month it trades, or ignoring the row minimum |
| `full_sample` is reported as an in-sample upper bound | It uses the whole period, so it cannot be a real-time selector | Presenting full-sample as the decision rule |
| One family at a time; no band combinations | Keeps the registered multiplicity family honest and avoids a combinatorial search | Testing combinations without a new registration |
| Cluster intervals by `condition_id`; paired test by month | Trades in one market share an outcome; monthly net is the chronological unit | Treating trades as independent, or pairing on rows |
| Holm within `family × cohort × delay`, not across all 42 cells | This is the registered family | Grid-wide correction invented after seeing results |
| Equity is realised only: base capital plus closed-trade net | The tape has no continuous mark; an unrealised value would be invented | Marking open positions to the last trade |
| Report drawdown against both base capital and running peak | The two denominators answer different questions; neither replaces the other | A single drawdown percentage |
| Sample utilisation at every entry and exit event tick, using the post-event state | An entry-only tick can be the true peak; exit-only sampling understated it | Sampling only at exits |
| `risk_to_stop` is `not_applicable` | `first_sell` carries no stop price, so there is no stop distance to size against | Reporting a zero-PnL cell or inventing a stop |
| Stale membership fails closed unless `--allow-stale-membership` | The membership file's own data version is older than the current factor inputs; the reader must see that | Silently using stale cohorts or rebuilding them in place |

## What was measured

Test gates:

- Entry filters: 68 passed across the contract, library and runner suites after
  the final fix; portfolio: 69 passed across the registration, library and
  runner suites after the final fix.
- `scripts/test_domains.sh --domain data --fast`: passed for both features, no
  failures; the only pytest skips were the pre-existing opt-in `HTF_SLOW` and
  `HTF_INTEGRATION` gates. A full `--all` run is not recorded in this session.

Runs and artifacts:

- Stage 3 full run: exit 0 in ~11 s, 42 cells, 85,057 Stage 1 rows; artifact and
  note byte-identical across reruns. `copy_trade_entry_filters.json`
  `6080bf48ed194489dd7a04c3fdac8425f2b4142b159eb2be1768333ecc006a1c`, note
  `6a6707990bcf8cb3bd37861b7b61fcad330b9d53ddb60b255f67169722a93e14`.
  Factor data version and Stage 1 data version
  `sha256:73c737dd9b7085dce03ecc7c25d60422c5eb81f302554fe8324653e13d1ba3c2`;
  Stage 1 trade parquet 85,057 rows,
  `sha256:d6802c4534402643ae634275085141102fec307c412add9adc359d90ae4f5ba1`.
- Portfolio full run: exit 0 in ~12–22 s across revisions, 4 evaluable cells
  plus 2 `risk_to_stop` `not_applicable`, 24,368 trade rows; JSON, parquet and
  note byte-identical across reruns. `copy_trade_portfolio.json`
  `226b4cd84620305a17ea7ce0b25106e24d00fd7a5c648f2ec493b0b1169f6beb`, note
  `ffd65d4f985e7f4771a6e0296a652e721c4612e5350f6b4f479b984660460a2e`,
  trades parquet
  `6f2fa9896a96a1a4c80e32c916dcca3a3a3a13608133268c2ca3870b97318592`.
  Membership `var/factors/walkforward_consistency.json` data version
  `sha256:044734f0ce390844356a68730eaa27bbaab7e424297e50b022c01e8aca808c5a`
  (file SHA-256 `b47d4999…`) is older than the factor version; the artifact
  records `membership_stale: true` and the run used
  `--allow-stale-membership`.
- Artifact bytes include `generated_from.code_version`, so a rerun on a
  different commit stamps a different hash even when the cells are unchanged;
  reruns from the same commit are byte-identical. The Stage 3 results doc now
  quotes the master rerun at `f42908f` (`6080bf48…`).

Findings:

- Stage 3, cohort A at 30 s: nothing is Holm-significant in either view. The
  largest band (`wallet_roi` `0% <= ROI < 20%`) holds about 85 % of rows and
  tracks the baseline; `price_band` `0.50 <= p < 0.75` is negative at every
  delay (−7,054.74 USD at 30 s) and is the only cohort-A 30 s cluster interval
  excluding zero (`[-4.17, -0.04]` per trade).
- Corrected p-value example: at 10 s, `price_band` `0.75 <= p < 0.90` has a
  full-sample Holm p of 0.04897 but an expanding Holm p of 0.9464 once the test
  pairs only the months the expanding path selected. Five full-sample values
  are below 0.05; only two survive the expanding correction, both `price_band`
  at 10 s (`0.00 <= p < 0.10` 0.01717, `0.90 <= p <= 1.00` 0.01894). Neither
  repeats at a neighbouring delay and neither is corrected across the 42-cell
  grid.
- Portfolio: cohort A `fixed_stake` ends at 92,962.22 USD (−7.04 % of base),
  max drawdown 9,070.19 USD (9.07 % of base, 8.90 % of peak), peak utilisation
  11.12 %, time-weighted mean 0.90 %, peak concurrency 100; `fixed_fraction`
  is within 19 USD of those figures. Cohort B `fixed_stake` (hindsight) ends at
  100,910.75 USD (+0.91 %), max drawdown 5,837.86 USD, peak utilisation
  15.11 %. Fees are null throughout.

## Review verdicts

- Round 1: **BLOCK** on both features. Entry filters: the expanding p-value was
  the full-sample p; zero-resolved groups reported 0.00; band labels
  contradicted the implemented edges; cohort B + expanding was accepted by the
  library; bootstrap constants were not forwarded; there was no runtime
  registration pin or Stage 1 freshness check; small p-values were rounded to
  zero. Portfolio: peak utilisation sampled exits only; membership provenance
  was unchecked; the note claimed sizing pins the runner did not apply;
  `risk_to_stop` was rejected by the parser instead of reported; non-positive
  equity intervals were hidden; fractional timestamps were truncated; output
  paths were unconstrained; the base-capital default was unasserted.
- Fix wave: `1016c94` (entry filters: selected-month pairing, null nets,
  display labels, cohort/mode gate, bootstrap forwarding, registration pin,
  Stage 1 freshness, p precision) and `3612c78` (portfolio: event-tick
  utilisation, membership provenance and fail-closed override, sizing pins,
  `risk_to_stop` cell, skipped-interval counter, timestamp validation, `var/`
  output constraint, base default).
- Round 2: **BLOCK** on the remaining items. Entry filters: a zero-resolved
  baseline still summed to 0.00 and the Stage 1 data version was not verified.
  Portfolio: the doc claimed every cap and the bankroll were pinned, but only
  three sizing values and the fill model were checked; the model constants and
  `max_position_fraction` / `signal_notional_fraction` could drift.
- Fix wave: `7a98020` (null baseline, Stage 1 version check, doc hashes) and
  `f42908f` (all six caps, both bankroll aliases and the three sizing values
  pinned before simulation).
- Final review: **PASS**. Accepted low risks: a malformed local portfolio
  artifact can raise `KeyError` instead of a clean reject; the entry-filter
  artifact kept schema `copy_trade_entry_filters_v1` while renaming two source
  keys, so `--note-only` on an older artifact exits on a `KeyError`.

## Open questions

- **Stale membership.** Rebuild `walkforward_consistency.json` and rerun the
  portfolio to see whether the cohorts move. Answerable with
  `uv run python scripts/walkforward_consistency.py` followed by a default
  portfolio run; blocked only by runtime.
- **Grid-wide multiplicity.** The two surviving 10 s price-band p-values are
  corrected only within their cell and do not repeat at a neighbouring delay.
  A pre-registered grid-wide correction or an out-of-sample replication would
  answer whether either is real; doing it after seeing the matrix would be a
  new registration, not an edit.
- **Marked equity.** Does marking open positions to a defensible price deepen
  the drawdown materially? The tape has no continuous mark, so this needs a
  registered mark source such as the last trade or quote, and a new
  registration.
- **Fees.** The tape has no fee column. Any fee model is a new registration and
  would change every net figure; it must not be retrofitted to these artifacts.
- **`risk_to_stop`.** It stays `not_applicable` until an exit policy carries a
  stop price; sizing against a stop cannot be tested on `first_sell`.
- **Filter combinations.** The registration tests one family at a time, so a
  band that looks flat alone may interact with another. A combination study
  needs its own multiplicity plan.

## Follow-up: feature test groups

- `tests/groups.json` plus `scripts/test_groups.py` add a `--group` mode to
  `scripts/test_domains.sh`; `--changed` and `--module` prefer a group and fall
  back to the domain mapping for every ungrouped path. Groups are seeded for
  `entry-filters` and `portfolio`.
- Measured: the data domain `--fast` run is 164 s; `--group entry-filters` is
  3.6 s and `--group portfolio` 1.8 s. `--all` remains the 206 s pre-push gate.
- Accepted risk: a stale group can under-select. The tooling suite validates
  that every listed file exists, that no path appears twice, and that shared
  engine modules stay ungrouped; `--all` remains mandatory before push.

## Follow-up: sharded review

- `/parallel` review is now sharded into semantics, docs and per-feature
  shards (`scripts/review_shards.mjs plan`). A shard's validated blocker or
  major starts its fix atom immediately while the other shards keep reviewing;
  findings are JSONL, deduped and routed by `review_shards.mjs findings`.
- Reviewers run the shard's `--group` tests, never the domain; `--all` stays
  the master's integration gate. Each fix is re-reviewed on its own diff only.
- Measured: 13 new node tests, tooling 53 tests, `--all` green. Accepted risk:
  a shard can under-select if its file list is stale; the semantics shard and
  the master's `--all` gate cover the contract and integration layers.

## Next step

Start a fresh session to rebuild the stale membership artifact and rerun the
portfolio, which removes the one known provenance caveat from the completed
diagnostic.

> Corrected 2026-12-06 (`docs/SESSION_MASTER_2026-12-06_MEMBERSHIP_PROVENANCE.md`):
> the membership artifact is the frozen Experiment C file and is current for
> its own `walk_forward_cohorts_v3` source set. It is not stale; the earlier
> guard compared it to the `trader_factors_v2` factor namespace. Do not rebuild
> it — Cohort A is frozen by the Stage 1 registration.

## Session boundary

Both objectives are complete and the artifacts and docs are on `master`. Do not
extend this session's recon or executor context: start a fresh session for the
membership rebuild and rerun, for a grid-wide or held-out entry-filter
replication, or for a marked-equity or fee registration.

Audit trail: `/tmp/opencode/parallel/1206-1507/` (ledger, briefs, reports,
fix-wave artifacts).
