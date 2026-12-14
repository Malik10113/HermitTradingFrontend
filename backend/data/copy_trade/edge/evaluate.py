"""Evaluator (atom C4): T0/T1/T2, MDE rule, ledger reveal, manifest.

Skeleton stub (Wave 0).  Signatures are frozen; see ``contracts.py``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Sequence

import polars as pl

from backend.data.copy_trade.edge import contracts as C

BUILDER_VERSION = "edge.evaluate.v1"


def evaluate_registration(acted: pl.DataFrame, *, matched: pl.DataFrame, baselines: dict[str, pl.DataFrame], logloss: dict[str, float], n_test_matches: int, registration_hash: str) -> list[C.EvalResult]:
    """Apply §2.2 tests and the §2.3 power rule; returns T0, T1, T2a per baseline, T2b."""

    raise NotImplementedError


def build_manifest(*, registration: dict[str, Any], layer_versions: dict[str, str], results: list[C.EvalResult], exec_mix: dict[str, int], extra: dict[str, Any]) -> dict[str, Any]:
    """§5 manifest: registration hash, layer versions, code sha + dirty, fee regime, exec_source mix
    and fallback rate, book coverage window, MDE, verdicts."""

    raise NotImplementedError


def render_note(manifest: dict[str, Any]) -> str:
    """Markdown note whose every number is read from the manifest."""

    raise NotImplementedError
