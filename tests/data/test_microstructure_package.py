"""Import smoke and streaming-reader checks for the microstructure package."""

import polars as pl
import pytest

from backend.data.microstructure import (
    DEFAULT_BATCH_ROWS,
    iter_event_batches,
    tape_row_count,
)


def test_package_exports_frozen_surface() -> None:
    import backend.data.microstructure as pkg

    assert pkg.__all__ == ["DEFAULT_BATCH_ROWS", "iter_event_batches", "tape_row_count"]
    assert DEFAULT_BATCH_ROWS == 500_000


def test_missing_tape_raises_file_not_found(tmp_path) -> None:
    with pytest.raises(FileNotFoundError):
        next(iter_event_batches(tmp_path / "absent.parquet"))
    with pytest.raises(FileNotFoundError):
        tape_row_count(tmp_path / "absent.parquet")


def test_iter_event_batches_streams_small_parquet(tmp_path) -> None:
    frame = pl.DataFrame({"a": list(range(7)), "b": ["x"] * 7})
    path = tmp_path / "tape.parquet"
    frame.write_parquet(path)

    batches = list(iter_event_batches(path, columns=["a"], batch_rows=3))

    assert [len(batch) for batch in batches] == [3, 3, 1]
    assert pl.concat(batches)["a"].to_list() == list(range(7))
    assert tape_row_count(path) == 7
