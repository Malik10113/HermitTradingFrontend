"""Convention grid runner (C2 output). Body owned by atom F1-E3 (wave 2)."""

from __future__ import annotations

import itertools
import math
from dataclasses import fields
from typing import Any, Mapping, Sequence

import polars as pl

from backend.data.challenge.closed_forms import zero_edge_ceiling
from backend.data.challenge.engine import Policy, SimSummary, simulate
from backend.data.challenge.rules import Conventions, FirmRules

BREACHES: tuple[str, ...] = ("strict", "inclusive")
MONITORINGS: tuple[str, ...] = ("continuous", "eod")
# Owner decisions 2026-12-18: open positions are valued at the worst price (bid),
# and Polymarket's published taker fee is taken as correct (no multiplier).
MARKS: tuple[str, ...] = ("bid",)
FEE_MULTIPLIERS: tuple[float, ...] = (1.0,)

_CONV_FIELDS: tuple[str, ...] = tuple(f.name for f in fields(Conventions))
_SUMMARY_FIELDS: tuple[str, ...] = tuple(f.name for f in fields(SimSummary))
_STR_CONV_FIELDS = frozenset({"breach", "monitoring", "mark"})
_INT_SUMMARY_FIELDS = frozenset({"n_paths", "seed", "rejected_bets", "clipped_bets"})


def _entry_cap_values(conflicts: Sequence[Mapping[str, Any]]) -> list[float | None]:
    """``None`` first, then each distinct entry_cap conflict value in order of appearance."""
    caps: list[float | None] = [None]
    for entry in conflicts:
        if entry.get("field") != "entry_cap":
            continue
        for value in entry["values"]:
            v = float(value)
            if v not in caps:
                caps.append(v)
    return caps


def default_convention_grid(rules: FirmRules, conflicts: Sequence[Mapping[str, Any]] = ()) -> list[Conventions]:
    """breach x monitoring x mark (bid only) x fee_multiplier (1.0 only) x entry-cap conflict values.

    Nested in that order (breach outermost, entry cap innermost). Each tuple is
    distinct; ``rules`` is accepted for the frozen signature and is not used to
    prune rows, so a cap override equal to ``rules.entry_cap`` is kept and is
    labelled as such.
    """
    del rules  # signature is frozen; the grid does not depend on the firm values
    caps = _entry_cap_values(conflicts)
    grid = [
        Conventions(
            breach=breach,
            monitoring=monitoring,
            mark=mark,
            fee_multiplier=fee,
            entry_cap_override=cap,
        )
        for breach, monitoring, mark, fee, cap in itertools.product(
            BREACHES, MONITORINGS, MARKS, FEE_MULTIPLIERS, caps
        )
    ]
    if len(set(grid)) != len(grid):  # pragma: no cover - guarded by construction
        raise ValueError("convention grid produced duplicate rows")
    return grid


def _ceiling(rules: FirmRules) -> float | None:
    if rules.target_usd + rules.max_drawdown_usd == 0.0:
        return None  # ceiling undefined; report null, never 0
    return zero_edge_ceiling(rules.target_usd, rules.max_drawdown_usd)


def _schema() -> dict[str, pl.DataType]:
    """Explicit dtypes so all-null columns (e.g. no passing path) keep their type."""
    schema: dict[str, pl.DataType] = {"policy": pl.Utf8}
    for name in _CONV_FIELDS:
        schema[name] = pl.Utf8 if name in _STR_CONV_FIELDS else pl.Float64
    for name in _SUMMARY_FIELDS:
        schema[name] = pl.Int64 if name in _INT_SUMMARY_FIELDS else pl.Float64
    schema["zero_edge_ceiling"] = pl.Float64
    schema["firm"] = pl.Utf8
    schema["plan"] = pl.Utf8
    schema["rules_hash"] = pl.Utf8
    return schema


def run_grid(
    rules: FirmRules,
    policies: Mapping[str, Policy],
    grid: Sequence[Conventions],
    n_paths: int,
    seed: int,
) -> pl.DataFrame:
    """One row per (policy_name, conventions) with every SimSummary field.

    Policies run in sorted-name order, conventions in grid order. Every pair
    uses the same ``seed``, so rows differ only by policy and conventions.
    Undefined values (e.g. an overshoot with no such paths) stay null.
    """
    ceiling = _ceiling(rules)
    rows: list[dict[str, Any]] = []
    for name in sorted(policies):
        policy = policies[name]
        for conv in grid:
            summary = simulate(rules, conv, policy, n_paths, seed)
            row: dict[str, Any] = {"policy": name}
            for field_name in _CONV_FIELDS:
                row[field_name] = getattr(conv, field_name)
            for field_name in _SUMMARY_FIELDS:
                row[field_name] = getattr(summary, field_name)
            row["zero_edge_ceiling"] = ceiling
            row["firm"] = rules.firm
            row["plan"] = rules.plan
            row["rules_hash"] = rules.rules_hash
            rows.append(row)

    schema = _schema()
    if not rows:
        return pl.DataFrame(schema=schema)
    for row in rows:
        for col, dtype in schema.items():
            value = row[col]
            if dtype == pl.Float64 and isinstance(value, float) and math.isnan(value):
                row[col] = None  # undefined (e.g. SE with one path): null, never NaN
    return pl.DataFrame(rows, schema=schema)
