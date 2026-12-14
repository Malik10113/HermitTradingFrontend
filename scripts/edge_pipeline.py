#!/usr/bin/env python
"""Edge layer pipeline CLI (G1P): base layer, decision grids, power check, R1 reference.

Subcommands (each prints a JSON summary on stdout)::

    base            --out DIR [--events P] [--lifecycle P] [--match-events P]
                    [--fixture-map P] [--books-dir P] [--months 2025-11,2026-02]
    grid            --out DIR --month YYYY-MM --variant base60|base60_dense
    power           --out DIR
    r1-reference    --out DIR --registration REG.json [--months ...]

Outputs go under ``--out`` (base layer, grids) and ``--out/reference`` (R1 JSON).
Inputs are read read-only.  Missing inputs exit with status 2 and a message that
names the dataset.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.data.copy_trade.edge import contracts as C  # noqa: E402
from backend.data.copy_trade.edge import pipeline as P  # noqa: E402


def _months(raw: str | None) -> list[str] | None:
    if not raw:
        return None
    return [m.strip() for m in raw.split(",") if m.strip()]


def _emit(payload: dict) -> None:
    print(json.dumps(payload, sort_keys=True, indent=2, default=str))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Edge layer pipeline (base, grid, power, r1-reference).")
    sub = parser.add_subparsers(dest="cmd", required=True)

    base = sub.add_parser("base", help="build spine partitions, tokens, matches, token map, manifest")
    base.add_argument("--out", type=Path, required=True)
    base.add_argument("--events", type=Path, default=None)
    base.add_argument("--lifecycle", type=Path, default=None)
    base.add_argument("--match-events", type=Path, default=None)
    base.add_argument("--fixture-map", type=Path, default=None)
    base.add_argument("--books-dir", type=Path, default=None)
    base.add_argument("--months", type=str, default=None, help="comma-separated YYYY-MM list")

    grid = sub.add_parser("grid", help="write one month of a decision grid")
    grid.add_argument("--out", type=Path, required=True)
    grid.add_argument("--month", type=str, required=True)
    grid.add_argument("--variant", choices=P.GRID_VARIANTS, required=True)

    power = sub.add_parser("power", help="test-month match counts (no outcomes)")
    power.add_argument("--out", type=Path, required=True)

    ref = sub.add_parser("r1-reference", help="training-month reference numbers")
    ref.add_argument("--out", type=Path, required=True)
    ref.add_argument("--registration", type=Path, required=True)
    ref.add_argument("--months", type=str, default=None)

    args = parser.parse_args(argv)
    try:
        if args.cmd == "base":
            manifest = P.build_base(
                args.out,
                events_path=args.events,
                lifecycle_path=args.lifecycle,
                match_events_path=args.match_events,
                fixture_map_path=args.fixture_map,
                books_dir=args.books_dir,
                months=_months(args.months),
            )
            _emit({"cmd": "base", "version": manifest["version"], "months": manifest["months"], "counts": manifest["counts"]})
        elif args.cmd == "grid":
            summary = P.write_grid_month(args.out, args.month, variant=args.variant)
            _emit({"cmd": "grid", "month": args.month, "variant": args.variant, **summary})
        elif args.cmd == "power":
            _emit({"cmd": "power", **P.power_check(args.out)})
        elif args.cmd == "r1-reference":
            registration = json.loads(Path(args.registration).read_text(encoding="utf-8"))
            result = P.r1_reference(
                args.out,
                Path(args.out) / "reference",
                months=_months(args.months),
                registration=registration,
            )
            _emit({"cmd": "r1-reference", "output": str(Path(args.out) / "reference" / "r1_reference.json"), **result})
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except PermissionError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
