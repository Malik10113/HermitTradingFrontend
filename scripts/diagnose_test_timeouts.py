#!/usr/bin/env python3
"""Ask an LLM to diagnose tests the watchdog interrupted (tests/_watchdog.py bundles).

    diagnose_test_timeouts.py RUN_DIR [--cmd "..."] [--dry-run] [--force] [--timeout-s N]

For each ``RUN_DIR/*.json`` bundle without a ``.diagnosis.md`` (or every bundle with ``--force``), write
``<stem>.prompt.md`` (the bundle, the test source, and the repo source around each frame of the interrupted
stack) and run the diagnosis command with that prompt as its last argument; its stdout becomes
``<stem>.diagnosis.md``.  ``--dry-run`` writes the prompts only.

Command: ``--cmd``, else ``$HTF_TEST_DIAGNOSE_CMD``, else
``opencode run --archived -m claude-agent/haiku#high --agent recon`` (a read-only agent).  The prompt contains
repository source and stack traces and is sent to that LLM provider: this script is opt-in (run by
``scripts/test_domains.sh --diagnose`` or by hand) and never runs inside the test suite.  It does not edit any
repository file.  Exit 0 when every requested diagnosis was written, 1 if any command failed, 2 on bad usage.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
DEFAULT_CMD = "opencode run --archived -m claude-agent/haiku#high --agent recon"
_FRAME = re.compile(r'File "([^"]+)", line (\d+), in (\S+)')
CONTEXT_LINES = 12
MAX_FRAMES = 12

INSTRUCTIONS = """\
You are diagnosing a test in the HermitTradingFrontend repository that ran past its wall-clock budget and was
interrupted by the test watchdog. Read-only: do not edit files. Use the material below; you may read other
repository files for context.

Answer in Markdown with exactly these sections:
1. **What it was doing**: the code path at the interruption, in two or three sentences.
2. **Likely cause**: classify as one of: genuine heavy computation (size the test down or mark it slow),
   oversubscription (BLAS/Polars threads vs xdist workers), non-convergence or a runaway loop, I/O or network
   wait, deadlock, fixture cost repeated per worker, or other. Give the evidence (frame, locals, env).
3. **Suggested fix**: the smallest change, with file:line. Say if the budget itself is simply too tight.
4. **Confidence**: high, medium or low, and what would confirm it.
Do not invent measurements; if something is not in the material, say it is not available.
"""


def _snippet(path: Path, line: int) -> str | None:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return None
    lo = max(1, line - CONTEXT_LINES)
    hi = min(len(lines), line + CONTEXT_LINES)
    body = "\n".join(f"{'>' if n == line else ' '}{n:5d}  {lines[n - 1]}" for n in range(lo, hi + 1))
    return body


def _repo_frames(stack: list[str]) -> list[tuple[Path, int, str]]:
    out: list[tuple[Path, int, str]] = []
    for entry in stack:
        m = _FRAME.search(entry)
        if not m:
            continue
        path = Path(m.group(1))
        try:
            rel = path.resolve().relative_to(REPO)
        except ValueError:
            continue  # site-packages, stdlib: not repository code
        if rel.parts and rel.parts[0] in (".venv", "var"):
            continue
        out.append((REPO / rel, int(m.group(2)), m.group(3)))
    return out[-MAX_FRAMES:]


def build_prompt(bundle: dict) -> str:
    parts = [INSTRUCTIONS, "## Watchdog bundle", "```json", json.dumps(bundle, indent=2)[:20000], "```"]
    seen: set[tuple[str, int]] = set()
    parts.append("## Repository source at the interrupted frames (innermost last)")
    for path, line, func in _repo_frames(bundle.get("interrupted_at", [])):
        key = (str(path), line)
        if key in seen:
            continue
        seen.add(key)
        snip = _snippet(path, line)
        if snip is None:
            continue
        rel = path.relative_to(REPO).as_posix()
        parts += [f"### {rel}:{line} in {func}", "```python", snip, "```"]
    return "\n".join(parts) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("run_dir")
    ap.add_argument("--cmd", default=None)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--timeout-s", type=float, default=600.0)
    args = ap.parse_args(argv)

    run_dir = Path(args.run_dir)
    if not run_dir.is_dir():
        print(f"no watchdog run dir: {run_dir}", file=sys.stderr)
        return 2
    cmd = shlex.split(args.cmd or os.environ.get("HTF_TEST_DIAGNOSE_CMD") or DEFAULT_CMD)
    if not cmd:
        print("empty diagnosis command", file=sys.stderr)
        return 2

    bundles = sorted(p for p in run_dir.glob("*.json") if not p.name.endswith(".tmp"))
    if not bundles:
        print(f"no watchdog bundles in {run_dir}")
        return 0
    failed = 0
    for bundle_path in bundles:
        stem = bundle_path.with_suffix("")
        out_md = stem.with_name(stem.name + ".diagnosis.md")
        if out_md.exists() and not args.force:
            print(f"skip (diagnosed): {out_md}")
            continue
        try:
            bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            print(f"unreadable bundle {bundle_path}: {exc}", file=sys.stderr)
            failed += 1
            continue
        prompt = build_prompt(bundle)
        prompt_path = stem.with_name(stem.name + ".prompt.md")
        prompt_path.write_text(prompt, encoding="utf-8")
        if args.dry_run:
            print(f"prompt: {prompt_path}")
            continue
        try:
            res = subprocess.run(
                [*cmd, prompt], cwd=REPO, capture_output=True, text=True, timeout=args.timeout_s, check=False
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            print(f"diagnosis command failed for {bundle.get('nodeid')}: {exc}", file=sys.stderr)
            failed += 1
            continue
        if res.returncode != 0 or not res.stdout.strip():
            print(
                f"diagnosis command exited {res.returncode} for {bundle.get('nodeid')}: {res.stderr.strip()[:300]}",
                file=sys.stderr,
            )
            failed += 1
            continue
        header = f"# Diagnosis: `{bundle.get('nodeid')}`\n\nBudget {bundle.get('budget_s')} s, interrupted after " \
                 f"{bundle.get('elapsed_s')} s. Command: `{shlex.join(cmd)}`. LLM output below; verify before acting.\n\n"
        out_md.write_text(header + res.stdout, encoding="utf-8")
        print(f"diagnosis: {out_md}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
