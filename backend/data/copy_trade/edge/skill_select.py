"""Skilled-set selection rules (C.SKILL_SELECTIONS).

``floor``: is_skilled = p_skilled >= P_SKILLED_FLOOR (v2/v3 rule).
``bfdr``: Bayesian FDR per month.  Sort non-null wallets by p_skilled descending (ties by wallet
ascending) and take the largest prefix whose mean of (1 - p_skilled) is <= SKILL_BFDR_Q.

Deterministic, UTC-free (no time inputs), no randomness.
"""

from __future__ import annotations

import numpy as np
import polars as pl

from backend.data.copy_trade.edge import contracts as C


def bayes_fdr_select(frame: pl.DataFrame, *, q: float = C.SKILL_BFDR_Q, prob_col: str = "p_skilled") -> pl.Series:
    """Boolean Series aligned with ``frame`` rows: the Bayesian-FDR set (see C.SKILL_SELECTIONS 'bfdr').

    One month per call; ``frame`` needs ``wallet`` and ``prob_col``.  Null probabilities are never
    selected and never count toward the prefix mean.  Selected rows are the first ``k`` of the
    sorted order, where ``k`` is the largest prefix length with cumulative mean (1 - p) <= q
    (k may be 0).  Output Series is named ``is_skilled``.
    """

    if not 0.0 < q < 1.0:
        raise ValueError(f"q must satisfy 0 < q < 1: {q!r}")
    for col in ("wallet", prob_col):
        if col not in frame.columns:
            raise KeyError(f"bayes_fdr_select needs column {col!r}")
    if not frame.schema[prob_col].is_numeric():
        raise ValueError(f"{prob_col} must be numeric, got {frame.schema[prob_col]}")
    if frame["wallet"].is_duplicated().any():
        raise ValueError("duplicate wallet in bayes_fdr_select input")

    n = frame.height
    p_series = frame[prob_col].cast(pl.Float64)
    work = pl.DataFrame(
        {
            "row": pl.int_range(0, n, eager=True),
            "wallet": frame["wallet"],
            "p": p_series,
        }
    )
    live = work.filter(pl.col("p").is_not_null())
    p_live = live["p"].to_numpy()
    if p_live.size and (np.isnan(p_live).any() or ((p_live < 0.0) | (p_live > 1.0)).any()):
        raise ValueError(f"{prob_col} values must lie in [0, 1]")

    live = live.sort(["p", "wallet"], descending=[True, False], nulls_last=True)
    rows = live["row"].to_numpy()
    p_sorted = live["p"].to_numpy()

    k = 0
    if p_sorted.size:
        fdr = np.cumsum(1.0 - p_sorted) / np.arange(1, p_sorted.size + 1, dtype=np.float64)
        ok = np.nonzero(fdr <= q)[0]
        if ok.size:
            k = int(ok[-1]) + 1

    selected = np.zeros(n, dtype=bool)
    selected[rows[:k]] = True
    return pl.Series("is_skilled", selected, dtype=pl.Boolean)


def select_skilled(
    frame: pl.DataFrame, *, selection: str = "floor", floor: float = C.P_SKILLED_FLOOR, q: float = C.SKILL_BFDR_Q
) -> pl.Series:
    """Boolean Series aligned with ``frame`` rows for ``selection`` in C.SKILL_SELECTIONS (one month).

    ``floor``: needs ``p_skilled``; null is False.  ``bfdr``: see :func:`bayes_fdr_select`.
    Output Series is named ``is_skilled``.
    """

    if selection == "floor":
        if not 0.0 <= floor <= 1.0:
            raise ValueError(f"floor must be in [0, 1]: {floor}")
        return (frame["p_skilled"] >= floor).fill_null(False).rename("is_skilled")
    if selection == "bfdr":
        return bayes_fdr_select(frame, q=q)
    raise ValueError(f"selection must be one of {C.SKILL_SELECTIONS}: {selection!r}")
