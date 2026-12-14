"""L0 fill spine (atom A1): trader_tape_events -> SPINE / TOKENS / MATCHES.

Skeleton stub (Wave 0).  Signatures are frozen; see ``contracts.py``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Sequence

import polars as pl

from backend.data.copy_trade.edge import contracts as C

BUILDER_VERSION = "edge.spine.v1"


def load_spine(events_path: Path | None = None, *, months: Sequence[str] | None = None) -> pl.DataFrame:
    """Read trader_tape_events read-only (default ``backend.config.TRADER_TAPE_EVENTS_PATH``) and return SPINE_SCHEMA rows.

    Dedupe on ``panel.FILL_IDENTITY``; keep maker and taker rows; ``y`` = token_settlement when
    settlement_known else null.  Sorted by (ts_s, tx_fingerprint, log_index, role, wallet).
    ``months`` filters on ``month``.  Missing path -> FileNotFoundError naming the dataset."""

    raise NotImplementedError


def load_lifecycle_frame(path: Path | None = None) -> pl.DataFrame:
    """Read match_lifecycle.parquet read-only (no auto-build) -> [match_key, kickoff_s, end_s]."""

    raise NotImplementedError


def build_tokens(spine: pl.DataFrame, events_path: Path | None = None) -> pl.DataFrame:
    """TOKENS_SCHEMA, one row per token_key; ``resolved_ts_s`` from the tape ``resolved_ts``."""

    raise NotImplementedError


def build_matches(spine: pl.DataFrame, lifecycle: pl.DataFrame) -> pl.DataFrame:
    """MATCHES_SCHEMA; no lifecycle row -> kickoff_s/end_s null and lifecycle_status 'unknown'."""

    raise NotImplementedError


def last_print_asof(spine: pl.DataFrame, queries: pl.DataFrame) -> pl.DataFrame:
    """LAST_PRINT_SCHEMA for each QUERY row: the last trade on the token with fill ts < ts_s.

    One print per fill (taker rows only, so a fill is not counted twice); the price is the
    token price.  No prior print -> nulls with print_null_reason 'no_prior_print'.  Output
    row order equals query order."""

    raise NotImplementedError


def reconcile(spine: pl.DataFrame, events_path: Path | None = None) -> dict[str, Any]:
    """Counts that tie the spine to trader_tape_events: rows, fills, unresolved rows/tokens, duplicates dropped."""

    raise NotImplementedError


def write_spine(out_root: Path, *, events_path: Path | None = None, lifecycle_path: Path | None = None) -> dict[str, Any]:
    """Build and write spine.parquet, tokens.parquet, matches.parquet and manifest.json under
    ``out_root/<version[7:23]>/`` atomically; return the manifest (version, counts, digests).
    Rebuilding from the same inputs is byte-identical."""

    raise NotImplementedError
