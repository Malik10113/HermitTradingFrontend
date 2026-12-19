#!/usr/bin/env python3
"""Fetch Polymarket v2 trade history for the tape's conditions and build the tx-time clock.

Reads condition ids from the derived tape (read-only), fetches each condition's full public
trade history into ``<out-dir>/trades/`` (only trade fields are stored), then with ``--build``
writes ``<out-dir>/clock.parquet`` and ``<out-dir>/manifest.json``.

Examples::

    scripts/fetch_polymarket_clock.py --limit 1 --out-dir /tmp/scratch/clock
    scripts/fetch_polymarket_clock.py --build
    scripts/fetch_polymarket_clock.py --skip-fetch --build

Exit: 0 all requested conditions done (or build-only), 1 some conditions failed, 2 bad usage.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from backend.data.challenge.edge2 import clock  # noqa: E402
from backend.data.challenge.edge2.common import check_months  # noqa: E402
from backend.data.challenge.edge2.contracts import MAX_MONTH, MIN_MONTH  # noqa: E402

DEFAULT_MONTHS = f"{MIN_MONTH}..{MAX_MONTH}"
DEFAULT_OUT_DIR = REPO_ROOT / "var" / "external" / "polymarket_clock"
DEFAULT_TAPE = REPO_ROOT / "var" / "factors" / "trader_tape_events.parquet"
PROGRESS_EVERY = 25
_MONTH = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def parse_months(text: str) -> list[str]:
    """``A..B`` (inclusive, YYYY-MM) or a comma-separated list of YYYY-MM."""
    text = text.strip()
    if ".." in text:
        start, _, end = text.partition("..")
        for m in (start, end):
            if not _MONTH.match(m):
                raise argparse.ArgumentTypeError(f"bad month {m!r}; expected YYYY-MM")
        y, mo = (int(x) for x in start.split("-"))
        y2, mo2 = (int(x) for x in end.split("-"))
        out: list[str] = []
        while (y, mo) <= (y2, mo2):
            out.append(f"{y:04d}-{mo:02d}")
            y, mo = (y + 1, 1) if mo == 12 else (y, mo + 1)
        return check_months(out)
    months = [m.strip() for m in text.split(",") if m.strip()]
    for m in months:
        if not _MONTH.match(m):
            raise argparse.ArgumentTypeError(f"bad month {m!r}; expected YYYY-MM")
    return check_months(months)


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--months", type=parse_months, default=parse_months(DEFAULT_MONTHS),
                   help=f"kickoff months, 'A..B' or comma list (default {DEFAULT_MONTHS})")
    p.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR,
                   help="output directory (default var/external/polymarket_clock)")
    p.add_argument("--tape", type=Path, default=DEFAULT_TAPE,
                   help="derived tape parquet, read-only (default var/factors/trader_tape_events.parquet)")
    p.add_argument("--limit", type=int, default=0, help="fetch at most N conditions (0 = all)")
    p.add_argument("--pause-s", type=float, default=0.5, help="pause between pages and backoff base")
    p.add_argument("--skip-fetch", action="store_true", help="do not fetch; only build (with --build)")
    p.add_argument("--build", action="store_true", help="build clock.parquet and manifest.json after fetching")
    return p


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.limit < 0:
        print("--limit must be >= 0", file=sys.stderr)
        return 2
    if args.skip_fetch and not args.build:
        print("--skip-fetch without --build does nothing", file=sys.stderr)
        return 2
    out_dir: Path = args.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    failed: list[dict[str, str]] = []
    if not args.skip_fetch:
        conditions = clock.conditions_for(args.tape, args.months)
        (out_dir / clock.CONDITIONS_FILE).write_text(
            json.dumps({"months": args.months, "conditions": conditions}, indent=2) + "\n", encoding="utf-8"
        )
        todo = conditions[: args.limit] if args.limit else conditions
        print(f"conditions: total={len(conditions)} fetching={len(todo)} months={args.months[0]}..{args.months[-1]}",
              flush=True)
        started = time.monotonic()
        fetched = skipped = 0
        rows = 0
        for i, cid in enumerate(todo, start=1):
            try:
                marker = clock.fetch_condition(cid, out_dir, pause_s=args.pause_s)
            except Exception as exc:  # one bad condition must not stop the run
                failed.append({"condition_id": cid, "error": f"{type(exc).__name__}: {exc}"})
            else:
                if marker["skipped"]:
                    skipped += 1
                else:
                    fetched += 1
                rows += int(marker["rows"])
            if i % PROGRESS_EVERY == 0 or i == len(todo):
                print(f"progress {i}/{len(todo)} fetched={fetched} skipped={skipped} failed={len(failed)} "
                      f"rows={rows} elapsed_s={time.monotonic() - started:.0f}", flush=True)
        for f in failed:
            print(f"failed {f['condition_id']} {f['error']}", file=sys.stderr, flush=True)

    if args.build:
        manifest = clock.build_clock(out_dir)
        print(json.dumps({k: manifest[k] for k in (
            "clock_rows", "conflicts", "trade_rows_raw", "conditions_done", "conditions_expected",
        )}, sort_keys=True), flush=True)
        print(f"missing_conditions={len(manifest['conditions_missing'])}", flush=True)

    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
