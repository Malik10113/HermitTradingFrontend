"""L1 state features (atom B1).

Skeleton stub (Wave 0).  Signatures are frozen; see ``contracts.py``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Sequence

import polars as pl

from backend.data.copy_trade.edge import contracts as C

BUILDER_VERSION = "edge.state.v1"


def build_state(grid: pl.DataFrame, *, spine: pl.DataFrame, tokens: pl.DataFrame, matches: pl.DataFrame, book_quotes: pl.DataFrame, events_state: pl.DataFrame) -> pl.DataFrame:
    """STATE_SCHEMA per grid row, all from data < ts_s.  book_quotes is BOOK_QUOTE computed with
    strict=True at the grid instants; events_state is match_events.events_state_asof output.
    Book-less rows keep null book fields with book_null_reason (never borrowed)."""

    raise NotImplementedError
