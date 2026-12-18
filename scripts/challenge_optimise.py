#!/usr/bin/env python3
"""Funded-challenge policy search (C4 output). Body owned by atom F1-E2 (wave 2).

Contract (frozen): see build_parser / run / main below; outputs under the out dir:
``search.parquet``, ``robust.parquet``, ``manifest.json`` (schema
``challenge_optimise_manifest_v1``). Research only: no orders, no claim of gain.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

import polars as pl  # noqa: E402

from backend.data.challenge.grid import default_convention_grid  # noqa: E402
from backend.data.challenge.loader import RulesError, load_conflicts, load_rules  # noqa: E402
from backend.data.challenge.optimiser import (  # noqa: E402
    KINDS,
    ROBUST_COLUMNS,
    SearchSpace,
    robust_choice,
    search,
)

MANIFEST_SCHEMA = "challenge_optimise_manifest_v1"
SEARCH_FILE = "search.parquet"
ROBUST_FILE = "robust.parquet"
MANIFEST_FILE = "manifest.json"

EDGE_NOTE = "C3 edge map not built; edges are scenario inputs, not estimates"
NOT_MODELLED: tuple[str, ...] = (
    "dynamic programming over account state",
    "edge posterior",
    "P(paid | pass)",
)


class CliError(ValueError):
    pass


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_") or "unnamed"


def _parse_float(text: str, field: str) -> float:
    try:
        value = float(text)
    except (TypeError, ValueError) as exc:
        raise CliError(f"{field}: expected a number, got {text!r}") from exc
    if not math.isfinite(value):
        raise CliError(f"{field}: must be finite, got {text!r}")
    return value


def _parse_int(text: str, field: str) -> int:
    try:
        return int(text)
    except (TypeError, ValueError) as exc:
        raise CliError(f"{field}: expected an integer, got {text!r}") from exc


def _distinct(field: str, values: list[Any]) -> tuple[Any, ...]:
    if len(set(values)) != len(values):
        raise CliError(f"{field}: duplicate values are not allowed: {values!r}")
    return tuple(values)


def _display_path(path: Path) -> str:
    try:
        return path.resolve().relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return str(path.resolve())


def _git_sha() -> str | None:
    try:
        done = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    sha = done.stdout.strip()
    return sha if done.returncode == 0 and re.fullmatch(r"[0-9a-f]{40}", sha) else None


def _atomic_write(path: Path, data: bytes) -> str:
    """Write ``data`` to ``path`` via temp file + replace; return its sha256."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        with open(tmp, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()
    return hashlib.sha256(data).hexdigest()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--firm", required=True, help="firm-rules JSON (docs/challenge/firms/...)")
    parser.add_argument(
        "--kind",
        action="append",
        default=None,
        required=True,
        metavar="fixed|capped",
        help="policy kind; repeatable",
    )
    parser.add_argument(
        "--price",
        action="append",
        default=None,
        required=True,
        metavar="P",
        help="entry price in (0, 1); repeatable",
    )
    parser.add_argument(
        "--risk",
        action="append",
        default=None,
        required=True,
        metavar="USD",
        help="cash at risk per bet in USD; repeatable",
    )
    parser.add_argument(
        "--bets-per-day",
        action="append",
        default=None,
        required=True,
        metavar="N",
        help="bets per day (positive integer); repeatable",
    )
    parser.add_argument(
        "--edge",
        action="append",
        default=None,
        metavar="E",
        help="scenario edge: win_prob = price + E; repeatable (default 0.0)",
    )
    parser.add_argument("--half-spread", default="0.0", metavar="H", help="half spread (default 0.0)")
    parser.add_argument("--n-paths", default="10000", metavar="N", help="paths per grid cell (default 10000)")
    parser.add_argument("--seed", required=True, metavar="S", help="RNG seed, 0 <= S < 2**63")
    parser.add_argument(
        "--out",
        default=None,
        metavar="DIR",
        help="output dir (default var/challenge/optimise/<firm>_<plan>_<rules_hash[:12]>_<space_hash[:12]>/)",
    )
    return parser


def run(argv: Sequence[str] | None = None) -> Path:
    args = build_parser().parse_args(argv)

    kinds = _distinct("--kind", list(args.kind))
    for kind in kinds:
        if kind not in KINDS:
            raise CliError(f"--kind must be one of {list(KINDS)}: {kind!r}")
    prices = _distinct("--price", [_parse_float(t, "--price") for t in args.price])
    risks_usd = _distinct("--risk", [_parse_float(t, "--risk") for t in args.risk])
    bets_per_day = _distinct("--bets-per-day", [_parse_int(t, "--bets-per-day") for t in args.bets_per_day])
    edge_texts = args.edge if args.edge is not None else ["0.0"]
    edges = _distinct("--edge", [_parse_float(t, "--edge") for t in edge_texts])
    half_spread = _parse_float(args.half_spread, "--half-spread")
    n_paths = _parse_int(args.n_paths, "--n-paths")
    if n_paths < 1:
        raise CliError(f"--n-paths must be >= 1: {n_paths}")
    seed = _parse_int(args.seed, "--seed")
    if not 0 <= seed < 2**63:
        raise CliError(f"--seed must be in [0, 2**63): {seed}")

    space = SearchSpace(
        kinds=kinds,
        prices=prices,
        risks_usd=risks_usd,
        bets_per_day=bets_per_day,
        edges=edges,
        half_spread=half_spread,
    )
    firm_path = Path(args.firm)
    rules = load_rules(firm_path)
    conflicts = load_conflicts(firm_path)
    grid = default_convention_grid(rules, conflicts)

    try:
        results = search(rules, grid, space, n_paths, seed)
        robust = robust_choice(results)
    except ValueError as exc:
        raise CliError(str(exc)) from exc

    space_payload: dict[str, Any] = {
        "kinds": list(kinds),
        "prices": list(prices),
        "risks_usd": list(risks_usd),
        "bets_per_day": list(bets_per_day),
        "edges": list(edges),
        "half_spread": half_spread,
    }
    space_hash = hashlib.sha256(
        json.dumps({**space_payload, "n_paths": n_paths, "seed": seed}, sort_keys=True, allow_nan=False).encode(
            "utf-8"
        )
    ).hexdigest()

    rules_hash = rules.rules_hash or ""
    out_dir = (
        Path(args.out)
        if args.out is not None
        else REPO_ROOT
        / "var"
        / "challenge"
        / "optimise"
        / f"{_slug(rules.firm)}_{_slug(rules.plan)}_{rules_hash[:12]}_{space_hash[:12]}"
    )

    buffer = io.BytesIO()
    results.write_parquet(buffer)
    search_sha = _atomic_write(out_dir / SEARCH_FILE, buffer.getvalue())

    buffer = io.BytesIO()
    robust.write_parquet(buffer)
    robust_sha = _atomic_write(out_dir / ROBUST_FILE, buffer.getvalue())

    top_rows = robust.filter(pl.col("rank") == 1).select(list(ROBUST_COLUMNS)).to_dicts()
    manifest = {
        "schema": MANIFEST_SCHEMA,
        "firm": rules.firm,
        "plan": rules.plan,
        "rules_path": _display_path(firm_path),
        "rules_hash": rules.rules_hash,
        "conflicts": conflicts,
        "space": space_payload,
        "space_hash": space_hash,
        "seed": seed,
        "n_paths": n_paths,
        "grid_cells": len(grid),
        "candidate_count": results["policy"].n_unique(),
        "edge_basis": "scenario",
        "edge_note": EDGE_NOTE,
        "objective": "p_pass",
        "not_modelled": list(NOT_MODELLED),
        "robust_choice": top_rows,
        "git_sha": _git_sha(),
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "search_file": SEARCH_FILE,
        "search_rows": results.height,
        "search_sha256": search_sha,
        "robust_file": ROBUST_FILE,
        "robust_rows": robust.height,
        "robust_sha256": robust_sha,
        "argv": list(sys.argv[1:] if argv is None else argv),
    }
    _atomic_write(
        out_dir / MANIFEST_FILE,
        (json.dumps(manifest, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8"),
    )
    return out_dir


def main(argv: Sequence[str] | None = None) -> int:
    try:
        out_dir = run(argv)
    except (CliError, RulesError) as exc:
        print(f"challenge_optimise: {exc}", file=sys.stderr)
        return 2
    print(out_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
