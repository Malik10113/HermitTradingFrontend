#!/usr/bin/env python3
"""Resolve tests/slices.json: a partition of every pytest file into named slices.

    test_slices.py [--file F] [--root R] list           # name<TAB>files<TAB>about
    test_slices.py [--file F] [--root R] files NAME     # one test path per line
    test_slices.py [--file F] [--root R] check          # exit 1 on an unassigned file or empty slice

A file belongs to the first slice (manifest order) with a matching glob. Stdlib only,
so the runner can call it without the project environment. Exit 2 on a bad manifest
or an unknown slice.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import sys
from pathlib import Path

SCHEMA = "test_slices_v1"
TEST_ROOTS = ("tests",)


class SliceError(Exception):
    pass


def load(path: Path) -> dict[str, dict]:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SliceError(f"{path}: cannot read slice manifest: {exc}") from exc
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA:
        raise SliceError(f"{path}: schema must be {SCHEMA!r}")
    slices = doc.get("slices")
    if not isinstance(slices, dict) or not slices:
        raise SliceError(f"{path}: 'slices' must be a non-empty object")
    for name, entry in slices.items():
        globs = entry.get("globs") if isinstance(entry, dict) else None
        if not isinstance(globs, list) or not globs or not all(isinstance(g, str) for g in globs):
            raise SliceError(f"{path}: slice {name!r} needs a non-empty 'globs' list of strings")
    return slices


def test_files(root: Path) -> list[str]:
    out: list[str] = []
    for top in TEST_ROOTS:
        base = root / top
        if base.is_dir():
            out += [p.relative_to(root).as_posix() for p in base.rglob("test_*.py")]
    return sorted(out)


def assign(slices: dict[str, dict], files: list[str]) -> dict[str, list[str]]:
    """Map slice name -> files; files matching no slice go under the key ''."""

    out: dict[str, list[str]] = {name: [] for name in slices}
    out[""] = []
    for f in files:
        for name, entry in slices.items():
            if any(fnmatch.fnmatchcase(f, g) for g in entry["globs"]):
                out[name].append(f)
                break
        else:
            out[""].append(f)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--file", default="tests/slices.json")
    ap.add_argument("--root", default=".")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    f = sub.add_parser("files")
    f.add_argument("name")
    sub.add_parser("check")
    args = ap.parse_args(argv)

    root = Path(args.root)
    try:
        slices = load(root / args.file if not Path(args.file).is_absolute() else Path(args.file))
    except SliceError as exc:
        print(exc, file=sys.stderr)
        return 2
    assigned = assign(slices, test_files(root))

    if args.cmd == "list":
        for name, entry in slices.items():
            print(f"{name}\t{len(assigned[name])}\t{entry.get('about', '')}")
        return 0
    if args.cmd == "files":
        if args.name not in slices:
            print(f"unknown slice: {args.name} (known: {', '.join(slices)})", file=sys.stderr)
            return 2
        for path in assigned[args.name]:
            print(path)
        return 0
    # check
    problems = [f"unassigned test file: {p}" for p in assigned[""]]
    problems += [f"empty slice: {n}" for n in slices if not assigned[n]]
    for p in problems:
        print(p, file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
