#!/usr/bin/env python3
"""Measured half-spread per price band from the compact L2 store (challenge input).

Runs ``backend.data.challenge.spreads`` over the requested months and writes, under
the output directory:

- ``bands.parquet``: one row per (band, phase) with the weight mode recorded in
  ``weight_mode``.  ``--weight both`` writes the snapshot and token-hour rows
  together.
- ``manifest.json``: version, months, source path, per-month file size and
  mtime_ns, row and exclusion counts, phase-join status and lifecycle version,
  the band grid actually used, ``holdout_note``, git SHA, UTC ``generated_at`` and
  peak RSS.

The default output directory is keyed on every input that changes the result
(months, leagues, store root, lifecycle path, grid, weight modes), so two runs
with different configuration never write to the same directory.

Both files are written atomically (temp file + replace).  The only side effect is
the output directory; ``match_lifecycle`` is read (and built offline if absent,
as ``backend.data.lifecycle.load_lifecycle`` does).  Read-only with respect to the
store.

Usage::

    uv run python scripts/challenge_spreads.py --month 2026-04 --month 2026-05 --weight both
"""

from __future__ import annotations

import argparse
import hashlib
import json
import resource
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

import polars as pl  # noqa: E402

from backend import config  # noqa: E402
from backend.data._parquet import write_metadata_file, write_table  # noqa: E402
from backend.data.challenge import spreads as S  # noqa: E402
from backend.data.lifecycle import lifecycle_version  # noqa: E402

MANIFEST_SCHEMA = "challenge_spreads_manifest_v1"
BANDS_FILE = "bands.parquet"
MANIFEST_FILE = "manifest.json"
WEIGHT_CHOICES = ("snapshot", "token_hour", "both")
HOLDOUT_NOTE = S.HOLDOUT_NOTE
PHASE_NOTE = (
    "phase labels use the observed kickoff and are descriptive only; "
    "they may not gate a decision-time quantity"
)


class CliError(Exception):
    pass


def default_out_dir(
    months: Sequence[str],
    *,
    leagues: Sequence[str],
    books_dir: Path,
    lifecycle_path: Path,
    weights: Sequence[str],
    lo: float,
    hi: float,
    width: float,
) -> Path:
    """Output directory keyed on every input that changes the result.  Pure: no I/O."""
    key = {
        "months": sorted(set(months)),
        "version": S.SPREADS_VERSION,
        "leagues": sorted(set(leagues)),
        "books_dir": str(Path(books_dir).resolve()),
        "lifecycle_path": str(Path(lifecycle_path).resolve()),
        "grid": {"lo": lo, "hi": hi, "width": width},
        "weights": sorted(set(weights)),
        "wide_half_spread": S.WIDE_HALF_SPREAD,
        "in_play_window_s": S.IN_PLAY_WINDOW_S,
    }
    digest = hashlib.sha256(json.dumps(key, sort_keys=True).encode("utf-8")).hexdigest()[:12]
    return Path(config.VAR_DIR) / "challenge" / "spreads" / digest


def _git_sha() -> str:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    sha = out.stdout.strip()
    return sha if out.returncode == 0 and sha else "unknown"


def _peak_rss_mb() -> float:
    # ru_maxrss is KiB on Linux.
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0, 1)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _totals(month_stats: list[dict]) -> dict[str, int]:
    keys = (
        "raw_rows",
        "rows_after_dedup",
        "duplicates_dropped",
        "null_side",
        "invalid_rows",
        "out_of_band",
        "wide",
        "ok",
    )
    return {k: sum(int(m[k]) for m in month_stats) for k in keys}


def run(
    months: Sequence[str],
    *,
    weight: str,
    out_dir: Path | None,
    leagues: Sequence[str],
    books_dir: Path | None,
    lifecycle_path: Path | None,
) -> dict:
    started = time.monotonic()
    if weight not in WEIGHT_CHOICES:
        raise CliError(f"--weight must be one of {WEIGHT_CHOICES}: {weight!r}")
    if not months:
        raise CliError("at least one --month is required")
    month_list = sorted(set(months))
    weights = ["snapshot", "token_hour"] if weight == "both" else [weight]
    lo, hi, width = S.DEFAULT_LO, S.DEFAULT_HI, S.DEFAULT_WIDTH
    nb = S._validate_grid(lo, hi, width)
    lifecycle_file = Path(lifecycle_path) if lifecycle_path is not None else Path(config.LIFECYCLE_PATH)

    # Check the store before any lifecycle work: a missing store fails fast.
    root = S.store_root(books_dir)
    kickoffs = S.kickoffs_from_lifecycle(lifecycle_file)
    col = S.collect(
        month_list,
        books_dir=root,
        leagues=leagues,
        lo=lo,
        hi=hi,
        width=width,
        kickoff_ms_by_match=kickoffs,
    )
    bands = pl.concat(
        [S.summarise(col, weight=w, lo=lo, hi=hi, width=width) for w in weights], how="vertical"
    )

    destination = (
        Path(out_dir)
        if out_dir is not None
        else default_out_dir(
            month_list,
            leagues=leagues,
            books_dir=root,
            lifecycle_path=lifecycle_file,
            weights=weights,
            lo=lo,
            hi=hi,
            width=width,
        )
    )
    destination.mkdir(parents=True, exist_ok=True)
    bands_path = destination / BANDS_FILE
    write_table(
        bands.to_arrow(),
        bands_path,
        metadata={"spreads_version": S.SPREADS_VERSION, "months": ",".join(month_list), "weights": ",".join(weights)},
    )

    keys_total = sum(int(m["match_keys"]) for m in col.month_stats)
    keys_joined = sum(int(m["match_keys_with_kickoff"]) for m in col.month_stats)
    manifest = {
        "schema": MANIFEST_SCHEMA,
        "version": S.SPREADS_VERSION,
        "months": month_list,
        "weights": weights,
        "holdout_note": HOLDOUT_NOTE,
        "source": {
            "kind": "compact",
            "name": S.STORE_NAME,
            "path": str(root),
            "leagues": list(leagues),
            "filter": "market_type = 'moneyline'",
        },
        "grid": {
            "lo": lo,
            "hi": hi,
            "width": width,
            "bands": nb,
            "wide_half_spread": S.WIDE_HALF_SPREAD,
            "in_play_window_s": S.IN_PLAY_WINDOW_S,
            "band_index_rounding_decimals": 9,
        },
        "phase": {
            "source": "match_lifecycle",
            "lifecycle_path": str(lifecycle_file),
            "lifecycle_version": lifecycle_version(lifecycle_file),
            "lifecycle_rows": len(kickoffs),
            "match_keys": keys_total,
            "match_keys_with_kickoff": keys_joined,
            "joined": keys_joined > 0,
            "match_key_source": "moneyline market_slug up to YYYY-MM-DD",
            "unknown_when": "no verified match_lifecycle row",
            "note": PHASE_NOTE,
        },
        "totals": _totals(col.month_stats),
        "months_detail": col.month_stats,
        "outputs": {
            BANDS_FILE: {"rows": int(bands.height), "sha256": _sha256_file(bands_path)},
        },
        "git_sha": _git_sha(),
        "generated_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "wall_s": round(time.monotonic() - started, 1),
        "peak_rss_mb": _peak_rss_mb(),
    }
    write_metadata_file(destination / MANIFEST_FILE, manifest)
    return {"out_dir": destination, "bands": bands, "manifest": manifest}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--month", action="append", default=[], help="YYYY-MM (repeatable)")
    parser.add_argument("--weight", choices=WEIGHT_CHOICES, default="both")
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="output directory (default var/challenge/spreads/<sha12>, keyed on the full configuration)",
    )
    parser.add_argument("--league", action="append", default=[], help="league (repeatable; default all four)")
    parser.add_argument("--books-dir", type=Path, default=None, help="store root (default config.BOOKS_DIR)")
    parser.add_argument("--lifecycle-path", type=Path, default=None, help="match_lifecycle parquet (default config)")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    leagues = args.league or list(S.DEFAULT_LEAGUES)
    try:
        result = run(
            args.month,
            weight=args.weight,
            out_dir=args.out,
            leagues=leagues,
            books_dir=args.books_dir,
            lifecycle_path=args.lifecycle_path,
        )
    except FileNotFoundError as exc:
        print(f"challenge_spreads: {exc}", file=sys.stderr)
        return 2
    except (CliError, ValueError) as exc:
        print(f"challenge_spreads: {exc}", file=sys.stderr)
        return 2
    print(f"wrote {result['out_dir'] / BANDS_FILE} ({result['bands'].height} rows)")
    print(f"wrote {result['out_dir'] / MANIFEST_FILE}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
