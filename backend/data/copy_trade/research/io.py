"""Atomic writes, content digests and repo-relative paths for research scripts.

Every function is a verbatim move of a copy that appears identically in the
copy-trade scripts; output bytes and temporary-file naming are unchanged.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

import polars as pl

from backend import config


def atomic_write_text(path: Path, text: str) -> None:
    """Write UTF-8 text to a sibling temp file, then replace ``path``."""

    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


def atomic_write_json_indent(path: Path, payload: dict[str, Any]) -> None:
    """Write sorted, two-space-indented JSON with a trailing newline."""

    atomic_write_text(
        path,
        json.dumps(payload, sort_keys=True, indent=2, allow_nan=False) + "\n",
    )


def atomic_write_parquet(frame: pl.DataFrame, path: Path) -> None:
    """Write a Parquet file atomically via a sibling temp file."""

    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    frame.write_parquet(temporary)
    os.replace(temporary, path)


def sha256_file(path: Path) -> str:
    """Bare lowercase hex SHA-256 of a file, read in 1 MiB chunks."""

    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def relative_path(path: Path) -> str:
    """Path relative to the repository root or the var parent, else as given."""

    resolved = path.resolve()
    for base in (config.ROOT, Path(config.VAR_DIR).resolve().parent):
        try:
            return str(resolved.relative_to(base))
        except ValueError:
            continue
    return str(path)
