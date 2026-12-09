#!/usr/bin/env python3
"""Measure the copied wallets' maker and taker markouts.

Implements ``docs/COPY_TRADE_ROLE_SPLIT_PREREGISTRATION_2026-12-09.md`` exactly:
one row per market fill (the tape's BUY legs), markout ``m(t+h) - m(t)`` signed
by the buy direction in basis points of the fill price, notional-weighted mean
and median per cohort/role/horizon, a seeded stationary block bootstrap for the
5 % interval, and the preregistered taker/maker/neither branch verdict.

Research only: no orders, no venue credentials, no profitability claim.  The
tape has no fee column, so fees never appear.  Reads are read-only; only the
artifact and its note are written, atomically.

Usage:
    uv run python scripts/copy_trade_role_split.py
    uv run python scripts/copy_trade_role_split.py --events … --membership …
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import config
from backend.data.copy_trade import model, roles

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_EVENTS = Path(config.TRADER_TAPE_EVENTS_PATH)
DEFAULT_MEMBERSHIP = Path(config.FACTORS_DIR) / "walkforward_consistency.json"
DEFAULT_OUT = Path(config.FACTORS_DIR) / "copy_trade_role_split.json"
DEFAULT_NOTE = Path(config.FACTORS_DIR) / "copy_trade_role_split_note.md"
PREREGISTRATION = ROOT / "docs" / "COPY_TRADE_ROLE_SPLIT_PREREGISTRATION_2026-12-09.md"

SCHEMA = "copy_trade_role_split_v1"
LABEL = "copy_trade_role_split"
COHORT_B_START_UTC = model.COHORT_B_START_UTC
COHORT_B_END_UTC = model.COHORT_B_END_UTC


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------


def _fail(message: str) -> int:
    print(f"{LABEL}: {message}", file=sys.stderr)
    return 2


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _relative(path: Path) -> str:
    """Repo-relative when possible, so a run from a worktree hashes the same."""

    resolved = path.resolve()
    for base in (ROOT, Path(config.VAR_DIR).resolve().parent):
        try:
            return str(resolved.relative_to(base))
        except ValueError:
            continue
    return str(path)


def _epoch(text: str) -> int:
    return int(datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp())


def load_memberships(path: Path) -> dict[str, list[str]]:
    """``month -> sorted wallets`` over every variant in the artifact."""

    document = json.loads(path.read_text(encoding="utf-8"))
    memberships = document.get("memberships")
    if not isinstance(memberships, dict) or not memberships:
        raise ValueError("membership artifact has no 'memberships' block")
    by_month: dict[str, set[str]] = {}
    for variant in memberships.values():
        if not isinstance(variant, dict):
            raise ValueError("membership variants must map month -> wallets")
        for month, wallets in variant.items():
            by_month.setdefault(str(month), set()).update(
                str(wallet).lower() for wallet in wallets
            )
    return {month: sorted(wallets) for month, wallets in sorted(by_month.items())}


def load_fills(path: Path) -> pl.DataFrame:
    """The tape's BUY legs, one row per market fill, with the buyer's role."""

    frame = pl.read_parquet(
        path,
        columns=[
            "wallet",
            "role",
            "side",
            "condition_id",
            "token_symbol",
            "league",
            "timestamp",
            "log_index",
            "tx_fingerprint",
            "exec_price",
            "cost_usd",
        ],
    )
    return frame.filter(pl.col("side") == "BUY")


# ---------------------------------------------------------------------------
# Cohorts
# ---------------------------------------------------------------------------


def cohort_a_fills(fills: pl.DataFrame, memberships: dict[str, list[str]]) -> pl.DataFrame:
    """Point-in-time cohort A: a fill counts only in its own month's membership."""

    pairs = [
        {"month": month, "wallet": wallet}
        for month, wallets in memberships.items()
        for wallet in wallets
    ]
    membership = pl.DataFrame(
        pairs, schema={"month": pl.String, "wallet": pl.String}
    ).with_columns(pl.all().str.to_lowercase())
    tagged = fills.with_columns(
        pl.from_epoch("timestamp", time_unit="s").dt.strftime("%Y-%m").alias("month")
    ).with_columns(pl.col("wallet").str.to_lowercase())
    return tagged.join(membership, on=["month", "wallet"], how="inner").drop("month")


def cohort_b_fills(fills: pl.DataFrame) -> pl.DataFrame:
    """Hindsight cohort B over the declared entry window."""

    wallets = [wallet.lower() for wallet in model.COHORT_B_WALLETS]
    start = _epoch(COHORT_B_START_UTC)
    end = _epoch(COHORT_B_END_UTC)
    return fills.filter(
        pl.col("wallet").str.to_lowercase().is_in(wallets)
        & (pl.col("timestamp") >= start)
        & (pl.col("timestamp") < end)
    )


# ---------------------------------------------------------------------------
# Cells
# ---------------------------------------------------------------------------


def _segment_cells(
    fills: pl.DataFrame,
    *,
    cohort: str,
    role: str,
    kind: str,
    column: str | None,
) -> list[dict[str, Any]]:
    """Point-estimate cells for one segmentation of one role."""

    cells: list[dict[str, Any]] = []
    subset = fills.filter(pl.col("role") == role)
    if kind == "all":
        groups = [("all", subset)]
    else:
        assert column is not None
        groups = [
            (str(key), group)
            for key, group in subset.partition_by(column, as_dict=True).items()
        ]
    for segment, group in groups:
        for horizon in roles.HORIZONS:
            source = f"markout_bp_{horizon}"
            values: list[float] = []
            weights: list[float] = []
            if source in group.columns:
                for value, weight in zip(
                    group[source].to_list(), group["cost_usd"].to_list()
                ):
                    values.append(float(value) if value is not None else math.nan)
                    weights.append(float(weight) if weight is not None else math.nan)
            mean, median, n = roles.weighted_stats(values, weights)
            reported = n >= roles.MIN_CELL_FILLS
            cells.append(
                {
                    "cohort": cohort,
                    "role": role,
                    "horizon_s": horizon,
                    "segment_kind": kind,
                    "segment": segment,
                    "n": n,
                    "weighted_mean_bp": mean if reported else None,
                    "median_bp": median if reported else None,
                    "ci_lo": None,
                    "ci_hi": None,
                    "reported": bool(reported),
                }
            )
    return cells


def all_cells(
    cohort_fills: dict[str, pl.DataFrame], summaries: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    cells: list[dict[str, Any]] = []
    for cohort in ("A", "B"):
        frame = cohort_fills[cohort]
        summary = summaries[cohort]
        for role in ("maker", "taker"):
            for horizon in roles.HORIZONS:
                block = summary["markout_by_role"][role][str(horizon)]
                cells.append(
                    {
                        "cohort": cohort,
                        "role": role,
                        "horizon_s": horizon,
                        "segment_kind": "all",
                        "segment": "all",
                        "n": block["n"],
                        "weighted_mean_bp": block["weighted_mean_bp"],
                        "median_bp": block["median_bp"],
                        "ci_lo": block["ci_lo"],
                        "ci_hi": block["ci_hi"],
                        "reported": block["reported"],
                    }
                )
        for kind, column in (("month", "month"), ("league", "league")):
            tagged = frame
            if kind == "month":
                tagged = frame.with_columns(
                    pl.from_epoch("timestamp", time_unit="s")
                    .dt.strftime("%Y-%m")
                    .alias("month")
                )
            for role in ("maker", "taker"):
                cells.extend(
                    _segment_cells(
                        tagged, cohort=cohort, role=role, kind=kind, column=column
                    )
                )
    return cells


# ---------------------------------------------------------------------------
# Note
# ---------------------------------------------------------------------------


def _fmt(value: Any, digits: int = 2) -> str:
    if value is None:
        return "not available"
    return f"{float(value):,.{digits}f}"


def render_note(artifact: dict[str, Any]) -> str:
    """Render the note from the artifact alone; no number is typed by hand."""

    cohorts = artifact["cohorts"]
    lines: list[str] = [
        "# Maker/taker markout split — result (2026-12-09)",
        "",
        "> Generated by `scripts/copy_trade_role_split.py` from "
        "`var/factors/copy_trade_role_split.json`; every number below is read "
        "from that artifact. Descriptive measurement of execution, not a "
        "profitability or tradeability claim. No order was placed, no venue "
        "credential was used and no fund moved.",
        "",
        "## Verdict",
        "",
        f"**{artifact['verdict']}** branch, from cohort A's 30 s cells.",
        "",
    ]
    for cohort in ("A", "B"):
        block = cohorts[cohort]
        label = (
            "cohort A — point-in-time walk-forward membership"
            if cohort == "A"
            else "cohort B — hindsight set (not out-of-sample)"
        )
        lines += [
            f"## {label}",
            "",
            f"wallets {block['wallets']:,} · fills {block['fills']:,} · "
            f"maker {block['maker_fills']:,} · taker {block['taker_fills']:,} · "
            f"maker share {_fmt(block['maker_share'], 4)}",
            "",
            "| horizon | role | n | notional-weighted mean (bp) | median (bp) | 95% interval (bp) |",
            "|---|---|---|---|---|---|",
        ]
        for horizon in roles.HORIZONS:
            for role in ("maker", "taker"):
                cell = block["markout_by_role"][role][str(horizon)]
                interval = (
                    f"[{_fmt(cell['ci_lo'])}, {_fmt(cell['ci_hi'])}]"
                    if cell["ci_lo"] is not None
                    else "not available"
                )
                lines.append(
                    f"| {horizon} s | {role} | {cell['n']:,} | "
                    f"{_fmt(cell['weighted_mean_bp'])} | {_fmt(cell['median_bp'])} | "
                    f"{interval} |"
                )
        lines.append("")

    lines += ["## Limitations", ""]
    lines += [f"- {item}" for item in artifact["limitations"]]
    lines += [
        "",
        "## Provenance",
        "",
        f"- pre-registration `{artifact['preregistration']['path']}` "
        f"sha256 `{artifact['preregistration']['sha256']}`",
        f"- events `{artifact['data']['events_path']}` "
        f"sha256[:16] `{artifact['data']['events_sha256_16']}`",
        "",
        f"Schema `{artifact['schema']}`.",
        "",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


def build_artifact(
    *,
    events_path: Path,
    membership_path: Path,
    preregistration_path: Path,
) -> dict[str, Any]:
    fills = load_fills(events_path)
    memberships = load_memberships(membership_path)
    marked = roles.markout_table(fills)

    cohort_frames = {
        "A": cohort_a_fills(marked, memberships),
        "B": cohort_b_fills(marked),
    }
    summaries = {
        cohort: roles.role_summary(frame, cohort=cohort)
        for cohort, frame in cohort_frames.items()
    }
    verdict = roles.branch_verdict(summaries["A"])

    limitations = [
        "The 0 s horizon is omitted: the preregistration defines m(t) as the "
        "first print strictly after the fill, so no print can exist at or "
        "before t and a 0 s markout is undefined by that definition. The "
        "measured ladder is 5-300 s.",
        "Cohort B is the hindsight wallet set and its numbers are not "
        "out-of-sample; it is reported separately and never merged into "
        "cohort A.",
        "Cohort A is point-in-time: a fill counts only in a month where its "
        "wallet belonged to a walk-forward variant/month membership, so the "
        "same wallet contributes only inside its selected months.",
        f"Cohort B is restricted to the declared entry window "
        f"{COHORT_B_START_UTC} to {COHORT_B_END_UTC}.",
        "Markouts are descriptive of price movement after the fills. The tape "
        "has no fee column, so fees, rebates and realised PnL are out of scope.",
        "The tape's BUY legs are one row per market fill and serve as the "
        "complete print series; a print at exactly the fill's second is "
        "excluded from m(t), and a token with no later print has a null "
        "markout rather than a carried-forward price.",
        "Month and league cells report point estimates only; bootstrap "
        "intervals are computed for the cohort-level role x horizon cells the "
        "branch rule reads.",
        "The interval is a seeded stationary block bootstrap of the "
        "notional-weighted mean; it is a sampling interval for that estimate, "
        "not a confidence statement about future returns.",
    ]

    return {
        "schema": SCHEMA,
        "preregistration": {
            "path": _relative(preregistration_path),
            "sha256": _sha256_file(preregistration_path),
        },
        "data": {
            "events_path": _relative(events_path),
            "events_sha256_16": _sha256_file(events_path)[:16],
        },
        "cohorts": {"A": summaries["A"], "B": summaries["B"]},
        "cells": all_cells(cohort_frames, summaries),
        "verdict": verdict,
        "limitations": limitations,
    }


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--events", type=Path, default=DEFAULT_EVENTS)
    parser.add_argument("--membership", type=Path, default=DEFAULT_MEMBERSHIP)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--note", type=Path, default=DEFAULT_NOTE)
    args = parser.parse_args(argv)

    for path, label in (
        (args.events, "events"),
        (args.membership, "membership"),
        (PREREGISTRATION, "preregistration"),
    ):
        if not path.is_file():
            return _fail(f"missing {label} input: {path}")

    try:
        artifact = build_artifact(
            events_path=args.events,
            membership_path=args.membership,
            preregistration_path=PREREGISTRATION,
        )
    except (OSError, ValueError) as error:
        return _fail(f"cannot build artifact: {error}")

    payload = json.dumps(artifact, sort_keys=True, indent=2) + "\n"
    _write_atomic(args.out, payload)
    _write_atomic(args.note, render_note(artifact))

    a = artifact["cohorts"]["A"]["markout_by_role"]
    print(
        f"{LABEL}: verdict={artifact['verdict']} "
        f"maker30={_fmt(a['maker']['30']['weighted_mean_bp'])}bp "
        f"[{_fmt(a['maker']['30']['ci_lo'])}, {_fmt(a['maker']['30']['ci_hi'])}] "
        f"taker30={_fmt(a['taker']['30']['weighted_mean_bp'])}bp "
        f"[{_fmt(a['taker']['30']['ci_lo'])}, {_fmt(a['taker']['30']['ci_hi'])}] "
        f"n={artifact['cohorts']['A']['fills']}"
    )
    print(f"{LABEL}: wrote {args.out} and {args.note}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
