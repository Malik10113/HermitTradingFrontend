"""Append-only holdout ledger (atom A5).

File format: JSON Lines, one object per reveal.  Each object holds every
``RevealRecord`` field plus ``prev_sha256``: the sha256 hex digest of the file
bytes that precede the line (``""`` for the first line).  Lines are canonical
JSON (sorted keys, compact separators) followed by ``"\\n"``.

The chain makes tampering detectable: changing any earlier byte changes the
digest that the next line must carry, so ``read_ledger`` fails on the first
line after the change.  The file is never rewritten or truncated; a reveal is
an append under an exclusive ``flock`` followed by ``fsync``, and the chain is
re-verified under the lock before anything is written.

This module is independent of ``backend/jobs/state.py`` (the SQLite job ledger).
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
from dataclasses import fields
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backend.data.copy_trade.edge import contracts as C

BUILDER_VERSION = "edge.ledger.v1"

_RECORD_FIELDS = tuple(f.name for f in fields(C.RevealRecord))
_LINE_KEYS = frozenset(_RECORD_FIELDS) | {"prev_sha256"}
_STRING_FIELDS = ("universe", "registration_hash", "split", "variant", "ts_utc", "code_sha", "prev_sha256")


def default_path() -> Path:
    """``backend.config.VAR_DIR / 'edge' / 'holdout_ledger.jsonl'``."""

    from backend import config

    return config.VAR_DIR / "edge" / "holdout_ledger.jsonl"


def _resolve(path: Path | None) -> Path:
    return default_path() if path is None else Path(path)


def _parse_utc(ts: str) -> str:
    """Validate an ISO-8601 UTC timestamp and return its canonical ``...Z`` form.

    Only a literal ``Z`` or ``+00:00`` suffix is accepted.  Naive timestamps and
    non-UTC offsets raise ``ValueError``.
    """

    if not isinstance(ts, str):
        raise ValueError(f"now_utc must be a string, got {type(ts).__name__}")
    if ts.endswith("Z"):
        body = ts[:-1]
    elif ts.endswith("+00:00"):
        body = ts[:-6]
    else:
        raise ValueError(f"now_utc must be timezone-aware UTC ('Z' or '+00:00'): {ts!r}")
    if len(body) < 11 or body[10] != "T":
        raise ValueError(f"now_utc must use the ISO-8601 'T' separator: {ts!r}")
    try:
        parsed = datetime.fromisoformat(body)
    except ValueError as exc:
        raise ValueError(f"now_utc is not ISO-8601: {ts!r}") from exc
    if parsed.tzinfo is not None:
        raise ValueError(f"now_utc must carry only a 'Z' or '+00:00' offset: {ts!r}")
    return parsed.replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z")


def _warning_for(reveal_index: int) -> str | None:
    """Repeated reveals of one key carry a warning; the first reveal is clean."""

    if reveal_index == 1:
        return None
    if reveal_index == 2:
        return "second_reveal"
    return f"reveal_{reveal_index}"


def _check_line(obj: Any, line_no: int) -> dict[str, Any]:
    if not isinstance(obj, dict):
        raise ValueError(f"ledger line {line_no}: not a JSON object")
    if set(obj) != _LINE_KEYS:
        raise ValueError(
            f"ledger line {line_no}: keys {sorted(obj)} do not match {sorted(_LINE_KEYS)}"
        )
    for name in _STRING_FIELDS:
        if not isinstance(obj[name], str):
            raise ValueError(f"ledger line {line_no}: field {name!r} must be a string")
    if not isinstance(obj["reveal_index"], int) or isinstance(obj["reveal_index"], bool):
        raise ValueError(f"ledger line {line_no}: reveal_index must be an integer")
    if not isinstance(obj["code_dirty"], bool):
        raise ValueError(f"ledger line {line_no}: code_dirty must be a boolean")
    if obj["warning"] is not None and not isinstance(obj["warning"], str):
        raise ValueError(f"ledger line {line_no}: warning must be a string or null")
    return obj


def _parse_bytes(data: bytes) -> list[C.RevealRecord]:
    """Parse and verify a whole ledger held in memory.

    Checks, per line: JSON object with exactly the expected keys, canonical
    serialisation, a trailing newline, the ``prev_sha256`` chain, and that
    ``reveal_index`` and ``warning`` agree with the number of earlier reveals of
    the same key.  Any failure raises ``ValueError`` naming the line number.
    """

    records: list[C.RevealRecord] = []
    seen: dict[tuple[str, str, str], int] = {}
    prefix = hashlib.sha256()
    pos = 0
    line_no = 0
    while pos < len(data):
        line_no += 1
        nl = data.find(b"\n", pos)
        if nl == -1:
            raise ValueError(f"ledger line {line_no}: truncated (no trailing newline)")
        raw = data[pos:nl]
        try:
            obj = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"ledger line {line_no}: corrupt JSON ({exc})") from exc
        obj = _check_line(obj, line_no)
        if C.canonical_json(obj).encode("utf-8") != raw:
            raise ValueError(f"ledger line {line_no}: not in canonical form")
        expected_prev = prefix.hexdigest() if line_no > 1 else ""
        if obj["prev_sha256"] != expected_prev:
            raise ValueError(
                f"ledger line {line_no}: prev_sha256 chain broken "
                f"(want {expected_prev!r}, got {obj['prev_sha256']!r})"
            )
        key = (obj["universe"], obj["registration_hash"], obj["split"])
        index = seen.get(key, 0) + 1
        if obj["reveal_index"] != index or obj["warning"] != _warning_for(index):
            raise ValueError(
                f"ledger line {line_no}: reveal_index/warning inconsistent for key {key} "
                f"(want index {index})"
            )
        seen[key] = index
        records.append(C.RevealRecord(**{name: obj[name] for name in _RECORD_FIELDS}))
        prefix.update(data[pos : nl + 1])
        pos = nl + 1
    return records


def _load(path: Path) -> tuple[list[C.RevealRecord], bytes]:
    if not path.exists():
        return [], b""
    data = path.read_bytes()
    return _parse_bytes(data), data


def _count_key(records: list[C.RevealRecord], universe: str, registration_hash: str, split: str) -> int:
    return sum(
        1
        for r in records
        if r.universe == universe and r.registration_hash == registration_hash and r.split == split
    )


def _fsync_dir(directory: Path) -> None:
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def read_ledger(path: Path | None = None) -> list[C.RevealRecord]:
    """All records in file order; a corrupt line raises."""

    records, _ = _load(_resolve(path))
    return records


def reveal_count(universe: str, registration_hash: str, split: str, *, path: Path | None = None) -> int:
    """Reveals so far for the key."""

    return _count_key(read_ledger(path), universe, registration_hash, split)


def variant_count(universe: str, *, path: Path | None = None) -> int:
    """Distinct (registration_hash, variant) recorded for the universe."""

    return len(
        {(r.registration_hash, r.variant) for r in read_ledger(path) if r.universe == universe}
    )


def record_reveal(universe: str, registration_hash: str, split: str, *, variant: str, code_sha: str, code_dirty: bool, now_utc: str, path: Path | None = None) -> C.RevealRecord:
    """Append one record (fsync).  reveal_index = previous count + 1; index >= 2 sets a warning.
    The file is never rewritten; existing bytes are preserved exactly."""

    for name, value in (
        ("universe", universe), ("registration_hash", registration_hash), ("split", split),
        ("variant", variant), ("code_sha", code_sha),
    ):
        if not isinstance(value, str) or not value:
            raise ValueError(f"{name} must be a non-empty string")
    if not isinstance(code_dirty, bool):
        raise ValueError("code_dirty must be a boolean")
    ts_utc = _parse_utc(now_utc)

    target = _resolve(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    created = not target.exists()
    with open(target, "a+b") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            fh.seek(0)
            existing = fh.read()
            # Verify under the lock; a broken or tampered ledger is never extended.
            records = _parse_bytes(existing)
            index = _count_key(records, universe, registration_hash, split) + 1
            record = C.RevealRecord(
                universe=universe,
                registration_hash=registration_hash,
                split=split,
                reveal_index=index,
                variant=variant,
                ts_utc=ts_utc,
                code_sha=code_sha,
                code_dirty=code_dirty,
                warning=_warning_for(index),
            )
            line_obj: dict[str, Any] = {name: getattr(record, name) for name in _RECORD_FIELDS}
            line_obj["prev_sha256"] = hashlib.sha256(existing).hexdigest() if existing else ""
            line = (C.canonical_json(line_obj) + "\n").encode("utf-8")
            # "a+b" writes always land at end-of-file; nothing before is touched.
            fh.write(line)
            fh.flush()
            os.fsync(fh.fileno())
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    if created:
        _fsync_dir(target.parent)
    return record
