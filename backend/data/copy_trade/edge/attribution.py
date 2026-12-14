"""Attribution (atom B3, plan §3.4).

Skeleton stub (Wave 0).  Signatures are frozen; see ``contracts.py``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Sequence

import polars as pl

from backend.data.copy_trade.edge import contracts as C

BUILDER_VERSION = "edge.attribution.v1"


def load_copied_trades(path: Path | None = None) -> pl.DataFrame:
    """Read var/factors/copy_trade_entry_attribution_trades.parquet read-only; reproduce its trade
    set (count by design/delay matches the artifact) as copied rows."""

    raise NotImplementedError


def decompose(rows: pl.DataFrame, *, n_boot: int = C.BOOTSTRAP_N, seed: int = C.SEED) -> dict[str, Any]:
    """Per-trade OLS of edge_settle on logit price, league, phase, anticipated (fixed effects) with
    cluster bootstrap by match and by wallet (numpy only; registered stand-in for random effects)."""

    raise NotImplementedError


def cost_split(rows: pl.DataFrame) -> dict[str, Any]:
    """Mean delay / spread+impact / fee costs per trade set, with match-cluster CIs."""

    raise NotImplementedError


def markout_curves(rows: pl.DataFrame, *, by: Sequence[str] = ('trade_set', 'phase')) -> pl.DataFrame:
    """Mean markout at 30/60/300/900 s by state, with match-cluster CIs."""

    raise NotImplementedError


def rank_candidates(report: dict[str, Any]) -> list[dict[str, Any]]:
    """Ranked candidate features/states (document only)."""

    raise NotImplementedError
