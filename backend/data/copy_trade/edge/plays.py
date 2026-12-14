"""Play labels (atom B4, plan §3.2).

Skeleton stub (Wave 0).  Signatures are frozen; see ``contracts.py``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Sequence

import polars as pl

from backend.data.copy_trade.edge import contracts as C

BUILDER_VERSION = "edge.plays.v1"


def play_labels(grid: pl.DataFrame, skilled: pl.DataFrame, *, window_s: int = C.PLAY_WINDOW_S, neg_rate: float = 1.0, seed: int = C.SEED) -> pl.DataFrame:
    """PLAY_LABEL_SCHEMA: label 1 if a skilled taker BUY of the token has ts in (t, t+window_s].
    Negatives kept with deterministic hash sampling at neg_rate (weight = grid weight / neg_rate);
    positives always kept.  Same sampling whatever the features."""

    raise NotImplementedError
