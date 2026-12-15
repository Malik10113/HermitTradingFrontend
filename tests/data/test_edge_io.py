"""Tests for the shared edge Parquet writer (edge/io.py).

The reference writers below are verbatim copies of the private helpers that the edge modules
used before the move.  Two variants existed, differing only in temporary-file naming: a fixed
``.tmp`` suffix (run_r5, run_skill) and a ``.tmp-<pid>`` suffix (run_models, features, spine,
pipeline).  The output bytes must be identical for both, so the new writer is compared with
each reference on the same synthetic frame.  Synthetic frames only; nothing reads var/ or the
sibling data repository.
"""

from __future__ import annotations

import os
from pathlib import Path

import polars as pl

from backend.data.copy_trade.edge import features as FE
from backend.data.copy_trade.edge import pipeline as P
from backend.data.copy_trade.edge import run_models as RM
from backend.data.copy_trade.edge import run_r5 as R5
from backend.data.copy_trade.edge import run_skill as RS
from backend.data.copy_trade.edge import spine as S
from backend.data.copy_trade.edge.io import atomic_write_parquet


def _frame() -> pl.DataFrame:
    return pl.DataFrame(
        {
            "match_key": ["m1", "m1", "m2", "m3"],
            "ts_s": pl.Series([1_767_225_600, 1_767_225_660, 1_767_225_720, None], dtype=pl.Int64),
            "price": pl.Series([0.25, None, 0.5, 0.75], dtype=pl.Float64),
            "is_taker": [True, False, True, None],
            "token_key": ["c1:YES", "c1:NO", "c2:YES", "c3:NO"],
        }
    )


def _reference_fixed_suffix(frame: pl.DataFrame, path: Path) -> None:
    """Verbatim body of the run_r5 / run_skill ``_write_parquet`` before the move."""

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    frame.write_parquet(tmp, compression="zstd", statistics=False)
    tmp.replace(path)


def _reference_pid_suffix(frame: pl.DataFrame, path: Path) -> None:
    """Verbatim body of the run_models / features / spine / pipeline helpers before the move."""

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    frame.write_parquet(tmp, compression="zstd", statistics=False)
    os.replace(tmp, path)


def test_writer_bytes_equal_fixed_suffix_reference(tmp_path: Path) -> None:
    frame = _frame()
    ref = tmp_path / "ref" / "frame.parquet"
    new = tmp_path / "new" / "frame.parquet"
    _reference_fixed_suffix(frame, ref)
    atomic_write_parquet(frame, new)
    assert new.read_bytes() == ref.read_bytes()


def test_writer_bytes_equal_pid_suffix_reference(tmp_path: Path) -> None:
    frame = _frame()
    ref = tmp_path / "ref" / "frame.parquet"
    new = tmp_path / "new" / "frame.parquet"
    _reference_pid_suffix(frame, ref)
    atomic_write_parquet(frame, new)
    assert new.read_bytes() == ref.read_bytes()


def test_writer_is_deterministic_and_round_trips(tmp_path: Path) -> None:
    frame = _frame()
    first = tmp_path / "a.parquet"
    second = tmp_path / "b.parquet"
    atomic_write_parquet(frame, first)
    atomic_write_parquet(frame, second)
    assert first.read_bytes() == second.read_bytes()
    assert pl.read_parquet(first).equals(frame)


def test_writer_creates_parent_and_leaves_no_temp_file(tmp_path: Path) -> None:
    target = tmp_path / "nested" / "deeper" / "out.parquet"
    atomic_write_parquet(_frame(), target)
    assert target.is_file()
    assert sorted(p.name for p in target.parent.iterdir()) == ["out.parquet"]


def test_writer_replaces_existing_file(tmp_path: Path) -> None:
    target = tmp_path / "out.parquet"
    atomic_write_parquet(_frame(), target)
    replacement = pl.DataFrame({"x": pl.Series([1, 2], dtype=pl.Int64)})
    atomic_write_parquet(replacement, target)
    assert pl.read_parquet(target).equals(replacement)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["out.parquet"]


def test_private_helpers_still_write_reference_bytes(tmp_path: Path) -> None:
    """Each private helper now delegates to the shared writer and keeps its bytes."""

    frame = _frame()
    ref_fixed = tmp_path / "ref_fixed.parquet"
    ref_pid = tmp_path / "ref_pid.parquet"
    _reference_fixed_suffix(frame, ref_fixed)
    _reference_pid_suffix(frame, ref_pid)

    fixed_helpers = [R5._write_parquet, RS._write_parquet]
    pid_helpers = [RM._write_parquet, FE._write_atomic, S._write_parquet_atomic, P._write_parquet_atomic]

    for i, helper in enumerate(fixed_helpers):
        out = tmp_path / f"fixed_{i}" / "frame.parquet"
        helper(frame, out)
        assert out.read_bytes() == ref_fixed.read_bytes()
    for i, helper in enumerate(pid_helpers):
        out = tmp_path / f"pid_{i}" / "frame.parquet"
        helper(frame, out)
        assert out.read_bytes() == ref_pid.read_bytes()
