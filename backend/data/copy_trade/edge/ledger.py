"""Append-only holdout ledger (atom A5).

Skeleton stub (Wave 0).  Signatures are frozen; see ``contracts.py``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Sequence

import polars as pl

from backend.data.copy_trade.edge import contracts as C

BUILDER_VERSION = "edge.ledger.v1"


def default_path() -> Path:
    """``backend.config.VAR_DIR / 'edge' / 'holdout_ledger.jsonl'``."""

    raise NotImplementedError


def read_ledger(path: Path | None = None) -> list[C.RevealRecord]:
    """All records in file order; a corrupt line raises."""

    raise NotImplementedError


def reveal_count(universe: str, registration_hash: str, split: str, *, path: Path | None = None) -> int:
    """Reveals so far for the key."""

    raise NotImplementedError


def variant_count(universe: str, *, path: Path | None = None) -> int:
    """Distinct (registration_hash, variant) recorded for the universe."""

    raise NotImplementedError


def record_reveal(universe: str, registration_hash: str, split: str, *, variant: str, code_sha: str, code_dirty: bool, now_utc: str, path: Path | None = None) -> C.RevealRecord:
    """Append one record (fsync).  reveal_index = previous count + 1; index >= 2 sets a warning.
    The file is never rewritten; existing bytes are preserved exactly."""

    raise NotImplementedError
