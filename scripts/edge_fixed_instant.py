#!/usr/bin/env python
"""Fixed-instant state strategy (roadmap §7.2): rows and summary.

Builds FIXED_INSTANT_SCHEMA rows month by month, then writes ``rows.parquet`` and
``summary.json`` under ``--out``.  The summary reports, per instant and per exec source,
n, mean ``edge_settle`` and a match-cluster bootstrap 95% CI.  The T0 verdict ``t0`` is on
the executable rows (``book`` and ``book_quiet``); ``t0_fresh_only`` is the sensitivity on
``book`` rows only.  Fallback-priced rows are reported in ``by_exec_source`` and are never
pooled into either verdict.

Reads the sibling-derived spine and lifecycle read-only; missing inputs exit with status 2
and a message naming the dataset.
"""

from __future__ import annotations

import argparse
import os
import json
import sys
from pathlib import Path
from typing import Any, Sequence

import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend import config  # noqa: E402
from backend.data.copy_trade.edge import contracts as C  # noqa: E402
from backend.data.copy_trade.edge import fixed_instant, harness  # noqa: E402
from backend.data.copy_trade.research.io import atomic_write_json_indent  # noqa: E402

NOT_COMPUTED = "not_computed"
# Rows that price a decision from a usable book (quiet-book rule).  Fallback and partial rows are not.
EXECUTABLE_SOURCES = ("book", "book_quiet")


def _group_label(value: object) -> str:
    return NOT_COMPUTED if value is None else str(value)


def _ci_block(frame: pl.DataFrame) -> dict[str, Any]:
    valued = frame.filter(pl.col("edge_settle").is_not_null())
    ci = harness.cluster_bootstrap(valued, "edge_settle", cluster_col="match_key")
    return {
        "n": int(valued.height),
        "mean_edge_settle": ci.mean,
        "ci95_lo": ci.lo,
        "ci95_hi": ci.hi,
        "n_clusters": int(ci.n_clusters),
    }


def _t0_block(rows: pl.DataFrame) -> dict[str, Any]:
    """T0 verdict on the given rows (edge_settle not null).

    ``pass`` requires the T0 rule (mean > 0 and CI lower bound > 0); no rows -> ``not_available``;
    too few match clusters for the registered effect size -> ``underpowered``; otherwise ``fail``.
    """

    valued = rows.filter(pl.col("edge_settle").is_not_null())
    if valued.height == 0:
        return {"verdict": "not_available", "passed": False, "n_clusters": 0, "n_rows": 0}
    test = harness.t0_test(valued, "edge_settle", cluster_col="match_key")
    power = harness.power_verdict(int(test["n_clusters"]))
    if test["passed"]:
        verdict = "pass"
    elif power["underpowered"]:
        verdict = "underpowered"
    else:
        verdict = "fail"
    return {
        "verdict": verdict,
        "passed": bool(test["passed"]),
        "n_clusters": int(test["n_clusters"]),
        "n_rows": int(test["n_rows"]),
        "mde": power["mde"],
        "effect": power["effect"],
    }


def summarise(rows: pl.DataFrame) -> dict[str, Any]:
    """Per instant: by exec source (n, mean, CI), null reasons, and two T0 verdicts.

    ``t0`` is on the executable rows (``book`` and ``book_quiet``).  ``t0_fresh_only`` is the
    sensitivity on ``book`` rows only.  Fallback and partial-book rows are never pooled into
    either verdict; ``by_exec_source`` keeps every group.
    """

    C.check_schema(rows, C.FIXED_INSTANT_SCHEMA)
    instants: dict[str, Any] = {}
    for name in C.FIXED_INSTANTS:
        per_inst = rows.filter(pl.col("instant") == name)
        sources: dict[str, Any] = {}
        for label in sorted({_group_label(v) for v in per_inst["exec_source"].to_list()}):
            if label == NOT_COMPUTED:
                sub = per_inst.filter(pl.col("exec_source").is_null())
            else:
                sub = per_inst.filter(pl.col("exec_source") == label)
            sources[label] = _ci_block(sub)

        reasons: dict[str, int] = {}
        for reason in per_inst["null_reason"].to_list():
            if reason is not None:
                reasons[reason] = reasons.get(reason, 0) + 1

        executable = per_inst.filter(pl.col("exec_source").is_in(list(EXECUTABLE_SOURCES)))
        fresh = per_inst.filter(pl.col("exec_source") == "book")
        instants[name] = {
            "by_exec_source": sources,
            "null_reasons": reasons,
            "t0": _t0_block(executable),
            "t0_fresh_only": _t0_block(fresh),
        }

    return {
        "builder_version": fixed_instant.BUILDER_VERSION,
        "contracts_version": C.CONTRACTS_VERSION,
        "n_rows": rows.height,
        "instants": instants,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fixed-instant state strategy rows and summary (roadmap §7.2).")
    parser.add_argument(
        "--months",
        nargs="+",
        default=list(C.TEST_MONTHS),
        help="months to build, YYYY-MM (default: the registered test months)",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=Path(config.VAR_DIR) / "edge" / "fixed_instant",
        help="output directory for rows.parquet and summary.json",
    )
    args = parser.parse_args(argv)

    frames: list[pl.DataFrame] = []
    try:
        for month in args.months:
            # Month by month: each month loads its own spine window, then releases it.
            frames.append(fixed_instant.build_fixed_instant_month(month))
    except FileNotFoundError as exc:
        print(f"edge_fixed_instant: {exc}", file=sys.stderr)
        return 2

    rows = pl.concat(frames, how="vertical") if frames else C.empty_frame(C.FIXED_INSTANT_SCHEMA)
    rows = C.conform(rows, C.FIXED_INSTANT_SCHEMA)

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    temporary = out / f".rows.parquet.tmp-{os.getpid()}"
    rows.write_parquet(temporary, compression="zstd", statistics=False)
    os.replace(temporary, out / "rows.parquet")

    summary = summarise(rows)
    summary["months"] = list(args.months)
    atomic_write_json_indent(out / "summary.json", summary)
    print(json.dumps(summary, sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
