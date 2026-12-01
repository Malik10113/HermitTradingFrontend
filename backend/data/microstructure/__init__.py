"""Microstructure research package (research workstream 2).

Shared, read-only access to the compact trader tape events under
``var/factors/trader_tape_events.parquet``. Heavy analysis modules
(``markouts``, ``imbalance``) are lazy-exported so the package imports
before they exist and importing the package never loads a heavy module.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import polars as pl
import pyarrow.parquet as pq

from backend.config import TRADER_TAPE_EVENTS_PATH

__all__ = ["DEFAULT_BATCH_ROWS", "iter_event_batches", "tape_row_count"]

DEFAULT_BATCH_ROWS = 500_000

_LAZY_MODULES = ("markouts", "imbalance")


def iter_event_batches(
    tape_path: Path | None = None,
    *,
    columns: list[str] | None = None,
    batch_rows: int = DEFAULT_BATCH_ROWS,
) -> Iterator[pl.DataFrame]:
    """Yield the compact tape as memory-bounded batches of Polars frames.

    Reads through ``pyarrow`` so the full 800+ MB parquet is never
    materialised. Each yielded frame carries at most ``batch_rows`` rows
    projected to ``columns`` (all columns when ``None``).
    """
    path = Path(tape_path) if tape_path is not None else Path(TRADER_TAPE_EVENTS_PATH)
    if not path.exists():
        raise FileNotFoundError(f"trader tape events not found: {path}")
    parquet = pq.ParquetFile(path)
    for batch in parquet.iter_batches(batch_size=batch_rows, columns=columns):
        frame = pl.from_arrow(batch)
        if isinstance(frame, pl.DataFrame):
            yield frame


def tape_row_count(tape_path: Path | None = None) -> int:
    """Return the row count recorded in the parquet metadata (no full read)."""
    path = Path(tape_path) if tape_path is not None else Path(TRADER_TAPE_EVENTS_PATH)
    if not path.exists():
        raise FileNotFoundError(f"trader tape events not found: {path}")
    return int(pq.ParquetFile(path).metadata.num_rows)


def __getattr__(name: str):  # pragma: no cover - trivial lazy export
    if name in _LAZY_MODULES:
        import importlib

        return importlib.import_module(f"{__name__}.{name}")
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
