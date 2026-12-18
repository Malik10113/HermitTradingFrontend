"""Partition selection for the compact L2 book store (``backend.data.books._files``).

Uses a temporary tree of empty ``data_0.parquet`` files; ``_files`` only looks at
paths, so no parquet is read.  ``BOOKS_DIR`` is monkeypatched, so the real store
is never touched.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

import backend.data.books as books


def _make_tree(root: Path, months: list[str], leagues: list[str]) -> None:
    for month in months:
        for league in leagues:
            part = root / f"year_month={month}" / f"league={league}"
            part.mkdir(parents=True, exist_ok=True)
            (part / "data_0.parquet").write_bytes(b"")


def _months_selected(files: list[Path]) -> set[str]:
    return {p.parent.parent.name.split("=", 1)[1] for p in files}


ALL_MONTHS = [
    "2025-09",
    "2025-10",
    "2025-11",
    "2025-12",
    *[f"2026-{m:02d}" for m in range(1, 13)],
    "2027-01",
    "2027-02",
]


@pytest.fixture
def books_root(tmp_path, monkeypatch) -> Path:
    root = tmp_path / "books"
    _make_tree(root, ALL_MONTHS, ["epl", "football"])
    monkeypatch.setattr(books, "BOOKS_DIR", root)
    return root


def test_month_end_event_includes_next_month_and_three_previous(books_root) -> None:
    event = datetime(2026, 3, 31, 20, 0, tzinfo=UTC)
    selected = _months_selected(books._files("epl", event))

    assert selected == {"2025-12", "2026-01", "2026-02", "2026-03", "2026-04"}
    assert "2026-05" not in selected  # +2
    assert "2025-11" not in selected  # -4


def test_event_month_start_also_includes_next_month(books_root) -> None:
    event = "2026-06-01T12:00:00Z"
    selected = _months_selected(books._files("epl", event))

    assert selected == {"2026-03", "2026-04", "2026-05", "2026-06", "2026-07"}


def test_league_filter_applies_to_every_month(books_root) -> None:
    event = datetime(2026, 3, 31, 20, 0, tzinfo=UTC)
    files = books._files("epl", event)

    assert files, "expected partitions for the window"
    assert all(p.parent.name == "league=epl" for p in files)
    assert len(files) == 5


def test_no_league_returns_every_league_in_window(books_root) -> None:
    event = datetime(2026, 3, 31, 20, 0, tzinfo=UTC)
    files = books._files(None, event)

    assert len(files) == 10
    assert {p.parent.name for p in files} == {"league=epl", "league=football"}


def test_event_date_none_returns_all_months_sorted(books_root) -> None:
    files = books._files("epl", None)

    assert _months_selected(files) == set(ALL_MONTHS)
    assert files == sorted(files)


def test_missing_books_dir_returns_empty(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(books, "BOOKS_DIR", tmp_path / "does-not-exist")

    assert books._files("epl", datetime(2026, 3, 31, tzinfo=UTC)) == []
    assert books._files(None, None) == []


def test_year_rollover_includes_january_of_next_year(books_root) -> None:
    event = datetime(2026, 12, 15, 18, 0, tzinfo=UTC)
    selected = _months_selected(books._files("epl", event))

    assert selected == {"2026-09", "2026-10", "2026-11", "2026-12", "2027-01"}
    assert "2027-02" not in selected
