#!/usr/bin/env python3
"""Build the edge2 2025 ESPN event parquet from the cached summaries (read-only inputs, no network).

Writes ``--out`` (EVENT_SCHEMA) and ``<out>.manifest.json`` (counts, input fingerprints, sha256).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend import config  # noqa: E402
from backend.data.challenge.edge2.events_cache import build_cached_events  # noqa: E402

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
        return out
    months = [m.strip() for m in text.split(",") if m.strip()]
    for m in months:
        if not _MONTH.match(m):
            raise argparse.ArgumentTypeError(f"bad month {m!r}; expected YYYY-MM")
    return months


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--summary-dir", type=Path, default=Path(config.VAR_DIR) / "raw/espn/summary")
    parser.add_argument("--lifecycle", type=Path, default=Path(config.LIFECYCLE_PATH))
    parser.add_argument("--out", type=Path, default=Path(config.VAR_DIR) / "edge2/events_2025.parquet")
    parser.add_argument("--months", type=parse_months, default=parse_months("2024-08..2025-12"),
                        help="kickoff months, 'A..B' or comma list (default 2024-08..2025-12)")
    args = parser.parse_args(argv)
    result = build_cached_events(args.summary_dir, args.lifecycle, args.out, months=args.months)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
