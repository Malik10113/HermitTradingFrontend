"""Convention grid runner (C2 output). Body owned by atom F1-E3 (wave 2)."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

import polars as pl

from backend.data.challenge.engine import Policy
from backend.data.challenge.rules import Conventions, FirmRules


def default_convention_grid(rules: FirmRules, conflicts: Sequence[Mapping[str, Any]] = ()) -> list[Conventions]:
    """breach x monitoring x mark x fee_multiplier(1, 2) x entry-cap conflict values."""
    raise NotImplementedError


def run_grid(
    rules: FirmRules,
    policies: Mapping[str, Policy],
    grid: Sequence[Conventions],
    n_paths: int,
    seed: int,
) -> pl.DataFrame:
    """One row per (policy_name, conventions) with every SimSummary field."""
    raise NotImplementedError
