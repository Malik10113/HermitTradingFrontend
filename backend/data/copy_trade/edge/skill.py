"""Skill model (atom B2, plan §3.1): point-in-time skilled set per month.

Skeleton stub (Wave 0).  Signatures are frozen; see ``contracts.py``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Sequence

import polars as pl

from backend.data.copy_trade.edge import contracts as C

BUILDER_VERSION = "edge.skill.v1"


def wallet_lots(spine: pl.DataFrame, tokens: pl.DataFrame) -> pl.DataFrame:
    """LOTS_SCHEMA rows (taker BUYs) with follower_edge null (filled by ``attach_follower_edge``)."""

    raise NotImplementedError


def attach_follower_edge(lots: pl.DataFrame, edge_rows: pl.DataFrame) -> pl.DataFrame:
    """Join EDGE rows (decisions = lot fills, keyed token_key, ts_s) -> follower_edge = edge_settle."""

    raise NotImplementedError


def bidir_shares(spine: pl.DataFrame, *, before_ts_s: int) -> pl.DataFrame:
    """[wallet, bidir_share]: USD share of the wallet's fills before before_ts_s that fall in
    conditions where the wallet traded both directions (BUY and SELL of a token, or BUYs of both
    YES and NO)."""

    raise NotImplementedError


def skill_month(month: str, lots: pl.DataFrame, bidir: pl.DataFrame, *, cut: float, fdr: float = C.FDR_LEVEL, n_perm: int = 2000, seed: int = C.SEED) -> pl.DataFrame:
    """SKILL_SCHEMA rows for ``month`` using only lots with resolved_ts_s < month start: side-flip
    p-value (match-cluster sign flip) of mean follower_edge, BH across eligible wallets,
    empirical-Bayes shrinkage of follower_edge toward 0, exclusion above ``cut``."""

    raise NotImplementedError


def choose_cut(month: str, history: pl.DataFrame, *, grid: Sequence[float] = C.BIDIR_CUT_GRID, default: float = C.BIDIR_CUT_DEFAULT, burnin_months: int = C.SKILL_BURNIN_MONTHS) -> float:
    """Expanding-window choice of the bidirectional cut from past months only (default until
    burn-in); history = [month, cut, oos_follower_edge] of already-scored months; smoothed by
    the mode of the last three choices."""

    raise NotImplementedError


def build_skill(lots: pl.DataFrame, spine: pl.DataFrame, months: Sequence[str], *, seed: int = C.SEED) -> pl.DataFrame:
    """SKILL_SCHEMA over months (each month uses only information before its start)."""

    raise NotImplementedError
