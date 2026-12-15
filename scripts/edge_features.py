#!/usr/bin/env python
"""Per-month feature tables CLI (G3F).

    python scripts/edge_features.py --base var/edge --variant base60|base60_dense \\
        --skill-dir DIR --months 2024-10,2026-02 \\
        [--chunk-matches 40] [--reveal-ledger PATH --registration REG.json]

Writes ``<base>/features/<variant>/<ver16>/month=YYYY-MM/`` (see ``edge/features.py``) and
prints a JSON summary: rows and seconds per month.

Held-out months (``C.TEST_MONTHS`` / ``C.EXCLUDED_MONTHS``) get ``y`` only when the ledger
already holds a reveal for ``(universe, registration hash, split=month)``; the lowest
``reveal_index`` is used.  This script never records a reveal.  Without ``--reveal-ledger``
no held-out ``y`` is filled.

Exit status 2 on bad arguments or missing inputs, with the missing path named.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.data.copy_trade.edge import contracts as C  # noqa: E402
from backend.data.copy_trade.edge import features as FE  # noqa: E402
from backend.data.copy_trade.edge import ledger as L  # noqa: E402

UNIVERSE = "polymarket_football_moneyline_big4"


def _months(raw: str) -> list[str]:
    months = [m.strip() for m in raw.split(",") if m.strip()]
    if not months:
        raise argparse.ArgumentTypeError("--months must name at least one YYYY-MM")
    for m in months:
        try:
            FE._check_month(m)
        except ValueError as exc:
            raise argparse.ArgumentTypeError(str(exc)) from exc
    return months


def _registration_hash(path: Path) -> str:
    reg = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(reg, dict):
        raise ValueError(f"registration {path} must be a JSON object")
    return "sha256:" + hashlib.sha256(C.canonical_json(reg).encode("utf-8")).hexdigest()


def _existing_reveal(ledger_path: Path, reg_hash: str, month: str) -> C.RevealRecord | None:
    """The lowest-index recorded reveal for the key, or None.  Read-only."""

    records = [
        r for r in L.read_ledger(ledger_path)
        if r.universe == UNIVERSE and r.registration_hash == reg_hash and r.split == month
    ]
    if not records:
        return None
    return min(records, key=lambda r: r.reveal_index)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build per-month edge feature tables.")
    parser.add_argument("--base", type=Path, default=Path("var/edge"), help="base layer directory")
    parser.add_argument("--variant", required=True, choices=FE.VARIANTS)
    parser.add_argument("--skill-dir", type=Path, required=True, help="directory with skill.parquet and skilled_buys.parquet")
    parser.add_argument("--months", type=_months, required=True, help="comma-separated YYYY-MM list")
    parser.add_argument("--chunk-matches", type=int, default=FE.DEFAULT_CHUNK_MATCHES)
    parser.add_argument("--reveal-ledger", type=Path, default=None)
    parser.add_argument("--registration", type=Path, default=None)
    args = parser.parse_args(argv)

    if (args.reveal_ledger is None) != (args.registration is None):
        parser.error("--reveal-ledger and --registration must be given together")
    if args.chunk_matches < 1:
        parser.error("--chunk-matches must be >= 1")

    reg_hash = None
    if args.registration is not None:
        try:
            reg_hash = _registration_hash(args.registration)
        except (OSError, ValueError) as exc:
            print(f"edge_features: cannot read registration {args.registration}: {exc}", file=sys.stderr)
            return 2

    summary: dict[str, object] = {
        "variant": args.variant,
        "base": str(args.base),
        "skill_dir": str(args.skill_dir),
        "months": {},
    }
    try:
        for month in args.months:
            reveal = None
            if (month in C.TEST_MONTHS or month in C.EXCLUDED_MONTHS) and reg_hash is not None:
                reveal = _existing_reveal(args.reveal_ledger, reg_hash, month)
            started = time.monotonic()
            out_dir = FE.build_features_month(
                args.base,
                month,
                variant=args.variant,
                skill_dir=args.skill_dir,
                reveal=reveal,
                chunk_matches=args.chunk_matches,
            )
            seconds = time.monotonic() - started
            success = json.loads((out_dir / FE.SUCCESS_NAME).read_text(encoding="utf-8"))
            summary["months"][month] = {
                "rows": success["rows"],
                "parts": success["parts"],
                "seconds": round(seconds, 3),
                "dir": str(out_dir),
                "held_out": month in C.TEST_MONTHS or month in C.EXCLUDED_MONTHS,
                "reveal_index": reveal.reveal_index if reveal is not None else None,
            }
    except (FileNotFoundError, ValueError, PermissionError, KeyError) as exc:
        print(f"edge_features: {exc}", file=sys.stderr)
        return 2

    print(json.dumps(summary, sort_keys=True, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
