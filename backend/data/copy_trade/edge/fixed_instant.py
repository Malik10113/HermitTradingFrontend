"""Fixed-instant snapshots per match (roadmap §7, Phase F supporting work).

Contract (DESIGN_V2 §2): instants are C.FIXED_INSTANTS; rows are FIXED_INSTANT_SCHEMA.
A missing kickoff or half-time yields None for the dependent instants (never a nominal time).
Stub in F1-S; no behaviour yet.
"""

from __future__ import annotations

import polars as pl


def instants_for_match(kickoff_s: int | None, half_time_s: int | None) -> dict[str, int | None]:
    """Map each name in C.FIXED_INSTANTS to a UTC epoch second, or None when its anchor is unknown."""

    raise NotImplementedError("F1-S skeleton")


def build_fixed_instant_month(month: str) -> pl.DataFrame:
    """FIXED_INSTANT_SCHEMA rows for every match of ``month``."""

    raise NotImplementedError("F1-S skeleton")
