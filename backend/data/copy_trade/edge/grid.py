"""Decision grid (atom A8, plan §8.1): base 60 s grid plus dense windows.

Skeleton stub (Wave 0).  Signatures are frozen; see ``contracts.py``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Sequence

import polars as pl

from backend.data.copy_trade.edge import contracts as C

BUILDER_VERSION = "edge.grid.v1"


def kickoff_triggers(matches: pl.DataFrame) -> pl.DataFrame:
    """TRIGGER rows at observed kickoff_s."""

    raise NotImplementedError


def price_move_triggers(spine: pl.DataFrame, *, threshold: float = C.PRICE_MOVE_TRIGGER_ABS, window_s: int = C.PRICE_MOVE_WINDOW_S) -> pl.DataFrame:
    """TRIGGER rows (kind 'price_move', match level) at the print ts where the token's last taker print
    differs by >= threshold from the last print at or before ts - window_s.  Data <= trigger ts only."""

    raise NotImplementedError


def build_grid(tokens: pl.DataFrame, matches: pl.DataFrame, triggers: pl.DataFrame, *, dense: bool = True, start_before_s: int = C.PREMATCH_GRID_START_S) -> pl.DataFrame:
    """GRID_SCHEMA.  Per match with observed kickoff: instants from kickoff_s - start_before_s while
    ts < end_s.  Step at instant t = 1 if a trigger lies in [t-60, t), else 5 if one lies in
    [t-300, t-60), else 60 (when dense; otherwise always 60); next = t + step.  Every token of the
    match gets the same instants; weight = step/60; trigger_kind = kind of the latest trigger
    governing a dense step.  Matches without lifecycle are excluded."""

    raise NotImplementedError
