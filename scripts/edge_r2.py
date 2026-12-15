#!/usr/bin/env python
"""R2 skill run and reveal driver (G2P): builds lots, the skilled set and the R2 evaluation.

Usage::

    edge_r2.py --base var/edge --out var/edge --registration docs/edge/R2_registration.json [--ledger PATH]

Writes ``OUT/skill/<ver16>/`` (lots, skill, skilled buys, manifest) and ``OUT/r2/`` (R2 manifest,
note, summary).  Each test month present in the base layer is revealed in the holdout ledger
before any outcome is read; ``--ledger`` defaults to ``var/edge/holdout_ledger.jsonl``.  Prints
the JSON summary on stdout.  Missing inputs or a missing reveal exit with status 2 and a message.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.data.copy_trade.edge import run_skill as R  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the skill layer and the R2 evaluation.")
    parser.add_argument("--base", type=Path, required=True, help="base layer directory (e.g. var/edge)")
    parser.add_argument("--out", type=Path, required=True, help="output root (e.g. var/edge)")
    parser.add_argument("--registration", type=Path, required=True, help="R2 registration JSON")
    parser.add_argument("--ledger", type=Path, default=None, help="holdout ledger path (default: var/edge/holdout_ledger.jsonl)")
    args = parser.parse_args(argv)
    now_utc = datetime.now(timezone.utc).isoformat()
    try:
        summary = R.run_skill(
            args.base,
            args.out,
            registration_path=args.registration,
            ledger_path=args.ledger,
            now_utc=now_utc,
        )
    except (FileNotFoundError, PermissionError, ValueError, RuntimeError) as exc:
        print(f"edge_r2: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(summary, sort_keys=True, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
