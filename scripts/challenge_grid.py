#!/usr/bin/env python3
"""Funded-challenge convention grid runner (C2 output).

Loads a firm-rules JSON (C1), builds the default convention grid including the
firm's entry-cap conflict values, runs the named reference policies through
the path simulator on every grid row with one shared seed, and writes:

- ``grid.parquet``: one row per (policy, conventions), every ``Conventions``
  and ``SimSummary`` field, plus ``zero_edge_ceiling``, ``firm``, ``plan``,
  ``rules_hash``. Undefined values are null, never 0.
- ``manifest.json``: rules path and hash, conflicts, seed, n_paths, policies as
  parsed, git SHA, UTC created_at, row count, sha256 of ``grid.parquet`` and the
  fee convention labels.

Both files are written atomically (temp file + replace). The only side effect is
the output directory. Research only: no orders, no venue credentials, no claim
of gain. No edge is assumed; win probabilities are given explicitly per policy.

Policy syntax (repeatable)::

    --policy NAME=fixed:PRICE:WIN_PROB:SHARES:BETS_PER_DAY[:HALF_SPREAD]
    --policy NAME=capped:PRICE:WIN_PROB:SHARES:BETS_PER_DAY[:HALF_SPREAD]

``capped`` is ``TargetCappedPolicy`` (shares cut so a win lands on target).

Usage:
    uv run python scripts/challenge_grid.py --firm docs/challenge/firms/fundingpredicts_10k.json \\
        --policy fair50=fixed:0.5:0.5:200:1 --seed 20261218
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

from backend.data.challenge.engine import Policy  # noqa: E402
from backend.data.challenge.grid import default_convention_grid, run_grid  # noqa: E402
from backend.data.challenge.loader import RulesError, load_conflicts, load_rules  # noqa: E402
from backend.data.challenge.policies import FixedSharesPolicy, TargetCappedPolicy  # noqa: E402

MANIFEST_SCHEMA = "challenge_grid_manifest_v1"
GRID_FILE = "grid.parquet"
MANIFEST_FILE = "manifest.json"
FEE_CONVENTION = {
    "1.0": "published formula fee_rate*p*(1-p)",
}
_POLICY_NAME = re.compile(r"[A-Za-z0-9_\-]+")
_KINDS = ("fixed", "capped")


class CliError(ValueError):
    """Invalid command-line input; reported as a usage error (exit 2)."""


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_") or "unnamed"


def _finite(text: str, field: str) -> float:
    try:
        value = float(text)
    except ValueError as exc:
        raise CliError(f"{field}: expected a number, got {text!r}") from exc
    if not math.isfinite(value):
        raise CliError(f"{field}: must be finite, got {text!r}")
    return value


def parse_policy(text: str) -> tuple[str, dict[str, Any], Policy]:
    """Parse ``NAME=kind:price:win_prob:shares:bets_per_day[:half_spread[:max_risk_usd]]``."""
    name, sep, spec = text.partition("=")
    if not sep or not _POLICY_NAME.fullmatch(name):
        raise CliError(f"--policy must be NAME=kind:args with NAME in [A-Za-z0-9_-]: {text!r}")
    parts = spec.split(":")
    if parts[0] not in _KINDS or len(parts) not in (5, 6, 7):
        raise CliError(
            f"--policy {name}: expected fixed|capped:price:win_prob:shares:bets_per_day"
            "[:half_spread[:max_risk_usd]]"
            f", got {spec!r}"
        )
    kind = parts[0]
    price = _finite(parts[1], f"{name}.price")
    win_prob = _finite(parts[2], f"{name}.win_prob")
    shares = _finite(parts[3], f"{name}.shares")
    if not re.fullmatch(r"[1-9][0-9]*", parts[4]):
        raise CliError(f"{name}.bets_per_day: expected a positive integer, got {parts[4]!r}")
    bets_per_day = int(parts[4])
    half_spread = _finite(parts[5], f"{name}.half_spread") if len(parts) >= 6 else 0.0
    max_risk_usd = _finite(parts[6], f"{name}.max_risk_usd") if len(parts) == 7 else None
    if max_risk_usd is not None and max_risk_usd <= 0.0:
        raise CliError(f"{name}.max_risk_usd must be > 0: {max_risk_usd}")
    # Mirrors the engine's BetSpec validation; the bid mark (price - half_spread)
    # must stay non-negative (review grid-002).
    if not 0.0 < price < 1.0:
        raise CliError(f"{name}.price must be in (0, 1): {price}")
    if not 0.0 <= win_prob <= 1.0:
        raise CliError(f"{name}.win_prob must be in [0, 1]: {win_prob}")
    if shares <= 0.0:
        raise CliError(f"{name}.shares must be > 0: {shares}")
    if not 0.0 <= half_spread <= price:
        raise CliError(f"{name}.half_spread must be in [0, price]: {half_spread}")
    if price + half_spread >= 1.0:
        raise CliError(f"{name}: price + half_spread must be < 1")

    policy: Policy
    if kind == "fixed":
        policy = FixedSharesPolicy(
            price=price,
            win_prob=win_prob,
            shares=shares,
            bets_per_day=bets_per_day,
            half_spread=half_spread,
            max_risk_usd=max_risk_usd,
        )
    else:
        policy = TargetCappedPolicy(
            price=price,
            win_prob=win_prob,
            shares=shares,
            bets_per_day=bets_per_day,
            half_spread=half_spread,
            max_risk_usd=max_risk_usd,
        )
    record = {
        "name": name,
        "kind": kind,
        "price": price,
        "win_prob": win_prob,
        "shares": shares,
        "bets_per_day": bets_per_day,
        "half_spread": half_spread,
        "max_risk_usd": max_risk_usd,
        "spec": text,
    }
    return name, record, policy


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


def _display_path(path: Path) -> str:
    try:
        return path.resolve().relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return str(path.resolve())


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
        "--policy",
        action="append",
        default=[],
        required=True,
        metavar="NAME=KIND:ARGS",
        help="reference policy; repeatable",
    )
    parser.add_argument("--n-paths", type=int, default=20_000, help="paths per grid row (default 20000)")
    parser.add_argument("--seed", type=int, required=True, help="RNG seed (non-negative int)")
    parser.add_argument(
        "--out",
        default=None,
        help="output dir (default var/challenge/<firm>_<plan>_<rules_hash[:12]>/)",
    )
    return parser


def run(argv: Sequence[str] | None = None) -> Path:
    args = build_parser().parse_args(argv)
    if args.n_paths < 1:
        raise CliError(f"--n-paths must be >= 1: {args.n_paths}")
    if not 0 <= args.seed < 2**63:
        raise CliError(f"--seed must be in [0, 2**63): {args.seed}")  # review grid-001

    names: set[str] = set()
    parsed: list[tuple[str, dict[str, Any], Policy]] = []
    for text in args.policy:
        name, record, policy = parse_policy(text)
        if name in names:
            raise CliError(f"duplicate policy name: {name}")
        names.add(name)
        parsed.append((name, record, policy))

    firm_path = Path(args.firm)
    rules = load_rules(firm_path)
    conflicts = load_conflicts(firm_path)
    grid = default_convention_grid(rules, conflicts)
    policies = {name: policy for name, _, policy in parsed}
    frame = run_grid(rules, policies, grid, args.n_paths, args.seed)

    rules_hash = rules.rules_hash or ""
    out_dir = (
        Path(args.out)
        if args.out is not None
        else REPO_ROOT / "var" / "challenge" / f"{_slug(rules.firm)}_{_slug(rules.plan)}_{rules_hash[:12]}"
    )

    buffer = io.BytesIO()
    frame.write_parquet(buffer)
    grid_sha = _atomic_write(out_dir / GRID_FILE, buffer.getvalue())

    manifest = {
        "schema": MANIFEST_SCHEMA,
        "firm": rules.firm,
        "plan": rules.plan,
        "rules_path": _display_path(firm_path),
        "rules_hash": rules.rules_hash,
        "conflicts": conflicts,
        "seed": args.seed,
        "n_paths": args.n_paths,
        "policies": [record for _, record, _ in parsed],
        "grid_rows_per_policy": len(grid),
        "fee_convention": FEE_CONVENTION,
        "git_sha": _git_sha(),
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "row_count": frame.height,
        "grid_file": GRID_FILE,
        "grid_sha256": grid_sha,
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
        print(f"challenge_grid: {exc}", file=sys.stderr)
        return 2
    print(out_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
