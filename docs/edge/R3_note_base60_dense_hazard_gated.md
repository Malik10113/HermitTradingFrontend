# Copy-trade edge evaluation note

> Historical simulation only; not a claim that any strategy is or will be profitable. Net figures are under the stated execution profile.

## Identity

| Field | Value |
|---|---|
| Generated (UTC) | 2026-12-15T00:53:10Z |
| Builder | edge.evaluate.v1 |
| Contracts | edge.contracts.v1 |
| Registration hash | sha256:e3136ee0723c877c23abc4fd5b16a9f9bffe3a675e24a16b67f561a22e136333 |
| Code SHA | b56da2a5d38c2697844bf9071cc0654712d2eb86 |
| Code dirty (tracked files) | no |
| Fee regime | fee_regime.historical_sports_rate evaluated at exec_ts per league; fee per share = rate * a * (1 - a) (target.build_edge_rows) |

## Power

| Quantity | Value |
|---|---|
| MDE per share | 0.0459 |
| Registered effect per share | 0.0500 |
| Status | powered |

## Verdicts

| Test | Verdict | Matches | Decisions | Mean | CI low | CI high | Would be if powered |
|---|---|---|---|---|---|---|---|
| T0 | **not_available** | 0 | 0 | not available | not available | not available | - |
| T1 | **not_available** | 0 | 0 | not available | not available | not available | - |
| T2a:copy_all | **no_skilled_set** | 0 | 0 | not available | not available | not available | - |
| T2a:momentum | **not_available** | 0 | 0 | not available | not available | not available | - |
| T2a:price_level | **not_available** | 0 | 0 | not available | not available | not available | - |
| T2b | **fail** | 933 | 15375491 | 0.0003 | -0.0001 | 0.0007 | - |

Verdict counts: fail 1, no_skilled_set 1, not_available 4, pass 0, underpowered 0

### Test details

- **T0**
  - dropped_null_rows: 0
  - input_rows: 0
  - power: effect 0.0500, mde 0.0459, n 933, underpowered no
  - reason: no acted decision with a settled edge
- **T1**
  - dropped_null_rows: 0
  - input_rows: 0
  - power: effect 0.0500, mde 0.0459, n 933, underpowered no
  - reason: no matched pair with both edges settled
- **T2a:copy_all**
  - baseline_dropped_rows: 0
  - baseline_input_rows: 0
  - model_dropped_null_rows: 0
  - power: effect 0.0500, mde 0.0459, n 933, underpowered no
  - reason: baseline has no decisions (skilled set empty on the test months)
- **T2a:momentum**
  - baseline_dropped_rows: 0
  - baseline_input_rows: 3656
  - model_dropped_null_rows: 0
  - power: effect 0.0500, mde 0.0459, n 933, underpowered no
  - reason: no acted decision with a settled edge
- **T2a:price_level**
  - baseline_dropped_rows: 0
  - baseline_input_rows: 3903
  - model_dropped_null_rows: 0
  - power: effect 0.0500, mde 0.0459, n 933, underpowered no
  - reason: no acted decision with a settled edge
- **T2b**
  - ci_computed: yes
  - ll_market: 0.5517
  - ll_q: 0.5520
  - n_provided: yes
  - per_match_dropped_rows: 0
  - power: effect 0.0500, mde 0.0459, n 933, underpowered no
  - rule: q < market and match-cluster CI upper bound < 0

## Execution

| Exec source | Decisions |
|---|---|
| book | 0 |
| book_partial | 0 |
| conservative_fallback | 0 |
| unfilled | 0 |
| Total decisions | 0 |
| Filled | 0 |
| Conservative fallback | 0 |
| Fallback rate (conservative fallback / filled) | not available |

| Book coverage | Value |
|---|---|
| Start (UTC) | 2026-01-01T00:00:00Z |
| End (UTC) | 2026-10-21T08:22:27Z |
| Staleness limit (s) | 60 |

## Holdout ledger

No reveal recorded for this run.

## Layer and data versions

- base: `sha256:7f4d65e6055fa2f2a7d68e214828704a9ea27cb11dc16515b7c59e0a00f30048`
- baselines: `edge.baselines.v1`
- contracts: `edge.contracts.v1`
- evaluate: `edge.evaluate.v1`
- harness: `edge.harness.v1`
- pipeline: `edge.pipeline.v1`
- play_model: `edge.play_model.v1`
- q_model: `edge.q_model.v1`
- run_models: `edge.run_models.v1`
- spine: `sha256:41165ea952252adfc252934d37564dd96a4cd5817ecb479f6d395384de73e2aa`
- base: `sha256:7f4d65e6055fa2f2a7d68e214828704a9ea27cb11dc16515b7c59e0a00f30048`
- features: `{'base60': 'var/edge/features/base60/6431ed5214eb23d1', 'base60_dense': 'var/edge/features/base60_dense/310d74afbc71eb11'}`
- skill_dir: `var/edge/skill/bb3c450b6893a39e`

Rendered from the manifest only; no value is computed here.
