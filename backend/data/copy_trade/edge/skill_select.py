"""Skilled-set selection rules (C.SKILL_SELECTIONS).  Skeleton 2026-12-16; bodies land in F2-E1."""

from __future__ import annotations

import polars as pl

from backend.data.copy_trade.edge import contracts as C


def bayes_fdr_select(frame: pl.DataFrame, *, q: float = C.SKILL_BFDR_Q, prob_col: str = "p_skilled") -> pl.Series:
    """Boolean Series aligned with ``frame`` rows: the Bayesian-FDR set (see C.SKILL_SELECTIONS 'bfdr').

    One month per call; ``frame`` needs ``wallet`` and ``prob_col``.
    """

    raise NotImplementedError


def select_skilled(
    frame: pl.DataFrame, *, selection: str = "floor", floor: float = C.P_SKILLED_FLOOR, q: float = C.SKILL_BFDR_Q
) -> pl.Series:
    """Boolean Series aligned with ``frame`` rows for ``selection`` in C.SKILL_SELECTIONS (one month)."""

    raise NotImplementedError
