#!/usr/bin/env python
"""R4 skill v2 driver: lots, point-in-time skill, diagnostics, Gate A and variants.

Usage::

    edge_r4.py --registration docs/edge/R4_registration.json [--out var/edge/r4] [--ledger PATH]
               [--variant r4_skill_v2] [--wash] [--kyle] [--months 2026-01,2026-02] [--max-lots N]
               [--workers N]

Reads the trader tape read-only (``backend.config.TRADER_TAPE_EVENTS_PATH``), writes
``OUT/<layer_version hex16>/`` (skill_v2.parquet, pi.parquet, diagnostics.json, manifest.json, note.md,
and price_sensitivity.parquet with ``--kyle``).  Each test month in the run is revealed in the holdout
ledger before any outcome is read; ``--ledger`` defaults to the edge ledger path.  Prints the JSON
summary on stdout.  Missing inputs, a bad argument or an excluded month exit with status 2 and a message.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.data.copy_trade.edge import contracts as C  # noqa: E402
from backend.data.copy_trade.edge import run_r4 as R4  # noqa: E402


def _months(value: str) -> list[str]:
    return [m.strip() for m in value.split(",") if m.strip()]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the R4 skill v2 layer (diagnostics, Gate A, variants).")
    parser.add_argument("--registration", type=Path, default=Path(R4.DEFAULT_REGISTRATION), help="R4 registration JSON")
    parser.add_argument("--out", type=Path, default=Path(R4.DEFAULT_OUT), help="output root (default: var/edge/r4)")
    parser.add_argument("--ledger", type=Path, default=None, help="holdout ledger path (default: edge ledger)")
    parser.add_argument("--variant", default=R4.VARIANT_DEFAULT, help="reveal variant label (default: r4_skill_v2)")
    parser.add_argument("--wash", action="store_true", help="drop wash-flagged lots; labels the run r4_wash")
    parser.add_argument("--kyle", action="store_true", help="write the Kyle price-sensitivity output (tape input)")
    parser.add_argument("--months", type=_months, default=None, help="comma-separated YYYY-MM list (default: all)")
    parser.add_argument("--max-lots", type=int, default=None, help="deterministic smoke cap on lots")
    parser.add_argument(
        "--workers",
        type=int,
        default=1,
        help="parallel processes for the per-month skill fits (default 1; output is identical for any value; "
        "4 fits in 11 GB)",
    )
    parser.add_argument("--likelihood", choices=list(C.SKILL_LIKELIHOODS), default="gaussian",
                        help="skill likelihood (v3: exact per-cell Bernoulli; default gaussian = v2)")
    parser.add_argument("--floor", action="store_true",
                        help=f"v3 floor: fit only wallets with >= {C.SKILL_V3_MIN_LOTS} lots and >= {C.SKILL_V3_MIN_MATCHES} matches")
    parser.add_argument("--model", choices=list(C.SKILL_MODELS), default="two_group",
                        help="skill model: two_group (default) or gmodel (v4; needs --likelihood exact, no --floor)")
    args = parser.parse_args(argv)
    if args.workers < 1:
        parser.error("--workers must be >= 1")
    try:
        summary = R4.run_r4(
            registration_path=args.registration,
            out_root=args.out,
            ledger_path=args.ledger,
            variant=args.variant,
            wash=args.wash,
            kyle=args.kyle,
            months=args.months,
            max_lots=args.max_lots,
            workers=args.workers,
            likelihood=args.likelihood,
            min_lots=C.SKILL_V3_MIN_LOTS if args.floor else None,
            min_matches=C.SKILL_V3_MIN_MATCHES if args.floor else None,
            model=args.model,
        )
    except (FileNotFoundError, PermissionError, ValueError, RuntimeError, KeyError) as exc:
        print(f"edge_r4: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(summary, sort_keys=True, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
