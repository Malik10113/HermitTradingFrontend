# Markout direction model — pre-registration v2 (2026-12-09)

> Supersedes `docs/COPY_TRADE_MARKOUT_DIRECTION_PREREGISTRATION_2026-12-09.md`, which was **not run**.
> v1 required `price_delta_60s`, `spread_proxy` and `maker_share_token_30m`; the panel
> (`copy_trade_panel.v1`) has none of them, and substituting a different feature under the same
> registration would have been a different experiment wearing the registered name. The executor
> stopped before implementation, so **no direction result has been seen**; this v2 is written before
> the model is fitted and changes only the feature list and the unit definition.

## Question (unchanged)

Among cohort A taker fills, can the **sign of the 30 s markout** be predicted from pre-fill public
state?

## Design

- Universe: cohort A taker fills with non-null `markout_bp_30s`.
- Label: `1` when `markout_bp_30s > +1 bp`, `0` when `< −1 bp`; `|markout| ≤ 1 bp` dropped as
  indeterminate.
- Model and split: unchanged from v1 — L2 logistic regression, `C = 1.0`, 200 iterations,
  standardisation fitted on the training fold, walk-forward over the last 6 months with ≥ 2,000
  positives, pooled out-of-fold scores, deterministic zero start.

## Features (exactly the panel's columns, unit stated)

| Feature | Panel column | Unit |
|---|---|---|
| trailing flow, 60 s | `flow_60s_usd` | USD, **that wallet's own** signed BUY notional |
| trailing flow, 300 s | `flow_300s_usd` | USD, that wallet's own |
| fills in 60 s | `fills_60s` | count, that wallet's own |
| seconds since previous fill | `secs_since_prev_fill` | seconds, that wallet |
| trailing maker share | `maker_share_trailing` | fraction of that wallet's fills in the prior 30 **days** (null under 10 prior fills) |
| entry price | `exec_price` | probability |
| first print after the fill | `m0_price` | probability |
| phase | `phase` (stable code) | categorical |
| time to kickoff | `time_to_kickoff_s` | seconds |
| league | `league` (top 8 one-hot, rest `other`, fitted on the training fold) | categorical |

The v1 wording implied a **token-level cohort** flow; the panel measures **per-wallet** flow. The
per-wallet definition is the one a copier can actually observe about the wallet it follows, so it is
adopted here explicitly rather than quietly.

Dropped relative to v1, with no replacement: `price_delta_60s`, `spread_proxy`,
`maker_share_token_30m`. Their absence weakens the momentum and liquidity context and is recorded as
a limitation, not patched with a proxy.

## Acceptance (unchanged from v1, fixed before fitting)

- **Directional** if pooled out-of-fold AUC ≥ 0.55 **and** Spearman between decile index and decile
  mean markout ≥ 0.8 **and** the top decile's mean markout exceeds the overall mean with a 5%
  stationary block-bootstrap interval (block 20, 2,000 resamples, seed 20261209) excluding zero.
- **Not directional** otherwise; no threshold search follows.

## Limits

Case-control-free here (all labelled fills are used), but cohort A was selected with hindsight, the
tape is whole-second, and no cost is applied — this asks whether direction is predictable, not
whether acting pays.
