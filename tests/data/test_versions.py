"""Data-version hashing is checkout-independent and content-derived."""

from __future__ import annotations

import shutil
from datetime import datetime, timezone
from pathlib import Path

from backend import config
from backend.data import versions


def _write(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"deterministic artifact bytes")


def test_data_version_does_not_depend_on_the_checkout_path(tmp_path, monkeypatch):
    """The same ``var/`` contents under two roots must hash the same.

    Absolute paths in the fingerprint previously made a copied worktree look
    like different data, so every existing run was reported as orphaned.
    """
    first_root = tmp_path / "checkout-a"
    second_root = tmp_path / "checkout-b"
    first = first_root / "var/lifecycle/match_lifecycle.parquet"
    second = second_root / "var/lifecycle/match_lifecycle.parquet"
    _write(first)
    second.parent.mkdir(parents=True, exist_ok=True)
    # copy2 keeps size and mtime_ns identical; both are part of the fingerprint.
    shutil.copy2(first, second)

    monkeypatch.setattr(config, "VAR_DIR", first_root / "var")
    version_a = versions.compute_version([(first, None)], "fixture-1")

    monkeypatch.setattr(config, "VAR_DIR", second_root / "var")
    version_b = versions.compute_version([(second, None)], "fixture-1")

    assert version_a == version_b


def test_missing_file_hash_is_checkout_independent(tmp_path, monkeypatch):
    """A missing optional artifact must not make the version path-dependent."""
    first_root = tmp_path / "checkout-a"
    second_root = tmp_path / "checkout-b"
    first = first_root / "var/settlement/settlement.parquet"
    second = second_root / "var/settlement/settlement.parquet"
    assert not first.exists() and not second.exists()

    monkeypatch.setattr(config, "VAR_DIR", first_root / "var")
    version_a = versions.compute_version([(first, None)], "fixture-1")

    monkeypatch.setattr(config, "VAR_DIR", second_root / "var")
    version_b = versions.compute_version([(second, None)], "fixture-1")

    assert version_a == version_b


def test_data_version_changes_with_content(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "VAR_DIR", tmp_path / "var")
    path = tmp_path / "var/settlement/settlement.parquet"
    _write(path)
    before = versions.compute_version([(path, None)], "fixture-1")

    replacement = tmp_path / "replacement.parquet"
    replacement.write_bytes(b"different bytes")
    shutil.copyfile(replacement, path)
    after = versions.compute_version([(path, None)], "fixture-1")

    assert before != after


def _write_factor_inputs(tmp_path: Path) -> tuple[Path, Path, Path]:
    """Minimal registered sources for ``factor_data_version`` (no clock, no net)."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    root = tmp_path / "data"
    tape = root / "polymarket/football/football_moneyline_tape.parquet"
    results = root / "results/polymarket_markets.parquet"
    markets = root / "polymarket/sii/markets.parquet"
    for path in (tape, results, markets):
        path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(
        pa.table({"timestamp": [1_700_000_000, 1_700_000_060]}), tape
    )
    pq.write_table(pa.table({"market_id": ["m1"]}), results)
    _write_markets(markets, [datetime(2024, 10, 22, tzinfo=timezone.utc)])
    return tape, results, markets


def _write_markets(path: Path, end_dates: list[datetime]) -> None:
    import pyarrow as pa
    import pyarrow.parquet as pq

    pq.write_table(
        pa.table(
            {
                "condition_id": [f"cond-{index}" for index in range(len(end_dates))],
                "end_date": pa.array(end_dates, type=pa.timestamp("us", tz="UTC")),
            }
        ),
        path,
    )


def test_factor_data_version_hashes_the_markets_input(tmp_path, monkeypatch):
    """A markets edit must move the version; an untouched file must not.

    ``config.MARKETS.end_date`` is a term of the ``resolved_ts`` lower bound, so
    two different resolutions must never share one factor data version.
    """
    tape, results, markets = _write_factor_inputs(tmp_path)
    monkeypatch.setattr(config, "FOOTBALL_TAPE", tape)
    monkeypatch.setattr(config, "MARKETS_RESULTS", results)
    monkeypatch.setattr(config, "MARKETS", markets)
    monkeypatch.setattr(
        config, "LIFECYCLE_PATH", tmp_path / "var/lifecycle/match_lifecycle.parquet"
    )
    monkeypatch.setattr(
        config, "DATA_VERSIONS_PATH", tmp_path / "var/data_versions.json"
    )

    first = versions.factor_data_version()
    assert versions.factor_data_version() == first

    original = tmp_path / "markets-original.parquet"
    shutil.copy2(markets, original)

    # A row added and the published end_date moved later: rows and coverage move.
    _write_markets(
        markets,
        [
            datetime(2024, 10, 22, tzinfo=timezone.utc),
            datetime(2024, 11, 5, tzinfo=timezone.utc),
        ],
    )
    assert versions.factor_data_version() != first

    # Restoring the exact bytes (size and mtime_ns) restores the version.
    shutil.copy2(original, markets)
    assert versions.factor_data_version() == first
