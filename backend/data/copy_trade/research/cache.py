"""Keyed, atomic, LRU-pruned cache for immutable prepared research frames.

Implements review item 3.2 of ``docs/COPY_TRADE_CODE_REVIEW_2026-12-08.md``:
normalised BUY/SELL frames, token-id mappings, frozen cohort signals and sorted
print arrays are expensive to rebuild for every study, so they are persisted
under ``var/cache/copy_trade/prepared`` and looked up by a content-derived key.

Only *immutable* prepared frames may be cached here.  Mutable simulation state —
above all a ``PrintIndex``'s ``remaining`` pool, which is consumed as fills are
simulated — must never be stored: a second study would observe an already
spent pool and silently produce different results.  Keep that state in process.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any, Mapping

import polars as pl

CACHE_SCHEMA = "copy_trade_prepared_cache_v1"
DEFAULT_MAX_ENTRIES = 128
DEFAULT_MAX_BYTES = 2 * 1024**3  # 2 GiB

FRAME_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_META_NAME = "meta.json"
_counter = itertools.count()


def cache_key(
    *,
    namespace: str,
    dataset_version: str,
    schema_version: str,
    inputs: Mapping[str, Any],
) -> str:
    """SHA-256 hex over the canonical JSON of the key components.

    The payload covers ``(schema, namespace, dataset_version, schema_version,
    inputs)`` with sorted keys, so the same inputs always give the same key and
    any change to an input gives a new one.  No timestamp is ever included: two
    calls a second apart return the same key.
    """
    payload = {
        "schema": CACHE_SCHEMA,
        "namespace": namespace,
        "dataset_version": dataset_version,
        "schema_version": schema_version,
        "inputs": dict(inputs),
    }
    canonical = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def entry_dir(root: Path, key: str) -> Path:
    """``<root>/<key[:2]>/<key>`` — a two-character shard per key."""
    return Path(root) / key[:2] / key


def _meta_text(key: str, frames: Mapping[str, pl.DataFrame], meta: Mapping[str, Any]) -> str:
    # Top-level keys keep a fixed order and ``frames`` keeps the caller's frame
    # order (so a round-trip returns the same mapping order); ``meta`` is sorted
    # so a dict built in a different order serialises identically.  No timestamp
    # is ever written: recency comes from the filesystem.
    payload = {
        "schema": CACHE_SCHEMA,
        "key": key,
        "frames": {name: int(frame.height) for name, frame in frames.items()},
        "meta": json.loads(json.dumps(dict(meta), sort_keys=True)),
    }
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=True)


def _read_meta(directory: Path) -> dict[str, Any] | None:
    """The parsed ``meta.json`` of a well-formed entry, or ``None``."""
    try:
        raw = (directory / _META_NAME).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    try:
        loaded = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(loaded, dict):
        return None
    if loaded.get("schema") != CACHE_SCHEMA:
        return None
    if loaded.get("key") != directory.name:
        return None
    frames = loaded.get("frames")
    if not isinstance(frames, dict):
        return None
    for name, rows in frames.items():
        if not isinstance(name, str) or not FRAME_NAME_RE.match(name):
            return None
        if not isinstance(rows, int) or isinstance(rows, bool) or rows < 0:
            return None
    return loaded


def read_prepared(root: Path, key: str) -> dict[str, pl.DataFrame] | None:
    """Frames of a complete, schema-matching entry, or ``None``.

    A missing directory, a missing/corrupt/invalid ``meta.json``, a schema or
    key mismatch and a missing or unreadable frame are all plain misses: this
    function never raises for an incomplete entry, so a crashed writer can only
    cost a recomputation.
    """
    directory = entry_dir(root, key)
    if not directory.is_dir():
        return None
    meta = _read_meta(directory)
    if meta is None:
        return None
    frames: dict[str, pl.DataFrame] = {}
    for name, rows in meta["frames"].items():
        try:
            frame = pl.read_parquet(directory / f"{name}.parquet")
        except Exception:  # noqa: BLE001 - any unreadable frame is a miss
            return None
        if frame.height != rows:
            return None
        frames[name] = frame
    return frames


def _validate_frames(frames: Mapping[str, pl.DataFrame]) -> None:
    for name, frame in frames.items():
        if not isinstance(name, str) or not FRAME_NAME_RE.match(name):
            raise ValueError(
                f"invalid frame name {name!r}: expected ^[a-z][a-z0-9_]*$"
            )
        if not isinstance(frame, pl.DataFrame):
            raise ValueError(f"frame {name!r} is not a polars DataFrame")


def write_prepared(
    root: Path,
    key: str,
    frames: Mapping[str, pl.DataFrame],
    *,
    meta: Mapping[str, Any],
) -> Path:
    """Write every frame plus ``meta.json`` as one atomically published entry.

    The entry is built in a sibling temp directory and renamed into place, so a
    reader never observes a half-written entry.  An existing entry for the same
    key is swapped out the same way.
    """
    _validate_frames(frames)
    entry = entry_dir(root, key)
    shard = entry.parent
    shard.mkdir(parents=True, exist_ok=True)
    tmp = Path(
        tempfile.mkdtemp(dir=str(shard), prefix=f"{key}.tmp-{os.getpid()}-")
    )
    try:
        for name, frame in frames.items():
            frame.write_parquet(tmp / f"{name}.parquet")
        (tmp / _META_NAME).write_text(_meta_text(key, frames, meta), encoding="utf-8")
        _publish(tmp, entry)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return entry


def _publish(tmp: Path, entry: Path) -> None:
    """Atomically move ``tmp`` onto ``entry``, retiring any previous entry."""
    if not entry.exists():
        os.replace(tmp, entry)
        return
    retired = entry.with_name(f"{entry.name}.old-{os.getpid()}-{next(_counter)}")
    os.replace(entry, retired)
    try:
        os.replace(tmp, entry)
    except BaseException:
        if not entry.exists():
            os.replace(retired, entry)
        raise
    shutil.rmtree(retired, ignore_errors=True)


def _entry_size(entry: Path) -> int:
    total = 0
    for path in entry.rglob("*"):
        try:
            if path.is_file():
                total += path.stat().st_size
        except OSError:
            continue
    return total


def _entries(root: Path) -> list[Path]:
    """Every directory under ``root`` that is a well-formed cache entry."""
    found: list[Path] = []
    try:
        shards = list(Path(root).iterdir())
    except OSError:
        return found
    for shard in shards:
        if not shard.is_dir():
            continue
        try:
            candidates = list(shard.iterdir())
        except OSError:
            continue
        for candidate in candidates:
            if candidate.is_dir() and _read_meta(candidate) is not None:
                found.append(candidate)
    return found


def prune(
    root: Path,
    *,
    max_entries: int = DEFAULT_MAX_ENTRIES,
    max_bytes: int = DEFAULT_MAX_BYTES,
) -> list[str]:
    """Drop least-recently-used entries until both caps hold.

    Recency is the entry directory's ``st_mtime``, so it comes from the
    filesystem rather than from anything stored inside the entry.  Only
    well-formed entries (a ``meta.json`` naming its own directory and schema)
    are ever removed.  Returns the removed keys, oldest first.
    """
    entries = _entries(root)
    entries.sort(key=lambda path: (os.stat(path).st_mtime, path.name))
    sizes = {entry.name: _entry_size(entry) for entry in entries}
    limit_entries = max(max_entries, 0)
    limit_bytes = max(max_bytes, 0)
    total = sum(sizes.values())
    removed: list[str] = []
    for entry in entries:
        if len(entries) - len(removed) <= limit_entries and total <= limit_bytes:
            break
        shutil.rmtree(entry)
        total -= sizes[entry.name]
        removed.append(entry.name)
    return removed
