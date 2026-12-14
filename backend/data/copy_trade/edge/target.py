"""Target (atom A6): executable ask, fee, edge_settle, edge_h, calibration.

Skeleton stub (Wave 0).  Signatures are frozen; see ``contracts.py``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Sequence

import polars as pl

from backend.data.copy_trade.edge import contracts as C

BUILDER_VERSION = "edge.target.v1"


def executable_ask(queries: pl.DataFrame, *, book_fills: pl.DataFrame, last_prints: pl.DataFrame) -> pl.DataFrame:
    """For queries [token_key, ts_s, exec_ts_s]: book_fills (BOOK_FILL at exec_ts_s) and last_prints
    (LAST_PRINT at exec_ts_s) -> [token_key, ts_s, a, exec_source, fill_frac].  Book when
    book_null_reason is null and fill_frac > 0 ('book', or 'book_partial' if < 1); otherwise
    Conservative slippage on last_price via ``model.profiled_price`` ('conservative_fallback');
    no last price -> a null, 'unfilled'.  Never Frictionless."""

    raise NotImplementedError


def fee_per_share(a: float | None, rate: float | None) -> float | None:
    """rate * a * (1 - a); None if either is None."""

    raise NotImplementedError


def attach_fees(frame: pl.DataFrame, *, league_col: str = 'league') -> pl.DataFrame:
    """Add fee_rate (``fee_regime.historical_sports_rate(exec_ts_s, league)``) and fee per share."""

    raise NotImplementedError


def build_edge_rows(decisions: pl.DataFrame, *, tokens: pl.DataFrame, matches: pl.DataFrame, book_fills: pl.DataFrame, last_prints_exec: pl.DataFrame, last_prints_15m: pl.DataFrame, last_prints_kickoff: pl.DataFrame, delay_s: int = C.DELAY_PRIMARY_S) -> pl.DataFrame:
    """EDGE_ROW_SCHEMA for decisions [token_key, match_key, ts_s].  The last_prints_* frames are
    LAST_PRINT at ts_s+delay, ts_s+15 min and at kickoff, keyed by the decision's ts_s.
    Unresolved y -> null edge with null_reason 'unresolved' (rows kept and counted)."""

    raise NotImplementedError


def calibration_test(frame: pl.DataFrame, *, price_col: str, y_col: str = 'y', cluster_col: str = 'match_key', bins: int = 10, n_boot: int = C.BOOTSTRAP_N, seed: int = C.SEED) -> dict[str, Any]:
    """Is the price calibrated for y?  {bins: [...], intercept, slope (logistic of y on logit price),
    mean_gap with cluster-bootstrap CI, calibrated: CI of mean_gap contains 0}."""

    raise NotImplementedError
