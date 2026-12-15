# Copy-trade edge evaluation note

> Historical simulation only; not a claim that any strategy is or will be profitable. Net figures are under the stated execution profile.

## Identity

| Field | Value |
|---|---|
| Generated (UTC) | 2026-12-15T00:12:53.543241Z |
| Builder | edge.evaluate.v1 |
| Contracts | edge.contracts.v1 |
| Registration hash | sha256:758d6765d6cbc6ee4c260b5f32af13e5447f50d65e5e942ef462c4dbbcfb6ab4 |
| Code SHA | e0e995ff170be93bf720ece7f58d4441e8b97d71 |
| Code dirty (tracked files) | no |
| Fee regime | fee_regime.historical_sports_rate(exec_ts_s, league); per-share fee = rate * a * (1 - a) |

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
| T2b | **not_available** | 933 | 0 | not available | not available | not available | - |

Verdict counts: fail 0, no_skilled_set 0, not_available 3, pass 0, underpowered 0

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
- **T2b**
  - power: effect 0.0500, mde 0.0459, n 933, underpowered no
  - reason: log-loss of q or of the market price is missing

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

| Field | Value |
|---|---|
| Universe | polymarket_football_moneyline_big4 |
| Split | 2026-01 |
| Reveal index | 1 |
| Warning | none |
| Variant | r2_skill |
| Recorded (UTC) | 2026-12-15T00:12:53.543241Z |
| Code SHA | 4eb54acf46ba4486cf4f797571826e5d3434d045 |
| Code dirty | no |

## Layer and data versions

- base: `sha256:7f4d65e6055fa2f2a7d68e214828704a9ea27cb11dc16515b7c59e0a00f30048`
- skill: `sha256:bb3c450b6893a39ebb902b4716b2808768f7964b7971ac92889760c7725fd347`
- base_layer: `sha256:7f4d65e6055fa2f2a7d68e214828704a9ea27cb11dc16515b7c59e0a00f30048`
- fixture_map: `{'path': '/root/FundedBetBacktesting/data/events/fixture_map.parquet', 'sha256': 'f3abaac5be31b2a3e3e97835e62f248366ac2a7b0699925f418cf00ef98f5b43'}`
- markets: `{'path': '/root/FundedBetBacktesting/data/polymarket/sii/markets.parquet'}`
- match_events: `{'path': '/root/FundedBetBacktesting/data/events/match_events.parquet', 'sha256': '0ef55b9fa12d432a36098af7812e6879f4d320a126911f98a79f80953fba0ef8'}`
- match_lifecycle: `{'path': '/root/HermitTradingFrontend/var/lifecycle/match_lifecycle.parquet', 'sha256': '4ba0e86cd1a37af7f74b400fcca6cc158241fa7eccbff7c8fedd9f0b137e5f74'}`
- trader_tape_events: `{'path': '/root/HermitTradingFrontend/var/factors/trader_tape_events.parquet', 'sha256': '9840adda6d0788dbeb78b6fb09f906936418450466e3e0825e300262eebff6c1'}`

Rendered from the manifest only; no value is computed here.
