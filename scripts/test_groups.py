#!/usr/bin/env python3
"""Read and validate ``tests/groups.json``, the feature test-group manifest.

A group binds the files a feature owns to the exact test files that cover it,
so ``scripts/test_domains.sh --group <name>`` (and a group-aware
``--changed``) runs those files instead of a whole domain directory.

Usage:
    python3 scripts/test_groups.py [--file PATH] names
    python3 scripts/test_groups.py [--file PATH] tests <name>
    python3 scripts/test_groups.py [--file PATH] owns <name>
    python3 scripts/test_groups.py [--file PATH] validate
    python3 scripts/test_groups.py [--file PATH] map <path>...

Exit codes: 0 success, 2 invalid usage or an invalid manifest. ``map`` prints
one ``<path>\\t<group|->`` line per input path, in input order.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

SCHEMA = "test_groups_v1"
DEFAULT = Path(__file__).resolve().parents[1] / "tests" / "groups.json"


class GroupError(ValueError):
    """A malformed or inconsistent test-group manifest."""


def _require_relative(path: str, field: str) -> None:
    candidate = Path(path)
    if not path or candidate.is_absolute() or ".." in candidate.parts:
        raise GroupError(f"{field}: path must be relative and stay inside the repo: {path!r}")
    if "\\" in path:
        raise GroupError(f"{field}: use '/' separators, not backslashes: {path!r}")


def load(path: Path) -> dict[str, dict[str, list[str]]]:
    """Load and validate the manifest; return ``{group: {owns, tests}}``.

    Paths are resolved relative to the manifest's grandparent directory, i.e.
    ``tests/groups.json`` -> repo root, so validation is independent of cwd.
    """
    try:
        document: Any = json.loads(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise GroupError(f"cannot read {path}: {error}") from error
    except json.JSONDecodeError as error:
        raise GroupError(f"{path}: not valid JSON: {error}") from error

    if not isinstance(document, dict) or document.get("schema") != SCHEMA:
        raise GroupError(f"{path}: schema must be {SCHEMA!r}")
    raw_groups = document.get("groups")
    if not isinstance(raw_groups, dict) or not raw_groups:
        raise GroupError(f"{path}: 'groups' must be a non-empty object")

    root = path.parent.parent
    seen: dict[str, str] = {}
    groups: dict[str, dict[str, list[str]]] = {}
    for name, body in raw_groups.items():
        if not name or not isinstance(name, str):
            raise GroupError(f"{path}: group names must be non-empty strings")
        if not isinstance(body, dict):
            raise GroupError(f"{path}: group {name!r} must be an object")
        owns = body.get("owns")
        tests = body.get("tests")
        for field, values in (("owns", owns), ("tests", tests)):
            if not isinstance(values, list) or not values:
                raise GroupError(f"{path}: group {name!r} needs a non-empty {field!r} list")
            for value in values:
                if not isinstance(value, str):
                    raise GroupError(f"{path}: group {name!r} {field!r} entries must be strings")
                _require_relative(value, f"{name}.{field}")
                if value in seen:
                    raise GroupError(
                        f"{path}: {value!r} appears in {seen[value]} and {name}.{field}"
                    )
                if not (root / value).is_file():
                    raise GroupError(f"{path}: group {name!r} {field} path does not exist: {value}")
                seen[value] = f"{name}.{field}"
        groups[name] = {"owns": list(owns), "tests": list(tests)}
    return groups


def _load_or_exit(path: Path) -> dict[str, dict[str, list[str]]]:
    try:
        return load(path)
    except GroupError as error:
        print(f"test_groups: {error}", file=sys.stderr)
        raise SystemExit(2) from error


def _group(groups: dict[str, dict[str, list[str]]], name: str) -> dict[str, list[str]]:
    if name not in groups:
        print(
            f"test_groups: unknown group {name!r} (known: {', '.join(sorted(groups))})",
            file=sys.stderr,
        )
        raise SystemExit(2)
    return groups[name]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(add_help=True)
    parser.add_argument("--file", default=str(DEFAULT))
    parser.add_argument("command", choices=("names", "tests", "owns", "validate", "map"))
    parser.add_argument("values", nargs="*")
    args = parser.parse_args(argv)

    path = Path(args.file)
    groups = _load_or_exit(path)

    if args.command == "names":
        for name in sorted(groups):
            print(name)
        return 0
    if args.command == "validate":
        print(f"ok: {len(groups)} group(s)")
        return 0
    if args.command == "map":
        if not args.values:
            parser.error("map needs at least one path")
        owner = {value: name for name, body in groups.items() for value in body["owns"] + body["tests"]}
        for value in args.values:
            print(f"{value}\t{owner.get(value, '-')}")
        return 0
    if not args.values:
        parser.error(f"{args.command} needs a group name")
    body = _group(groups, args.values[0])
    for value in body["tests" if args.command == "tests" else "owns"]:
        print(value)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
