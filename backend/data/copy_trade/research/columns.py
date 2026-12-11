"""Required-column checks shared by copy-trade frame loaders."""

from __future__ import annotations

from collections.abc import Sequence

import polars as pl


def require_columns(frame: pl.DataFrame, columns: Sequence[str]) -> None:
    """Raise ``ValueError`` naming every absent column."""

    missing = [name for name in columns if name not in frame.columns]
    if missing:
        raise ValueError(f"missing columns: {', '.join(sorted(missing))}")


def require_frame_columns(
    frame: pl.DataFrame, columns: Sequence[str], *, what: str
) -> None:
    """Like :func:`require_columns`, labelled with the frame's name."""

    missing = [column for column in columns if column not in frame.columns]
    if missing:
        raise ValueError(f"{what} frame is missing column(s): {', '.join(missing)}")
