# Funded-challenge pass modelling — engine README

> Research and modelling only. No output here says a challenge, firm, strategy or wallet is or will be
> profitable. Nothing here places orders or touches venue credentials (`AGENTS.md` §2).

## Status and OFF-SPEC

- **OFF-SPEC (declared 2026-12-18).** The challenge engine and firm-rule files are outside `docs/BRIEF.md`.
  The owner confirmed these locations on 2026-12-18 in session chat (the repo holds no written record of it):
  - engine: `backend/data/challenge/` (pure Python, no `nautilus_trader` import);
  - firm rules: `docs/challenge/firms/`;
  - outputs: `var/challenge/` (gitignored, generated).
- **Frozen contracts.** The signatures in `backend/data/challenge/*.py` are frozen at commit `868b532`.
  The docstrings there are the contract. Bodies are filled in by later atoms.
- **Spec.** `docs/SESSION_MASTER_2026-12-18_CHALLENGE_PIVOT.md` (components C1–C6, working loop, open questions).
- **Research.** `docs/research/polymarket_prop_challenges/REPORT.md`.

## Module map

One line per module, taken from the frozen docstrings.

| Module | Role |
|---|---|
| `backend/data/challenge/rules.py` | Frozen dataclasses: `FirmRules`, `Conventions`, `Sourced`, and the `DrawdownKind`, `Breach`, `Monitoring`, `Mark`, `Outcome` literals. |
| `backend/data/challenge/engine.py` | Path simulator (C2): `BetSpec`, `AccountState`, `Policy`, `PathResult`, `SimSummary`, `simulate_path`, `simulate`. Step semantics and limit checks are in its docstring. |
| `backend/data/challenge/policies.py` | Reference policies: `FixedSharesPolicy` (same bet each time) and `TargetCappedPolicy` (lever 1: shares cut so a win lands on the target). |
| `backend/data/challenge/closed_forms.py` | Oracles: `zero_edge_ceiling` (L/(T+L)), `gamblers_ruin_pass`, `taker_fee_usd`. |
| `backend/data/challenge/loader.py` | Firm-rule JSON loader (C1): `load_rules`, `load_conflicts`, `rules_hash`, `RulesError`. |
| `backend/data/challenge/grid.py` | Convention grid (C2 output): `default_convention_grid`, `run_grid`. |
| `backend/data/challenge/optimiser.py` | Policy search (C4): `Candidate`, `SearchSpace`, `candidates`, `search`, `robust_choice`. Signatures are frozen; bodies are pending (F1-E1). |
| `scripts/challenge_optimise.py` | Policy search CLI (C4): `build_parser`, `run`, `main`. Frozen shape; body is pending (F1-E2). See "Policy search (C4)". |

## Firm JSON schema

Each file lives at `docs/challenge/firms/<firm>_<plan>.json`. This copy is from the `loader.py` docstring:

```json
{"schema": "firm_rules_v1", "firm": "...", "plan": "...",
 "fields": {"<FirmRules field>": {"value": ..., "source_url": "...",
            "read_date": "YYYY-MM-DD", "tier": "1P", "note": "..."}},
 "conflicts": [{"field": "...", "values": [...], "sources": [...]}]}
```

Rules for the file:

- Every key in `fields` must be one of the 13 rule-value fields in `RULE_FIELDS` (`loader.py`). `firm`, `plan`,
  `rules_hash` and `sources` are not accepted under `fields`. Any other key is an error (`RulesError`).
- A non-null `value` needs `source_url` and `read_date`.
- `"value": null` means not disclosed (ND). The engine then turns that rule off, and the grid must say so.
  Exception: `max_days: null` does not switch the limit off. The engine applies a hard cap of 10,000 days
  (`HARD_CAP_DAYS` in `engine.py`), and a path that reaches it ends as `timeout`.
- Required fields: `start_balance_usd`, `target_usd`, `max_drawdown_usd`, `drawdown_kind`,
  `drawdown_lock_at_start`, `fee_rate`. A violation raises `RulesError` and names the field.
- `conflicts` lists values that sources disagree on. The loader does not pick one. The grid varies only
  `entry_cap` conflict values (as `entry_cap_override`). The FP 10K file has none: the archived FAQ and terms
  (2026-12-18) settled every earlier conflict.
- Optional top-level `unmodelled_conflicts` (`{"topic", "values", "sources", "note"}`, free-text topic) records
  disagreements that are not `FirmRules` fields (execution environment, minimum trading days, open-position cap).
  Read them with `load_unmodelled_conflicts`; the engine and grid ignore them.
- `tier` uses the research report's tags: 1P (firm or Polymarket first-party), AFF, 3P, IND, USER, CALC, SIM,
  plus `ND` for a field whose source page was only partly captured, so absence is not established.
- Fee collection: the engine charges the fee in cash at entry; FP collects it in shares on buys and in cash
  on sells. The expected cost at the entry price is the same; the variance differs. Logged as a convention.

## Convention axes (grid dimensions)

The `Conventions` dataclass holds the axes that no firm discloses cleanly. Each one is a grid axis because
the research moved results on it.

| Axis | Values | Why it is a grid axis (REPORT.md) |
|---|---|---|
| `breach` | `strict`, `inclusive` | REPORT.md, "Zero-edge math" (SIM): the same rules moved from 42.6% to 29.3% at a $200 stake when only the inequality changed. |
| `monitoring` | `continuous`, `eod` | REPORT.md, conventions table: discrete checks can exceed the continuous ceiling. Firm clocks differ (FP, PolyFundr, Prop Hub). |
| `mark` | `bid` only (default grid) | No firm discloses the open-position mark. **Owner decision 2026-12-18:** value open positions at the worst price (bid) so results are conservative. `mid` and `last` remain available to callers. |
| `fee_multiplier` | 1.0 only (default grid) | **Owner decision 2026-12-18:** Polymarket's published fee is taken as correct; FP's FAQ [26] copies it. The 2× third-party reading is dropped. |
| `entry_cap_override` | `None` or a conflict value | REPORT.md, "Eight firms publish rules" and conventions table: FP's entry cap is 85¢ in its FAQ and 10–90¢ in a third-party reading. |

Mark mapping (`rules.py`, `Mark`): `bid` = price − half_spread; `mid` = price; `last` = the fill price
(price + half_spread, the ask side for a buy). Here `last` is not the last traded price.

The football tape has no realised-fee field, so the published fee cannot be checked against our data; it is
used as stated (owner decision).

Other decisions not stated by FP follow Polymarket (owner decision 2026-12-18): one match's outcome markets
form one "event" for the per-event share cap, and voided or postponed markets settle by Polymarket's rules (not
modelled; see below). The archived first-party sources are in `firms/sources/fundingpredicts_2026-12-18/`.

Policies take an optional `max_risk_usd` (cash at risk per bet, `shares × fill`). FP bans "all-in" and
"outsized single bets" without a number, so this is a scenario parameter the caller sets, not a firm rule.
The CLI spec is `NAME=kind:price:win_prob:shares:bets_per_day[:half_spread[:max_risk_usd]]`.

The time limit can be extended once (`extension_days`, `extension_window_days`,
`extension_requires_breakeven`); the engine takes the extension at the first eligible day end.

Firm-level conventions (drawdown reference and lock, caps, consistency, fee rate) are `FirmRules` fields.
The fill price is the caller's `half_spread` in `BetSpec`.

## Policy search (C4)

`backend/data/challenge/optimiser.py` searches a small set of candidate policies. It reports each one across
the convention grid. This is research only. No output says a policy will pass a challenge.

**What it searches.** Each candidate has five values:

- `kind`: `fixed` or `capped`;
- `price`: the entry price. It must sit inside the firm's entry band (`entry_floor` to `entry_cap`; a missing
  bound means no limit);
- `risk_usd`: cash at risk per bet;
- `bets_per_day`;
- `edge`: a scenario input (see below).

The half-spread is one value for the whole run.

**Candidate to policy.** Shares are `risk_usd / (price + half_spread)`. The same figure is passed as
`max_risk_usd`, so the cash at risk per bet matches the search axis. `fixed` builds `FixedSharesPolicy`.
`capped` builds `TargetCappedPolicy`. The win probability is `price + edge`.

**Running.** Every candidate runs through `grid.run_grid` on every convention cell, with one shared seed.
`search` returns one row per candidate and convention cell.

**Robust choice.** For each edge, `robust_choice` ranks candidates by their worst-case P(pass) over the
convention cells. Ties go to the higher mean P(pass), then the lower risk per bet, then the policy label.
Rank 1 is the robust choice for that edge. The objective is P(pass) only.

**Edge is a scenario.** The C3 edge map is not built. Its pre-registration is still a draft. Until C3 exists,
the default edge is 0. A non-zero edge is a value the caller chooses. No output here estimates a real edge.
The manifest records `edge_basis: "scenario"`.

**Declared, not done:**

- no dynamic programming over account state;
- no edge posterior (C3 is not built);
- no P(paid | pass) term.

**Outputs.** `search.parquet`, `robust.parquet` and `manifest.json` (schema `challenge_optimise_manifest_v1`).
The manifest records `objective: "p_pass"` and a `not_modelled` list. The default output directory is
`var/challenge/optimise/<firm>_<plan>_<rules_hash[:12]>_<space_hash[:12]>/`.

**Example.** The inputs below are illustrative, not recommendations. No result exists yet. The edge defaults
to 0.

```bash
uv run python scripts/challenge_optimise.py \
    --firm docs/challenge/firms/fundingpredicts_10k.json \
    --kind fixed --kind capped \
    --price 0.5 --risk 50 --bets-per-day 1 \
    --seed 20261218
```

## Not yet modelled

These conventions are **not modelled** yet, in the engine, the grid or the policy search. No output here applies
them, so any result for a firm that uses one is incomplete on that point:

- Settlement and LFMP: every share settles at $1 or $0 (`engine.py`); no other settlement convention.
- Live-sports hold: no hold window.
- Daily reset timezone: a day ends when the policy returns `None` or after `MAX_BETS_PER_DAY`. There is no clock.
- Inactivity and minimum-days rules: not modelled.
- Entry-only vs whole-position price band: the engine checks the entry price only. A band on the open position
  is not modelled.
- Voided, cancelled or postponed markets (Polymarket's rules apply in reality; the engine settles every share
  at $1 or $0).
- Maker orders and FP's 30% maker rebate: the engine models takers only.
- Policy search (C4): no dynamic programming over account state. The searched policies are fixed rules.
- Policy search (C4): no edge posterior. The edge is a scenario input until C3 (edge map) is built.
- Policy search (C4): no P(paid | pass) term. The objective is P(pass) only, so payout economics do not
  affect the robust choice.

## Acceptance oracles

The frozen harness is `tests/data/test_challenge_acceptance.py`. Never edit it. Its oracles are gambler's-ruin
closed forms on a dollar lattice and the optional-stopping identity. Test names, as written in the file:

- `test_closed_forms`
- `test_fair_lattice_inclusive_matches_ceiling`
- `test_fair_lattice_strict_breach_shifts_floor_one_step`
- `test_biased_lattice_matches_gamblers_ruin`
- `test_optional_stopping_identity_zero_edge` (parametrised over monitoring)
- `test_fees_are_the_only_drift_for_fair_bets`
- `test_entry_cap_rejects_and_determinism`

The three oracles that check the simulator:

1. **Gambler's ruin.** Unit-step lattice paths must match `gamblers_ruin_pass` within sampling error.
2. **Ceiling.** Zero-edge runs under `continuous` monitoring must not exceed L/(T+L). If one does, treat it as a
   simulator bug until shown otherwise. Under `eod` monitoring, discrete checks can sit above the ceiling
   (REPORT.md, "Zero-edge math", SIM), so that case is not a failure.
3. **Optional-stopping identity.** The harness states it as E[final − start] equals the sum of per-bet expected
   value. For fair, fee-free bets that sum is zero. The pass-probability identity behind the model is
   P(pass) ≈ (L + O + e·S) ÷ (T + L + O) (session master, "Core identity").

## Working loop (binding)

Every model run needs a qualitative read before any next step. The owner's rule is in the session master,
section "Working loop". In short, after each run write down:

1. which lever drives P(pass), and which rule binds;
2. the failure mix (breach, daily limit, time-out, consistency);
3. sensitivity to conventions;
4. whether the result is plausible against the literature and the zero-edge ceiling;
5. what would have to be true for the result to be wrong.

Then run targeted research on `claude-agent/haiku#high` subagents, append a dated row to the plan log, and
raise an `OFF-SPEC:` line for any change outside the plan.

## CLI

`scripts/challenge_grid.py` loads a firm file, builds the convention grid (including the firm's entry-cap
conflict values), runs the named reference policies on every grid row with one seed, and writes
`grid.parquet` and `manifest.json`. The policy search CLI is in "Policy search (C4)".

```bash
uv run python scripts/challenge_grid.py --firm docs/challenge/firms/fundingpredicts_10k.json \
    --policy fair50=fixed:0.5:0.5:200:1 --seed 20261218
```

Options:

- `--firm PATH` (required): firm-rules JSON.
- `--policy NAME=KIND:ARGS` (required, repeatable): `KIND` is `fixed` or `capped`. The arguments are
  `PRICE:WIN_PROB:SHARES:BETS_PER_DAY[:HALF_SPREAD]`. `capped` is `TargetCappedPolicy` (shares are cut so a
  win lands on target).
- `--n-paths N`: paths per grid row (default 20000).
- `--seed S` (required): non-negative integer.
- `--out DIR`: output directory (default `var/challenge/<firm>_<plan>_<rules_hash[:12]>/`).

Outputs:

- `grid.parquet`: one row per policy and convention. It holds every `Conventions` and `SimSummary` field, plus
  `zero_edge_ceiling`, `firm`, `plan` and `rules_hash`. Undefined values are null, never 0.
- `manifest.json`: rules path and hash, conflicts, seed, `n_paths`, the parsed policies, git SHA, UTC
  `created_at`, row count, sha256 of `grid.parquet`, and the fee convention labels.

Both files are written atomically (temp file, then replace). The only side effect is the output directory.
Usage errors exit with code 2. The grid CLI takes each policy's win probability explicitly. It assumes no edge.

## Pre-registrations

- C3 edge map: `docs/CHALLENGE_EDGE_MAP_PREREGISTRATION_DRAFT_2026-12-18.md` (draft, not registered).
- C6 middle-decile CLV test: `docs/CHALLENGE_CLV_PREREGISTRATION_DRAFT_2026-12-18.md` (draft, not registered).
