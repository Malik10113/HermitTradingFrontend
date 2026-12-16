#!/usr/bin/env python
"""Run the registered R6 response-policy procedure (roadmap Phase D/E, DESIGN_V2 §2).

Reads an R5 output directory (``events/``, ``picture/``, ``distortion/``, one ``<month>.parquet``
each), optionally a fixed-instant output directory (``summary.json``), and writes ``results.json``,
``manifest.json``, ``note.md``, ``ledger.parquet``, ``attribution.json``, ``response/`` and the
``cache/`` of per-month costs under ``--out``.

Each registered test month is revealed once in the holdout ledger (``--ledger``); a re-run reuses the
first record.  Months at or after the first unsettled month are skipped and their outcomes are never read.

Do not run this on real data without the owner's go-ahead: it reveals the registered test months.

Exit status 2 with a message naming the missing input or dataset.
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.data.copy_trade.edge import contracts as C  # noqa: E402
from backend.data.copy_trade.edge import run_r6 as R6  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the registered R6 response-policy procedure.")
    parser.add_argument("--r5-dir", type=Path, required=True, help="R5 output directory (events/, picture/, distortion/)")
    parser.add_argument("--fixed-instant-dir", type=Path, default=None,
                        help="optional fixed-instant output directory containing summary.json")
    parser.add_argument("--registration", type=Path, default=R6.REGISTRATION_DEFAULT,
                        help="R6 registration JSON (default: docs/edge/R6_registration.json)")
    parser.add_argument("--out", type=Path, default=R6.OUT_DEFAULT, help="output directory (default: var/edge/r6)")
    parser.add_argument("--ledger", type=Path, default=None,
                        help="holdout ledger path (default: var/edge/holdout_ledger.jsonl)")
    parser.add_argument("--variant", default=R6.VARIANT_DEFAULT, help="reveal variant label recorded in the ledger")
    parser.add_argument("--base", type=Path, default=Path("var/edge"),
                        help="base layer directory (book snapshots, tokens, matches) for production lookups")
    parser.add_argument("--maker-mode", choices=C.MAKER_QUEUE_MODES, default="touch",
                        help="maker arm rule: touch (v2 taker-sell touch) or queue (v3 displayed-bid queue)")
    args = parser.parse_args(argv)

    for label, path in (("R5 events", args.r5_dir / "events"), ("registration", args.registration)):
        if not Path(path).exists():
            print(f"edge_r6: {label} missing: {path}", file=sys.stderr)
            return 2

    ledger = args.ledger if args.ledger is not None else Path("var/edge/holdout_ledger.jsonl")
    now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        results = R6.run_r6(
            r5_dir=args.r5_dir,
            fixed_instant_dir=args.fixed_instant_dir,
            registration_path=args.registration,
            out_root=args.out,
            ledger_path=ledger,
            variant=args.variant,
            now_utc=now_utc,
            base_dir=args.base,
            maker_mode=args.maker_mode,
        )
    except (FileNotFoundError, KeyError, ValueError, AssertionError) as exc:
        print(f"edge_r6: {exc}", file=sys.stderr)
        return 2
    print(
        f"edge_r6: months {results['predicted_months']}; tests "
        f"{ {k: v['verdict'] for k, v in results['tests'].items()} }; g4 {results['g4']['g4_verdict']}; "
        f"results {args.out / 'results.json'}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
