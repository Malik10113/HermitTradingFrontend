"""Challenge policy search (C4). Bodies owned by atom F1-E1; signatures frozen.

Searches (kind, price, risk per bet, bets per day) under an explicit edge
scenario and reports each candidate across the convention grid. The edge is a
scenario input (win_prob = price + edge), never an estimate: until C3 (edge
map) exists the default is 0 and any non-zero edge is labelled as a scenario.

Candidate -> policy: shares = risk_usd / (price + half_spread), and the same
value is passed as ``max_risk_usd``; ``fixed`` is FixedSharesPolicy, ``capped``
is TargetCappedPolicy. Every candidate runs through ``grid.run_grid`` with the
same seed. The robust choice per edge maximises the worst-case P(pass) over the
convention cells (ties: higher mean, then lower risk, then label).

Not done (declared): no dynamic programming over account state, no edge
posterior (C3 is not built), no P(paid | pass) term; the objective is P(pass)
only. Research output: nothing here says a challenge can be passed profitably.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from numbers import Integral
from typing import Literal, Sequence

import polars as pl

from backend.data.challenge.engine import Policy
from backend.data.challenge.grid import run_grid
from backend.data.challenge.policies import FixedSharesPolicy, TargetCappedPolicy
from backend.data.challenge.rules import Conventions, FirmRules

PolicyKind = Literal["fixed", "capped"]
KINDS: tuple[str, ...] = ("fixed", "capped")
# Columns added to run_grid output by ``search``; ``policy`` holds the label.
CANDIDATE_COLUMNS: tuple[str, ...] = ("kind", "price", "risk_usd", "bets_per_day", "half_spread", "edge")
ROBUST_COLUMNS: tuple[str, ...] = (
    "edge", "policy", "kind", "price", "risk_usd", "bets_per_day", "half_spread",
    "p_pass_min", "p_pass_max", "p_pass_mean", "p_pass_se_max", "n_cells", "rank",
)
# Identity of one candidate within a robust-choice group (edge, policy and the
# candidate descriptors; the label already encodes them, the rest guard ties).
_GROUP_KEYS: tuple[str, ...] = ("edge", "policy", "kind", "price", "risk_usd", "bets_per_day", "half_spread")
_CANDIDATE_SCHEMA: dict[str, pl.DataType] = {
    "policy": pl.Utf8,
    "kind": pl.Utf8,
    "price": pl.Float64,
    "risk_usd": pl.Float64,
    "bets_per_day": pl.Int64,
    "half_spread": pl.Float64,
    "edge": pl.Float64,
}


def _finite(name: str, value: object) -> float:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a finite number: {value!r}") from exc
    if not math.isfinite(number):
        raise ValueError(f"{name} must be finite: {value!r}")
    return number


@dataclass(frozen=True)
class Candidate:
    kind: PolicyKind
    price: float
    risk_usd: float  # cash at risk per bet: shares * (price + half_spread)
    bets_per_day: int
    half_spread: float = 0.0
    edge: float = 0.0  # scenario: win_prob = price + edge

    @property
    def label(self) -> str:
        """f"{kind}_p{price:.4f}_r{risk_usd:.2f}_b{bets_per_day}_s{half_spread:.4f}_e{edge:+.4f}"."""
        return (
            f"{self.kind}_p{self.price:.4f}_r{self.risk_usd:.2f}_b{self.bets_per_day}"
            f"_s{self.half_spread:.4f}_e{self.edge:+.4f}"
        )

    def policy(self) -> Policy:
        """Build the policy; ValueError if kind unknown, price or win_prob not in (0, 1),
        price + half_spread >= 1, risk_usd <= 0 or bets_per_day < 1."""
        if self.kind not in KINDS:
            raise ValueError(f"unknown policy kind: {self.kind!r}")
        price = _finite("price", self.price)
        risk_usd = _finite("risk_usd", self.risk_usd)
        half_spread = _finite("half_spread", self.half_spread)
        edge = _finite("edge", self.edge)
        if not 0.0 < price < 1.0:
            raise ValueError(f"price must be in (0, 1): {price!r}")
        if half_spread < 0.0:
            raise ValueError(f"half_spread must be >= 0: {half_spread!r}")
        fill = price + half_spread
        if fill >= 1.0:
            raise ValueError(f"price + half_spread must be < 1: {fill!r}")
        win_prob = price + edge
        if not 0.0 < win_prob < 1.0:
            raise ValueError(f"win_prob = price + edge must be in (0, 1): {win_prob!r}")
        if risk_usd <= 0.0:
            raise ValueError(f"risk_usd must be > 0: {risk_usd!r}")
        if not isinstance(self.bets_per_day, Integral) or isinstance(self.bets_per_day, bool):
            raise ValueError(f"bets_per_day must be an integer: {self.bets_per_day!r}")
        if self.bets_per_day < 1:
            raise ValueError(f"bets_per_day must be >= 1: {self.bets_per_day!r}")
        # shares = risk / fill, and the same risk is the per-bet cash cap.
        shares = risk_usd / fill
        cls = FixedSharesPolicy if self.kind == "fixed" else TargetCappedPolicy
        return cls(
            price=price,
            win_prob=win_prob,
            shares=shares,
            bets_per_day=int(self.bets_per_day),
            half_spread=half_spread,
            max_risk_usd=risk_usd,
        )


@dataclass(frozen=True)
class SearchSpace:
    kinds: tuple[str, ...]
    prices: tuple[float, ...]
    risks_usd: tuple[float, ...]
    bets_per_day: tuple[int, ...]
    edges: tuple[float, ...] = (0.0,)
    half_spread: float = 0.0


def candidates(space: SearchSpace, rules: FirmRules) -> list[Candidate]:
    """Cartesian product in order kind, price, risk, bets_per_day, edge (each axis in
    given order). Prices outside [rules.entry_floor, rules.entry_cap] (None: no bound)
    are dropped. Every kept candidate must build a policy (else ValueError). An empty
    axis or an empty result raises ValueError."""
    axes = {
        "kinds": space.kinds,
        "prices": space.prices,
        "risks_usd": space.risks_usd,
        "bets_per_day": space.bets_per_day,
        "edges": space.edges,
    }
    for axis_name, values in axes.items():
        if len(values) == 0:
            raise ValueError(f"search space axis is empty: {axis_name}")
    floor = rules.entry_floor
    cap = rules.entry_cap
    out: list[Candidate] = []
    for kind, price, risk, bets, edge in _product(space):
        if floor is not None and price < floor:
            continue
        if cap is not None and price > cap:
            continue
        candidate = Candidate(
            kind=kind,  # type: ignore[arg-type]
            price=price,
            risk_usd=risk,
            bets_per_day=bets,
            half_spread=space.half_spread,
            edge=edge,
        )
        candidate.policy()  # raises ValueError for any kept candidate that cannot be built
        out.append(candidate)
    if not out:
        raise ValueError("search space yields no candidates inside the entry band")
    return out


def _product(space: SearchSpace):
    """Cartesian product in the order kind, price, risk, bets_per_day, edge."""
    for kind in space.kinds:
        for price in space.prices:
            for risk in space.risks_usd:
                for bets in space.bets_per_day:
                    for edge in space.edges:
                        yield kind, price, risk, bets, edge


def search(
    rules: FirmRules,
    grid: Sequence[Conventions],
    space: SearchSpace,
    n_paths: int,
    seed: int,
) -> pl.DataFrame:
    """run_grid over all candidates (policies keyed by label) plus CANDIDATE_COLUMNS.
    One row per (candidate, convention cell). Empty grid raises ValueError."""
    if len(grid) == 0:
        raise ValueError("search needs at least one convention cell")
    cands = candidates(space, rules)
    policies: dict[str, Policy] = {}
    for candidate in cands:
        if candidate.label in policies:
            raise ValueError(f"duplicate candidate label (values too close to distinguish): {candidate.label}")
        policies[candidate.label] = candidate.policy()
    results = run_grid(rules, policies, grid, n_paths, seed)
    descriptors = pl.DataFrame(
        {
            "policy": [c.label for c in cands],
            "kind": [c.kind for c in cands],
            "price": [float(c.price) for c in cands],
            "risk_usd": [float(c.risk_usd) for c in cands],
            "bets_per_day": [int(c.bets_per_day) for c in cands],
            "half_spread": [float(c.half_spread) for c in cands],
            "edge": [float(c.edge) for c in cands],
        },
        schema=_CANDIDATE_SCHEMA,
    )
    # Left join keeps run_grid's row order (policy name sort, then grid order).
    joined = (
        results.with_row_index("_row")
        .join(descriptors, on="policy", how="left", validate="m:1")
        .sort("_row")
        .drop("_row")
    )
    return joined.select([*results.columns, *CANDIDATE_COLUMNS])


def robust_choice(results: pl.DataFrame) -> pl.DataFrame:
    """Per (edge, policy) over convention cells: ROBUST_COLUMNS, rank 1 = robust choice
    within each edge (p_pass_min desc, p_pass_mean desc, risk_usd asc, policy asc).
    Sorted by edge asc, rank asc. Empty input or a null p_pass raises ValueError."""
    if results.height == 0:
        raise ValueError("robust_choice needs at least one result row")
    required = ("policy", "p_pass", "p_pass_se", *_GROUP_KEYS)
    missing = [c for c in required if c not in results.columns]
    if missing:
        raise ValueError(f"robust_choice input is missing columns: {missing}")
    bad_p = results.filter(pl.col("p_pass").is_null() | pl.col("p_pass").is_nan()).height
    if bad_p:
        raise ValueError(f"p_pass must be present for every row: {bad_p} null or NaN")
    bad_keys = results.filter(pl.any_horizontal(pl.col(list(_GROUP_KEYS)).is_null())).height
    if bad_keys:
        raise ValueError(f"candidate key columns must be non-null: {bad_keys} rows")
    agg = results.group_by(list(_GROUP_KEYS)).agg(
        pl.col("p_pass").min().alias("p_pass_min"),
        pl.col("p_pass").max().alias("p_pass_max"),
        pl.col("p_pass").mean().alias("p_pass_mean"),
        pl.col("p_pass_se").max().alias("p_pass_se_max"),  # nulls ignored; all-null stays null
        pl.len().cast(pl.Int64).alias("n_cells"),
    )
    # Worst case first, then mean, then lower risk, then label (full key for a total order).
    ranked = (
        agg.sort(
            ["edge", "p_pass_min", "p_pass_mean", "risk_usd", "policy", "kind", "price", "bets_per_day", "half_spread"],
            descending=[False, True, True, False, False, False, False, False, False],
        )
        .with_columns(
            pl.col("policy").cum_count().over("edge").cast(pl.Int64).alias("rank"),  # 1-based per edge
        )
        .sort(["edge", "rank"])
    )
    return ranked.select(ROBUST_COLUMNS)
