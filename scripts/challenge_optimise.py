#!/usr/bin/env python3
"""Funded-challenge policy search (C4 output). Body owned by atom F1-E2 (wave 2).

Contract (frozen): see build_parser / run / main below; outputs under the out dir:
``search.parquet``, ``robust.parquet``, ``manifest.json`` (schema
``challenge_optimise_manifest_v1``). Research only: no orders, no claim of gain.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

MANIFEST_SCHEMA = "challenge_optimise_manifest_v1"
SEARCH_FILE = "search.parquet"
ROBUST_FILE = "robust.parquet"
MANIFEST_FILE = "manifest.json"


class CliError(ValueError):
    pass


def build_parser() -> argparse.ArgumentParser:
    raise NotImplementedError


def run(argv: Sequence[str] | None = None) -> Path:
    raise NotImplementedError


def main(argv: Sequence[str] | None = None) -> int:
    raise NotImplementedError


if __name__ == "__main__":
    raise SystemExit(main())
