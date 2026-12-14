"""L0 order-book layer (atom A2): as-of quotes and ask-side depth walk.

Skeleton stub (Wave 0).  Signatures are frozen; see ``contracts.py``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Sequence

import polars as pl

from backend.data.copy_trade.edge import contracts as C

BUILDER_VERSION = "edge.book.v1"


def map_tokens(tokens: pl.DataFrame, books_dir: Path | None = None) -> pl.DataFrame:
    """[token_key, book_token_id, book_side] for tokens present in the book store; the YES/NO ->
    token1/token2 mapping must be verified, never assumed (unmapped tokens are absent)."""

    raise NotImplementedError


def walk_asks(asks: Sequence[tuple[float, float]], stake_usd: float) -> dict[str, Any]:
    """Pure depth walk over ask levels (price, size) best-first, up to BOOK_MAX_LEVELS.

    Returns {vwap, filled_usd, filled_shares, levels_used}; vwap None if nothing filled."""

    raise NotImplementedError


def quotes_asof(queries: pl.DataFrame, *, token_map: pl.DataFrame, books_dir: Path | None = None, strict: bool = False) -> pl.DataFrame:
    """BOOK_QUOTE_SCHEMA for each QUERY row: latest snapshot with ts_ms <= ts_s*1000 (``strict``: <).

    Outside BOOK_COVERAGE -> 'outside_coverage'; none -> 'no_snapshot'; age >
    BOOK_STALENESS_S -> 'stale' (values null).  Never reads a snapshot after the query."""

    raise NotImplementedError


def fills_asof(queries: pl.DataFrame, *, token_map: pl.DataFrame, stake_usd: float = C.STAKE_USD, books_dir: Path | None = None) -> pl.DataFrame:
    """BOOK_FILL_SCHEMA: walk the asks of the as-of snapshot (same rules as quotes_asof, non-strict)."""

    raise NotImplementedError
