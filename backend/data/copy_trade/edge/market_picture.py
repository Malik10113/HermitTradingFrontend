"""Phase C market picture per event and delay (roadmap §4, facade for wave 2).

Contract (DESIGN_V2 §2): PICTURE_SCHEMA, one row per event x delay; the identity
price_at - price_before = clock_drift + news_jump + footprint + residual holds (nulls propagate).
Stub in F1-S; no behaviour yet.
"""

from __future__ import annotations

import polars as pl

from backend.data.copy_trade.edge import contracts as C


def moment_type(n_news_events: int, intensity_ratio: float | None) -> str:
    """"news" if any news event; else "crowd" if intensity_ratio >= CROWD_INTENSITY_RATIO; else "quiet".

    A null intensity_ratio never yields "crowd".  Result is one of C.MOMENT_TYPES.
    """

    raise NotImplementedError("F1-S skeleton")


def build_picture_month(
    events: pl.DataFrame,
    month: str,
    *,
    lag_s: int = C.ESPN_OBSERVATION_LAG_S,
) -> pl.DataFrame:
    """PICTURE_SCHEMA rows for the events of ``month`` at each of C.PICTURE_DELAYS_S and kickoff."""

    raise NotImplementedError("F1-S skeleton")
