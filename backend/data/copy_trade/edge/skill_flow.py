"""L2 skilled-flow features, skilled buys and skilled-fill triggers (atom B5).

Skeleton stub (Wave 0).  Signatures are frozen; see ``contracts.py``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Sequence

import polars as pl

from backend.data.copy_trade.edge import contracts as C

BUILDER_VERSION = "edge.skill_flow.v1"


def skilled_buys(spine: pl.DataFrame, skill: pl.DataFrame) -> pl.DataFrame:
    """SKILLED_BUYS_SCHEMA: taker BUYs by wallets with skilled=True in the fill's month."""

    raise NotImplementedError


def skilled_fill_triggers(skilled_buys: pl.DataFrame) -> pl.DataFrame:
    """TRIGGER rows kind 'skilled_fill' at the fill ts (match level)."""

    raise NotImplementedError


def skill_flow_features(queries: pl.DataFrame, *, spine: pl.DataFrame, skill: pl.DataFrame, skilled: pl.DataFrame) -> pl.DataFrame:
    """SKILL_FLOW_SCHEMA for queries [token_key, match_key, ts_s], fills with ts < ts_s only."""

    raise NotImplementedError
