# Funded-challenge pass modelling — engine README

> Research and modelling only. No output here says a challenge, firm, strategy or wallet is or will be
> profitable. Nothing here places orders or touches venue credentials (`AGENTS.md` §2).

## Status and OFF-SPEC

- **OFF-SPEC (declared 2026-12-18).** The challenge engine and firm-rule files are outside `docs/BRIEF.md`.
  The owner confirmed these locations on 2026-12-18:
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

## Firm JSON schema

Each file lives at `docs/challenge/firms/<firm>_<plan>.json`. This copy is from the `loader.py` docstring:

```json
{"schema": "firm_rules_v1", "firm": "...", "plan": "...",
 "fields": {"<FirmRules field>": {"value": ..., "source_url": "...",
            "read_date": "YYYY-MM-DD", "tier": "1P", "note": "..."}},
 "conflicts": [{"field": "...", "values": [...], "sources": [...]}]}
```

Rules for the file:

- Every key in `fields` must be a `FirmRules` field. Unknown keys are errors.
- A non-null `value` needs `source_url` and `read_date`.
- `"value": null` means not disclosed (ND). The engine then turns that rule off, and the grid must say so.
- Required fields: `start_balance_usd`, `target_usd`, `max_drawdown_usd`, `drawdown_kind`,
  `drawdown_lock_at_start`, `fee_rate`. A violation raises `RulesError` and names the field.
- `conflicts` lists values that sources disagree on. The grid varies these as conventions. It does not pick one.
- `tier` uses the research report's tags: 1P (firm or Polymarket first-party), AFF, 3P, IND, USER, CALC, SIM.

## Convention axes (grid dimensions)

The `Conventions` dataclass holds the axes that no firm discloses cleanly. Each one is a grid axis because
the research moved results on it.

| Axis | Values | Why it is a grid axis (REPORT.md) |
|---|---|---|
| `breach` | `strict`, `inclusive` | REPORT.md, "Zero-edge math" (SIM): the same rules moved from 42.6% to 29.3% at a $200 stake when only the inequality changed. |
| `monitoring` | `continuous`, `eod` | REPORT.md, conventions table: discrete checks can exceed the continuous ceiling. Firm clocks differ (FP, PolyFundr, Prop Hub). |
| `mark` | `bid`, `mid`, `last` | REPORT.md, conventions table: no firm discloses the open-position mark. A worst-price mark cut one favourite pass rate from 29.6% to 4.0% in a third-party model. |
| `fee_multiplier` | 1.0, 2.0 | REPORT.md, "Fill rules are undisclosed" and conventions table: a third party says realised taker fees are twice the published formula. Unverified (3P). |
| `entry_cap_override` | `None` or a conflict value | REPORT.md, "Eight firms publish rules" and conventions table: FP's entry cap is 85¢ in its FAQ and 10–90¢ in a third-party reading. |

Other conventions (drawdown reference and lock, fill model, caps, consistency, settlement, live hold) are
firm fields or are listed in the conventions table in REPORT.md. They enter through `FirmRules` and the conflicts list.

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

## CLI (planned, lands in F1-E3)

`scripts/challenge_grid.py` will load a firm file, build the convention grid, run the policies and write
`var/challenge/`. It is not in this commit and does not exist yet.

## Pre-registrations

- C3 edge map: `docs/CHALLENGE_EDGE_MAP_PREREGISTRATION_DRAFT_2026-12-18.md` (draft, not registered).
- C6 middle-decile CLV test: `docs/CHALLENGE_CLV_PREREGISTRATION_DRAFT_2026-12-18.md` (draft, not registered).
