"""Event-source latency: tape market jump vs wallclock (roadmap §0, first task).

Contract (DESIGN_V2 §2): LATENCY_SCHEMA; method = "tape_jump_vs_wallclock".  A jump is a
last-print move of at least jump_abs within window_s of the event wallclock.
Stub in F1-S; no behaviour yet.
"""

from __future__ import annotations

import polars as pl


def market_jump_lags(
    goals: pl.DataFrame,
    prints: pl.DataFrame,
    *,
    jump_abs: float = 0.03,
    window_s: int = 120,
) -> pl.DataFrame:
    """LATENCY_SCHEMA rows: lag_s = first market jump time minus event wallclock_s."""

    raise NotImplementedError("F1-S skeleton")


def summarise_lags(lags: pl.DataFrame) -> pl.DataFrame:
    """Per source x league: n, median and p95 of lag_s."""

    raise NotImplementedError("F1-S skeleton")
