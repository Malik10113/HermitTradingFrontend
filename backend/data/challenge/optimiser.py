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

from dataclasses import dataclass
from typing import Literal, Sequence

import polars as pl

from backend.data.challenge.engine import Policy
from backend.data.challenge.rules import Conventions, FirmRules

PolicyKind = Literal["fixed", "capped"]
KINDS: tuple[str, ...] = ("fixed", "capped")
# Columns added to run_grid output by ``search``; ``policy`` holds the label.
CANDIDATE_COLUMNS: tuple[str, ...] = ("kind", "price", "risk_usd", "bets_per_day", "half_spread", "edge")
ROBUST_COLUMNS: tuple[str, ...] = (
    "edge", "policy", "kind", "price", "risk_usd", "bets_per_day", "half_spread",
    "p_pass_min", "p_pass_max", "p_pass_mean", "p_pass_se_max", "n_cells", "rank",
)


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
        raise NotImplementedError

    def policy(self) -> Policy:
        """Build the policy; ValueError if kind unknown, price or win_prob not in (0, 1),
        price + half_spread >= 1, risk_usd <= 0 or bets_per_day < 1."""
        raise NotImplementedError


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
    raise NotImplementedError


def search(
    rules: FirmRules,
    grid: Sequence[Conventions],
    space: SearchSpace,
    n_paths: int,
    seed: int,
) -> pl.DataFrame:
    """run_grid over all candidates (policies keyed by label) plus CANDIDATE_COLUMNS.
    One row per (candidate, convention cell). Empty grid raises ValueError."""
    raise NotImplementedError


def robust_choice(results: pl.DataFrame) -> pl.DataFrame:
    """Per (edge, policy) over convention cells: ROBUST_COLUMNS, rank 1 = robust choice
    within each edge (p_pass_min desc, p_pass_mean desc, risk_usd asc, policy asc).
    Sorted by edge asc, rank asc. Empty input or a null p_pass raises ValueError."""
    raise NotImplementedError
