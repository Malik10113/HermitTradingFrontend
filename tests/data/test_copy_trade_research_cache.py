"""Tests for the copy-trade prepared-data cache."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import polars as pl
import pytest

from backend.data.copy_trade.research import cache
from backend.data.copy_trade.research.cache import (
    CACHE_SCHEMA,
    cache_key,
    entry_dir,
    prune,
    read_prepared,
    write_prepared,
)


def _key(**overrides: object) -> str:
    payload: dict[str, object] = {
        "namespace": "prepared",
        "dataset_version": "sha256:abc",
        "schema_version": "frames-1",
        "inputs": {"delay": 5, "tokens": ["a", "b"]},
    }
    payload.update(overrides)
    return cache_key(**payload)  # type: ignore[arg-type]


def _frames() -> dict[str, pl.DataFrame]:
    trades = pl.DataFrame(
        {
            "token_id": pl.Series(["tok-a", "tok-b"], dtype=pl.Utf8),
            "ts_ns": pl.Series([1, 2], dtype=pl.Int64),
            "price": pl.Series([0.4, 0.55], dtype=pl.Float64),
            "count": pl.Series([3, 4], dtype=pl.Int32),
        }
    )
    signal = pl.DataFrame(
        {
            "flagged": pl.Series([True], dtype=pl.Boolean),
            "wallet": pl.Series(["0xabc"], dtype=pl.Utf8),
        }
    )
    return {"trades": trades, "signal": signal}


def _write(root: Path, key: str | None = None) -> tuple[Path, str]:
    key = key or _key()
    path = write_prepared(
        root, key, _frames(), meta={"dataset_version": "sha256:abc", "note": "unit"}
    )
    return path, key


# ---------------------------------------------------------------------------
# round-trip
# ---------------------------------------------------------------------------


def test_round_trip_preserves_columns_dtypes_and_rows(tmp_path: Path) -> None:
    path, key = _write(tmp_path)
    assert path == entry_dir(tmp_path, key)

    got = read_prepared(tmp_path, key)
    assert got is not None
    assert list(got) == ["trades", "signal"]
    assert got["trades"].equals(_frames()["trades"])
    assert got["signal"].equals(_frames()["signal"])
    assert got["trades"].columns == ["token_id", "ts_ns", "price", "count"]
    assert got["trades"].dtypes == [pl.Utf8, pl.Int64, pl.Float64, pl.Int32]


def test_write_stores_meta_without_timestamps(tmp_path: Path) -> None:
    path, key = _write(tmp_path)
    meta = json.loads((path / "meta.json").read_text())
    assert meta["schema"] == CACHE_SCHEMA
    assert meta["key"] == key
    assert meta["frames"] == {"trades": 2, "signal": 1}
    assert meta["meta"] == {"dataset_version": "sha256:abc", "note": "unit"}


def test_entry_dir_shards_by_key_prefix(tmp_path: Path) -> None:
    assert entry_dir(tmp_path, "abcdef") == tmp_path / "ab" / "abcdef"


# ---------------------------------------------------------------------------
# key
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "overrides",
    [
        {"namespace": "other"},
        {"dataset_version": "sha256:def"},
        {"schema_version": "frames-2"},
        {"inputs": {"delay": 6, "tokens": ["a", "b"]}},
        {"inputs": {"delay": 5, "tokens": ["a", "c"]}},
        {"inputs": {"delay": 5}},
    ],
)
def test_key_changes_with_every_component(overrides: dict[str, object]) -> None:
    assert _key(**overrides) != _key()


def test_key_is_stable_for_equal_inputs() -> None:
    assert _key() == _key()


def test_key_has_no_timestamp_and_is_stable_across_seconds() -> None:
    before = _key()
    start = int(time.time())
    time.sleep(1.05)
    after = _key()
    assert before == after
    assert before.isalnum() and before == before.lower() and len(before) == 64
    assert str(start) not in before
    assert str(start + 1) not in before


def test_key_is_insensitive_to_input_ordering() -> None:
    assert cache_key(
        namespace="prepared",
        dataset_version="sha256:abc",
        schema_version="frames-1",
        inputs={"a": 1, "b": 2},
    ) == cache_key(
        namespace="prepared",
        dataset_version="sha256:abc",
        schema_version="frames-1",
        inputs={"b": 2, "a": 1},
    )


# ---------------------------------------------------------------------------
# invalid frame names
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["Trades", "1trades", "trade-set", "trade set", "", "a/b", "_x"])
def test_invalid_frame_name_raises(tmp_path: Path, name: str) -> None:
    with pytest.raises(ValueError):
        write_prepared(tmp_path, _key(), {name: pl.DataFrame({"x": [1]})}, meta={})
    assert not entry_dir(tmp_path, _key()).exists()


# ---------------------------------------------------------------------------
# misses
# ---------------------------------------------------------------------------


def test_miss_when_no_directory(tmp_path: Path) -> None:
    assert read_prepared(tmp_path, _key()) is None


def test_miss_when_meta_removed(tmp_path: Path) -> None:
    path, key = _write(tmp_path)
    (path / "meta.json").unlink()
    assert read_prepared(tmp_path, key) is None


def test_miss_when_directory_has_frames_but_no_meta(tmp_path: Path) -> None:
    entry = entry_dir(tmp_path, _key())
    entry.mkdir(parents=True)
    pl.DataFrame({"x": [1]}).write_parquet(entry / "trades.parquet")
    assert read_prepared(tmp_path, _key()) is None


def test_miss_on_schema_mismatch(tmp_path: Path) -> None:
    path, key = _write(tmp_path)
    meta = json.loads((path / "meta.json").read_text())
    meta["schema"] = "some_other_schema"
    (path / "meta.json").write_text(json.dumps(meta))
    assert read_prepared(tmp_path, key) is None


def test_miss_on_key_mismatch(tmp_path: Path) -> None:
    path, key = _write(tmp_path)
    meta = json.loads((path / "meta.json").read_text())
    meta["key"] = "0" * 64
    (path / "meta.json").write_text(json.dumps(meta))
    assert read_prepared(tmp_path, key) is None


def test_miss_when_a_frame_is_deleted(tmp_path: Path) -> None:
    path, key = _write(tmp_path)
    (path / "signal.parquet").unlink()
    assert read_prepared(tmp_path, key) is None


@pytest.mark.parametrize("payload", ["{", "not json", "[]", ""])
def test_miss_on_invalid_meta_json(tmp_path: Path, payload: str) -> None:
    path, key = _write(tmp_path)
    (path / "meta.json").write_text(payload)
    assert read_prepared(tmp_path, key) is None


def test_miss_when_meta_names_an_unexpected_frame(tmp_path: Path) -> None:
    path, key = _write(tmp_path)
    meta = json.loads((path / "meta.json").read_text())
    meta["frames"]["ghost"] = 1
    (path / "meta.json").write_text(json.dumps(meta))
    assert read_prepared(tmp_path, key) is None


# ---------------------------------------------------------------------------
# atomicity
# ---------------------------------------------------------------------------


def test_failed_publish_leaves_no_entry_and_cleans_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(src: str, dst: str) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(cache.os, "replace", boom)
    key = _key()
    with pytest.raises(OSError):
        write_prepared(tmp_path, key, _frames(), meta={})

    assert read_prepared(tmp_path, key) is None
    assert not entry_dir(tmp_path, key).exists()
    leftovers = [p.name for p in (tmp_path / key[:2]).iterdir()]
    assert leftovers == []


def test_rewrite_replaces_existing_entry(tmp_path: Path) -> None:
    _, key = _write(tmp_path)
    replaced = {"trades": pl.DataFrame({"x": pl.Series([7], dtype=pl.Int64)})}
    write_prepared(tmp_path, key, replaced, meta={"note": "second"})

    got = read_prepared(tmp_path, key)
    assert got is not None
    assert list(got) == ["trades"]
    assert got["trades"].equals(replaced["trades"])
    meta = json.loads((entry_dir(tmp_path, key) / "meta.json").read_text())
    assert meta["meta"] == {"note": "second"}
    assert [p.name for p in (tmp_path / key[:2]).iterdir()] == [key]


# ---------------------------------------------------------------------------
# prune
# ---------------------------------------------------------------------------


def _seed(root: Path, count: int) -> list[str]:
    keys = []
    for i in range(count):
        key = cache_key(
            namespace="prepared",
            dataset_version="sha256:abc",
            schema_version="frames-1",
            inputs={"i": i},
        )
        _write(root, key)
        keys.append(key)
    return keys


def _stamp(root: Path, key: str, mtime: float) -> None:
    entry = entry_dir(root, key)
    for path in [entry, *entry.iterdir()]:
        os.utime(path, (mtime, mtime))


def test_prune_drops_oldest_entries_first(tmp_path: Path) -> None:
    keys = _seed(tmp_path, 3)
    base = 1_700_000_000.0
    for offset, key in enumerate(keys):
        _stamp(tmp_path, key, base + 10 * offset)

    removed = prune(tmp_path, max_entries=2, max_bytes=10**12)

    assert removed == [keys[0]]
    assert not entry_dir(tmp_path, keys[0]).exists()
    for key in keys[1:]:
        got = read_prepared(tmp_path, key)
        assert got is not None
        assert got["trades"].equals(_frames()["trades"])


def test_prune_enforces_the_byte_cap(tmp_path: Path) -> None:
    keys = _seed(tmp_path, 3)
    base = 1_700_000_000.0
    for offset, key in enumerate(keys):
        _stamp(tmp_path, key, base + 10 * offset)
    newest = entry_dir(tmp_path, keys[2])
    newest_bytes = sum(p.stat().st_size for p in newest.rglob("*") if p.is_file())

    removed = prune(tmp_path, max_entries=100, max_bytes=newest_bytes)

    assert removed == keys[:2]
    assert entry_dir(tmp_path, keys[2]).is_dir()


def test_prune_zero_cap_removes_every_entry_but_not_other_dirs(tmp_path: Path) -> None:
    keys = _seed(tmp_path, 2)
    bystander = tmp_path / "zz" / "not_an_entry"
    bystander.mkdir(parents=True)
    (bystander / "note.txt").write_text("keep me")

    removed = prune(tmp_path, max_entries=0, max_bytes=DEFAULT_BYTES)

    assert sorted(removed) == sorted(keys)
    assert bystander.is_dir()
    assert (bystander / "note.txt").read_text() == "keep me"


DEFAULT_BYTES = cache.DEFAULT_MAX_BYTES


def test_prune_is_a_noop_within_caps(tmp_path: Path) -> None:
    keys = _seed(tmp_path, 2)
    assert prune(tmp_path, max_entries=10, max_bytes=DEFAULT_BYTES) == []
    for key in keys:
        assert read_prepared(tmp_path, key) is not None


def test_prune_missing_root_is_empty(tmp_path: Path) -> None:
    assert prune(tmp_path / "absent", max_entries=0) == []
