"""2025 ESPN goal/card events from the cached lifecycle-backfill summaries (``var/raw/espn/summary``,
read-only) -> EVENT_SCHEMA parquet. No network."""

from __future__ import annotations

from pathlib import Path
from typing import Sequence

import polars as pl


def build_cached_events(summary_dir: Path, lifecycle_path: Path, out_path: Path, *,
                        months: Sequence[str]) -> dict:
    """Write EVENT_SCHEMA rows for matches whose kickoff month is in ``months``; returns counts
    (summaries read, matched match keys, unmatched files, rows by kind)."""
    raise NotImplementedError("events_cache: build_cached_events")


def load_cached_events(path: Path) -> pl.DataFrame:
    raise NotImplementedError("events_cache: load_cached_events")
