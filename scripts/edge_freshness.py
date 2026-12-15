"""Snapshot-freshness study for the copy-trade edge v2 programme (roadmap §4.3, §7.1).

Usage::

    uv run python scripts/edge_freshness.py [--months YYYY-MM ...] [--out <dir>]

Reads the compacted order-book store (``config.BOOKS_DIR``) read-only, one month at a time, and
writes ``<out>/freshness.parquet`` (FRESHNESS_SCHEMA) and ``<out>/freshness_summary.json``.
The JSON summary is also printed.  Defaults: all TEST_MONTHS and EXCLUDED_MONTHS, and
``var/edge/freshness/`` under the repository root.  Exit status 2 names the dataset when the
store is missing.  ``interpretation_inputs`` carries numbers only; it does not draw conclusions.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import polars as pl

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from backend import config  # noqa: E402
from backend.data.copy_trade.edge import book  # noqa: E402
from backend.data.copy_trade.edge import contracts as C  # noqa: E402

DEFAULT_OUT = REPO_ROOT / "var" / "edge" / "freshness"


def _quantile(values: pl.Series, q: float) -> float | None:
    if values.len() == 0:
        return None
    return float(values.quantile(q, "linear"))


def _overall(gaps: pl.DataFrame) -> dict[str, Any]:
    """Pooled gap statistics over every month (exact: computed from the gap values themselves)."""

    gap = gaps["gap_s"]
    n = gap.len()
    fresh = gap.clip(upper_bound=C.FRESH_BOOK_S).sum()
    total = gap.sum()
    by_league: dict[str, float] = {}
    for league, sub in gaps.group_by("league"):
        s = sub["gap_s"]
        by_league[str(league[0])] = float(s.clip(upper_bound=C.FRESH_BOOK_S).sum() / s.sum())
    return {
        "n_gaps": int(n),
        "gap_median_s": _quantile(gap, 0.5),
        "gap_p90_s": _quantile(gap, 0.9),
        "gap_p99_s": _quantile(gap, 0.99),
        "share_gap_gt_60": float((gap > 60).mean()) if n else None,
        "share_time_fresh": float(fresh / total) if n and total else None,
        "share_time_fresh_by_league": dict(sorted(by_league.items())),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--months",
        nargs="+",
        default=list(C.TEST_MONTHS) + list(C.EXCLUDED_MONTHS),
        help="year-month partitions to study (default: TEST_MONTHS and EXCLUDED_MONTHS)",
    )
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="output directory")
    args = parser.parse_args(argv)

    frames: list[pl.DataFrame] = []
    gap_parts: list[pl.DataFrame] = []
    per_month: dict[str, dict[str, int]] = {}
    try:
        for month in args.months:
            snaps = book._snapshot_rows(month)
            frames.append(book._freshness_from_snapshots(snaps, month))
            gap_parts.append(snaps.filter(pl.col("gap_s").is_not_null()).select(["league", "gap_s"]))
            per_month[month] = {
                "n_snapshots": int(snaps.height),
                "n_tokens": int(snaps["token_id"].n_unique()) if snaps.height else 0,
            }
    except FileNotFoundError as exc:
        print(f"edge_freshness: {exc}", file=sys.stderr)
        return 2

    freshness = (
        pl.concat(frames, how="vertical") if frames else C.empty_frame(C.FRESHNESS_SCHEMA)
    )
    freshness = C.conform(freshness, C.FRESHNESS_SCHEMA)
    C.check_schema(freshness, C.FRESHNESS_SCHEMA)
    gaps = (
        pl.concat(gap_parts, how="vertical")
        if gap_parts
        else pl.DataFrame(schema={"league": pl.Utf8, "gap_s": pl.Float64})
    )
    overall = _overall(gaps)

    summary: dict[str, Any] = {
        "builder_version": book.BUILDER_VERSION,
        "contracts_version": C.CONTRACTS_VERSION,
        "books_dir": str(config.BOOKS_DIR),
        "months": list(args.months),
        "months_without_snapshots": [m for m in args.months if per_month[m]["n_snapshots"] == 0],
        "per_month": per_month,
        "counts": {
            "freshness_rows": int(freshness.height),
            "snapshots": int(sum(v["n_snapshots"] for v in per_month.values())),
            "gaps": overall["n_gaps"],
            "token_months": int(sum(v["n_tokens"] for v in per_month.values())),
        },
        "phase_note": "phase is 'unknown' for every row: the store has no match key; see book._snapshot_rows",
        "interpretation_inputs": {
            "fresh_book_s": C.FRESH_BOOK_S,
            "staleness_s": C.BOOK_STALENESS_S,
            "n_gaps": overall["n_gaps"],
            "gap_median_s": overall["gap_median_s"],
            "gap_p90_s": overall["gap_p90_s"],
            "gap_p99_s": overall["gap_p99_s"],
            "share_gap_gt_60": overall["share_gap_gt_60"],
            "share_time_fresh": overall["share_time_fresh"],
            "share_time_fresh_by_league": overall["share_time_fresh_by_league"],
        },
    }

    args.out.mkdir(parents=True, exist_ok=True)
    freshness.write_parquet(args.out / "freshness.parquet")
    (args.out / "freshness_summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n")
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
