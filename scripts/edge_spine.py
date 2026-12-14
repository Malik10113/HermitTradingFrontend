#!/usr/bin/env python
"""Build the L0 edge fill spine (spine / tokens / matches parquet + manifest.json).

Reads ``trader_tape_events`` and ``match_lifecycle`` read-only and writes under
``<out>/<version[7:23]>/``.  Prints the manifest as JSON.  Missing inputs exit with
status 2 and a message naming the dataset.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend import config  # noqa: E402
from backend.data.copy_trade.edge import spine  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build the L0 edge fill spine.")
    parser.add_argument(
        "--events",
        type=Path,
        default=None,
        help="trader_tape_events parquet (default: backend.config.TRADER_TAPE_EVENTS_PATH)",
    )
    parser.add_argument(
        "--lifecycle",
        type=Path,
        default=None,
        help="match_lifecycle parquet (default: backend.config.LIFECYCLE_PATH)",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=Path(config.VAR_DIR) / "edge" / "spine",
        help="output root; the layer is written to <out>/<version[7:23]>/",
    )
    args = parser.parse_args(argv)
    try:
        manifest = spine.write_spine(args.out, events_path=args.events, lifecycle_path=args.lifecycle)
    except FileNotFoundError as exc:
        print(f"edge_spine: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(manifest, sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
