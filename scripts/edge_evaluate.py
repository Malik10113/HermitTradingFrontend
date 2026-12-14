#!/usr/bin/env python
"""Render the edge evaluation note (Markdown) from a manifest JSON.

Reads a manifest written by ``evaluate.build_manifest`` and writes the note to ``--out``
(stdout when omitted).  Every number in the note comes from the manifest.  The full run
driver is a separate atom; this entry point only renders.  A missing or unreadable manifest
exits with status 2 and a message naming the path.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.data.copy_trade.edge import evaluate  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Render the edge evaluation note from a manifest.")
    parser.add_argument("--manifest", type=Path, required=True, help="manifest JSON written by the evaluator")
    parser.add_argument("--out", type=Path, default=None, help="Markdown output path (default: stdout)")
    args = parser.parse_args(argv)
    try:
        manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"edge_evaluate: cannot read manifest {args.manifest}: {exc}", file=sys.stderr)
        return 2
    if not isinstance(manifest, dict):
        print(f"edge_evaluate: manifest {args.manifest} is not a JSON object", file=sys.stderr)
        return 2
    note = evaluate.render_note(manifest)
    if args.out is None:
        sys.stdout.write(note)
    else:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(note, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
