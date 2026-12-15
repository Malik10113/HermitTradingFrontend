"""Phase D response policy after a skilled buy (roadmap §5).

Contract (DESIGN_V2 §2): one decision per event, one position per token.  Costs use fresh
book asks only (FRESH_BOOK_S).  Stub in F1-S; no behaviour yet.
"""

from __future__ import annotations

import polars as pl

from backend.data.copy_trade.edge import contracts as C


def cost_at(rows: pl.DataFrame) -> pl.DataFrame:
    """Fresh-book ask walk minus mid plus fee per row, with exec_source (EXEC_SOURCES)."""

    raise NotImplementedError("F1-S skeleton")


def calibrate_theta(placebo_stats: pl.Series, *, q: float = C.RESPONSE_THETA_QUANTILE) -> float:
    """Threshold theta = q-quantile of the placebo decision statistic (placebo null)."""

    raise NotImplementedError("F1-S skeleton")


def decide(pred: pl.DataFrame, costs: pl.DataFrame, theta: float) -> pl.DataFrame:
    """One decision per event: decision_stat = E[gap left] - cost; one position per token."""

    raise NotImplementedError("F1-S skeleton")


def simulate_actions(decisions: pl.DataFrame, month: str) -> pl.DataFrame:
    """RESPONSE_SCHEMA rows for each action in C.RESPONSE_ACTIONS over the month."""

    raise NotImplementedError("F1-S skeleton")
