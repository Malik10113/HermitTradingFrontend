"""Baselines (atom A7): matched random entries, price-level, momentum, copy-all.

Skeleton stub (Wave 0).  Signatures are frozen; see ``contracts.py``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Sequence

import polars as pl

from backend.data.copy_trade.edge import contracts as C

BUILDER_VERSION = "edge.baselines.v1"


def price_band(price: pl.Expr, width: float = 0.05) -> pl.Expr:
    """Band index floor(price / width), clipped to the top band."""

    raise NotImplementedError


def matched_random_entries(acted: pl.DataFrame, candidates: pl.DataFrame, *, band_width: float = 0.05, seed: int = C.SEED) -> pl.DataFrame:
    """For each acted row [token_key, match_key, ts_s, phase, price], draw one candidate row on the
    same token with the same realised phase and price band (seeded); output [token_key, match_key,
    ts_s, phase, price, source_ts_s] where source_ts_s is the acted ts.  Zero phase mismatches.
    Acted rows with no candidate are dropped; the caller counts them as len(acted) - len(output)."""

    raise NotImplementedError


def fit_price_level(train: pl.DataFrame, *, price_col: str = 'm', y_col: str = 'y', weight_col: str | None = 'weight') -> dict[str, Any]:
    """Logistic of y on logit(price) (numpy IRLS); returns coefficients."""

    raise NotImplementedError


def predict_price_level(model: dict[str, Any], frame: pl.DataFrame, *, price_col: str = 'm') -> pl.Series:
    """q per row."""

    raise NotImplementedError


def fit_momentum(train: pl.DataFrame, *, price_col: str = 'm', y_col: str = 'y', weight_col: str | None = 'weight') -> dict[str, Any]:
    """Offset logistic: logit(q) = logit(m) + b0 + b1*chg_60s + b2*chg_300s (nulls -> train median)."""

    raise NotImplementedError


def predict_momentum(model: dict[str, Any], frame: pl.DataFrame, *, price_col: str = 'm') -> pl.Series:
    """q per row."""

    raise NotImplementedError


def copy_all_decisions(skilled_buys: pl.DataFrame) -> pl.DataFrame:
    """First skilled taker BUY per token -> decisions [token_key, match_key, ts_s] (one per token)."""

    raise NotImplementedError
