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
| T0 | **fail** | 933 | 5585 | -0.0036 | -0.0051 | -0.0022 | - |
| T1 | **pass** | 933 | 5546 | 0.0025 | 0.0020 | 0.0030 | - |
| T2a:copy_all | **no_skilled_set** | 0 | 0 | not available | not available | not available | - |
| T2a:momentum | **pass** | 887 | 5311 | 0.0550 | 0.0445 | 0.0651 | - |
| T2a:price_level | **fail** | 933 | 5585 | -0.0220 | -0.0321 | -0.0114 | - |
| T2b | **fail** | 933 | 15375491 | 0.0003 | -0.0001 | 0.0007 | - |

Verdict counts: fail 3, no_skilled_set 1, not_available 0, pass 2, underpowered 0

### Test details

- **T0**
  - dropped_null_rows: 0
  - input_rows: 5585
  - power: effect 0.0500, mde 0.0459, n 933, underpowered no
  - rule: mean > 0 and bootstrap lower bound > 0
- **T1**
  - dropped_null_rows: 0
  - input_rows: 5546
  - power: effect 0.0500, mde 0.0459, n 933, underpowered no
  - rule: mean(model - matched random) > 0 and bootstrap lower bound > 0
- **T2a:copy_all**
  - baseline_dropped_rows: 0
  - baseline_input_rows: 0
  - model_dropped_null_rows: 0
  - power: effect 0.0500, mde 0.0459, n 933, underpowered no
  - reason: baseline has no decisions (skilled set empty on the test months)
- **T2a:momentum**
  - baseline_dropped_rows: 0
  - baseline_input_rows: 3656
  - baseline_only_matches: 0
  - model_dropped_null_rows: 0
  - model_only_matches: 46
  - paired_baseline_rows: 3656
  - paired_matches: 887
  - paired_model_rows: 5311
  - pairing: per-match weighted mean edge_settle; model minus baseline; matches present in both only
  - power: effect 0.0500, mde 0.0459, n 933, underpowered no
  - rule: mean > 0 and bootstrap lower bound > 0
- **T2a:price_level**
  - baseline_dropped_rows: 0
  - baseline_input_rows: 3903
  - baseline_only_matches: 0
  - model_dropped_null_rows: 0
  - model_only_matches: 0
  - paired_baseline_rows: 3903
  - paired_matches: 933
  - paired_model_rows: 5585
  - pairing: per-match weighted mean edge_settle; model minus baseline; matches present in both only
  - power: effect 0.0500, mde 0.0459, n 933, underpowered no
  - rule: mean > 0 and bootstrap lower bound > 0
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
| book | 1574 |
| book_partial | 1 |
| conservative_fallback | 4010 |
| unfilled | 0 |
| Total decisions | 5585 |
| Filled | 5585 |
| Conservative fallback | 4010 |
| Fallback rate (conservative fallback / filled) | 0.7180 |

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
