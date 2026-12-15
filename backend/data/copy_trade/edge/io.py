"""Atomic Parquet writer shared by the copy-trade edge modules.

The edge package wrote Parquet through seven private copies of the same
helper: ``mkdir`` the parent, write to a sibling temporary file with
``compression="zstd"`` and ``statistics=False``, then replace the target.
This module is that helper, moved verbatim; the private helpers now delegate
here, so the output bytes are unchanged.

Only the Parquet writer is shared.  JSON is written through
``backend.data.copy_trade.research.io.atomic_write_json_indent`` as before.
"""

from __future__ import annotations

import os
from pathlib import Path

import polars as pl


def atomic_write_parquet(frame: pl.DataFrame, path: Path) -> None:
    """Write ``frame`` to ``path`` as zstd Parquet without column statistics.

    The write goes to a sibling temporary file named with the process id and
    is then moved over ``path`` with ``os.replace``, so readers never see a
    partial file.  The parent directory is created if missing.
    """

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    frame.write_parquet(tmp, compression="zstd", statistics=False)
    os.replace(tmp, path)
