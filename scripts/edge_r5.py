#!/usr/bin/env python
"""Run the R5 driver: event table, market picture, walk-forward distortion checks.

Usage::

    edge_r5.py --skill-v2 PATH/skill_v2.parquet [--registration docs/edge/R5_registration.json]
               [--out var/edge/r5] [--ledger PATH] [--variant r5_picture] [--lag-s 0]
               [--months 2026-01,2026-02] [--max-events-per-month N]

Writes events/, picture/, distortion/, calibration.json, gap_curve.json, manifest.json and note.md
under ``--out``.  Each month is revealed once in the holdout ledger (``--ledger``, default
``var/edge/holdout_ledger.jsonl``) before its outcomes are read.

Do not run this on real data without the owner's go-ahead: it reveals test months.
Missing inputs or a rejected argument exit with status 2 and a message naming the input.
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.data.copy_trade.edge import contracts as C  # noqa: E402
from backend.data.copy_trade.edge import run_r5 as R5  # noqa: E402


def _parse_months(text: str) -> tuple[str, ...]:
    months = tuple(m.strip() for m in text.split(",") if m.strip())
    if not months:
        raise argparse.ArgumentTypeError(f"--months must list YYYY-MM values: {text!r}")
    return months


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the R5 event, picture and distortion checks.")
    parser.add_argument("--skill-v2", type=Path, required=True, help="skill_v2 parquet (SKILL_V2_SCHEMA)")
    parser.add_argument("--registration", type=Path, default=R5.DEFAULT_REGISTRATION, help="R5 registration JSON")
    parser.add_argument("--out", type=Path, default=R5.DEFAULT_OUT_ROOT, help="output directory")
    parser.add_argument("--ledger", type=Path, default=None, help="holdout ledger path (default: var/edge/holdout_ledger.jsonl)")
    parser.add_argument("--variant", default=R5.DEFAULT_VARIANT, help="reveal variant name")
    parser.add_argument("--lag-s", type=int, default=C.ESPN_OBSERVATION_LAG_S, help="observation lag in seconds (>= 0)")
    parser.add_argument("--months", type=_parse_months, default=C.TEST_MONTHS, help="comma-separated YYYY-MM months")
    parser.add_argument("--max-events-per-month", type=int, default=None, help="deterministic hash cap for smoke runs")
    parser.add_argument("--selection", choices=("floor", "bfdr"), default="floor", help="skilled-flag rule: floor (p_skilled >= floor) or bfdr (Bayes-FDR at q=%s)" % C.SKILL_BFDR_Q)
    args = parser.parse_args(argv)

    for label, path in (("skill_v2", args.skill_v2), ("registration", args.registration)):
        if not Path(path).is_file():
            print(f"edge_r5: {label} missing: {path}", file=sys.stderr)
            return 2

    now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        manifest = R5.run_r5(
            skill_v2_path=args.skill_v2,
            registration_path=args.registration,
            out_root=args.out,
            ledger_path=args.ledger,
            variant=args.variant,
            lag_s=args.lag_s,
            months=args.months,
            max_events_per_month=args.max_events_per_month,
            selection=args.selection,
            now_utc=now_utc,
        )
    except (FileNotFoundError, KeyError, ValueError) as exc:
        print(f"edge_r5: {exc}", file=sys.stderr)
        return 2
    print(
        f"edge_r5: variant {manifest['variant']}; months {len(manifest['months'])}; "
        f"calibration {manifest['calibration_status']}; manifest {args.out / 'manifest.json'}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
