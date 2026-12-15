"""Phase B event table: one row per taker BUY, with skill and placebo tags (roadmap §3).

Contract (DESIGN_V2 §2): SKILL_EVENT_SCHEMA.  is_skilled uses the skill state as of month start.
Stub in F1-S; no behaviour yet.
"""

from __future__ import annotations

import polars as pl

from backend.data.copy_trade.edge import contracts as C


def build_events_month(
    month: str,
    skill_v2: pl.DataFrame,
    *,
    floor: float = C.P_SKILLED_FLOOR,
) -> pl.DataFrame:
    """All taker BUYs of ``month`` as SKILL_EVENT_SCHEMA; is_skilled = p_skilled >= floor."""

    raise NotImplementedError("F1-S skeleton")


def match_placebos(events: pl.DataFrame, *, seed: int = C.SEED) -> pl.DataFrame:
    """Set is_placebo on a matched sample of non-skilled events (same phase, price band, size quartile),
    1:1 per skilled event where possible.  Deterministic for a fixed seed.
    """

    raise NotImplementedError("F1-S skeleton")
