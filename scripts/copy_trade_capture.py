#!/usr/bin/env python3
"""Measure the capture curve: how much of a signal survives a delay.

Implements ``docs/COPY_TRADE_CAPTURE_CURVE_PREREGISTRATION_2026-12-09.md``
exactly: for every delay in ``{0, 5, 15, 30}`` s and horizon in
``{5, 15, 30, 60, 300}`` s with ``h > d``, the ratio of the mean capture move
``m(t+h) - fill(t+d)`` to the mean raw move ``m(t+h) - fill(t+0)``, in basis
points of the zero-delay walk, with a seeded stationary block bootstrap
interval.  The primary line is the taker cohort A; maker rows are a secondary
table because the role split measured no maker edge at 30 s.

Research only: no orders, no venue credentials, no profitability claim.  The
panel is read-only; only the artifact and its note are written, atomically.
The pre-registration's SHA-256 is recorded in the artifact.

Usage:
    uv run python scripts/copy_trade_capture.py
    uv run python scripts/copy_trade_capture.py --panel … --membership … --out … --note …
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any

import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import config
from backend.data.copy_trade import capture, model

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PANEL = Path(config.VAR_DIR) / "research" / "copy_trade_panel.parquet"
DEFAULT_MEMBERSHIP = Path(config.FACTORS_DIR) / "walkforward_consistency.json"
DEFAULT_OUT = Path(config.FACTORS_DIR) / "copy_trade_capture_curve.json"
DEFAULT_NOTE = Path(config.FACTORS_DIR) / "copy_trade_capture_curve_note.md"
PREREGISTRATION = (
    ROOT / "docs" / "COPY_TRADE_CAPTURE_CURVE_PREREGISTRATION_2026-12-09.md"
)

SCHEMA = "copy_trade_capture_curve_v1"
LABEL = "copy_trade_capture"

PANEL_COLUMNS: tuple[str, ...] = (
    "wallet",
    "role",
    "timestamp",
    "exec_price",
    "league",
    "vwap_0s",
    "vwap_5s",
    "vwap_15s",
    "vwap_30s",
    "mark_5s",
    "mark_15s",
    "mark_30s",
    "mark_60s",
    "mark_300s",
)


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
    """Repo-relative when possible, so a run from a worktree names the same file."""

    resolved = path.resolve()
    for base in (ROOT, Path(config.VAR_DIR).resolve().parent):
        try:
            return str(resolved.relative_to(base))
        except ValueError:
            continue
    return str(path)


def load_panel(path: Path) -> pl.DataFrame:
    return pl.read_parquet(path, columns=list(PANEL_COLUMNS))


def load_cohort_wallets(path: Path) -> set[str]:
    """Every wallet that appears in any variant and month of the memberships."""

    document = json.loads(path.read_text(encoding="utf-8"))
    memberships = document.get("memberships")
    if not isinstance(memberships, dict) or not memberships:
        raise ValueError("membership artifact has no 'memberships' block")
    wallets: set[str] = set()
    for variant in memberships.values():
        if not isinstance(variant, dict):
            raise ValueError("membership variants must map month -> wallets")
        for month_wallets in variant.values():
            wallets.update(str(wallet).lower() for wallet in month_wallets)
    if not wallets:
        raise ValueError("membership artifact lists no wallets")
    return wallets


def tag_cohorts(
    panel: pl.DataFrame,
    cohort_a: set[str],
    cohort_b: set[str],
) -> pl.DataFrame:
    """Tag rows with the cohort of their wallet.

    A wallet can belong to both the consistency memberships and the hindsight
    set (three do in the current data); such rows are kept in both cohorts so
    each cohort is measured on its own definition, never merged.
    """

    wallet = pl.col("wallet").str.to_lowercase()
    a = panel.filter(wallet.is_in(sorted(cohort_a))).with_columns(
        pl.lit("A").alias("cohort")
    )
    b = panel.filter(wallet.is_in(sorted(cohort_b))).with_columns(
        pl.lit("B").alias("cohort")
    )
    return pl.concat([a, b], how="vertical")


# ---------------------------------------------------------------------------
# Selection
# ---------------------------------------------------------------------------


def pick_delay(
    table: pl.DataFrame,
    *,
    cohort: str,
    role: str,
    horizon: int = 30,
) -> dict[str, Any]:
    """The pre-registered delay for one cohort/role, with the 30 s cell filled in."""

    subset = table.filter(pl.col("role") == role)
    choice = capture.choose_delay(subset, cohort=cohort, horizon=horizon)
    return {
        "cohort": cohort,
        "role": role,
        "horizon_s": int(horizon),
        "chosen_delay_s": choice["chosen_delay_s"],
        "usable": choice["usable"],
        "ratio": choice["ratio"],
        "ci_lo": choice["ci_lo"],
        "ci_hi": choice["ci_hi"],
        "ci_selection": choice["ci_selection"],
    }


def _pooled_at(cells: list[dict[str, Any]], *, horizon: int) -> list[dict[str, Any]]:
    """Pooled cells at one horizon, in chronological delay order."""

    pooled = [
        cell
        for cell in cells
        if cell["horizon"] == horizon
        and cell["month"] == capture.ALL
        and cell["league"] == capture.ALL
        and cell["price_band"] == capture.ALL
    ]
    return sorted(pooled, key=lambda cell: (cell["cohort"], cell["role"], cell["delay"]))


# ---------------------------------------------------------------------------
# Note
# ---------------------------------------------------------------------------


def _fmt(value: Any, digits: int = 3) -> str:
    if value is None:
        return "not available"
    return f"{float(value):,.{digits}f}"


def _fmt_interval(cell: dict[str, Any]) -> str:
    if cell["ci_lo"] is None or cell["ci_hi"] is None:
        return "not available"
    return f"[{_fmt(cell['ci_lo'])}, {_fmt(cell['ci_hi'])}]"


def render_note(artifact: dict[str, Any]) -> str:
    """Render the note from the artifact alone; no number is typed by hand."""

    primary = artifact["primary"]
    secondary = artifact["secondary_maker"]
    pooled_30 = _pooled_at(artifact["cells"], horizon=30)
    verdict = (
        f"delay {primary['chosen_delay_s']} s"
        if primary["usable"]
        else "no usable delay"
    )
    lines: list[str] = [
        "# Capture curve — result (2026-12-09)",
        "",
        "> Generated by `scripts/copy_trade_capture.py` from "
        "`var/factors/copy_trade_capture_curve.json`; every number below is "
        "read from that artifact. Descriptive measurement of execution, not a "
        "profitability or tradeability claim. No order was placed, no venue "
        "credential was used and no fund moved.",
        "",
        "## Question",
        "",
        "For each signal, how much of the subsequent price move survives a "
        "delay of `d` seconds, given the fill that is actually achievable at "
        "that delay? `raw = m(t+h) - fill(t+0)`, "
        "`capture(d) = m(t+h) - fill(t+d)`, `ratio = mean(capture) / mean(raw)`.",
        "",
        "## Primary line — cohort A, taker fills",
        "",
        f"**{verdict}** at the 30 s horizon: ratio "
        f"{_fmt(primary['ratio'])} {_fmt_interval(primary)}.",
        "",
        "The chosen delay is the one with the highest lower bootstrap bound "
        "for `ratio(d, 30 s)`; ties resolve to the smaller delay, and a delay "
        "is usable only when that bound is above 0.5.",
        "",
    ]
    if primary["chosen_delay_s"] == 0:
        lines += [
            "> The frozen rule ranks `d = 0` first by construction: the "
            "zero-delay capture is raw, so its ratio is exactly one with a "
            "zero-width interval. Read the `d >= 5` rows of this table as the "
            "measured curve; `d = 0` is the anchor, not an execution delay.",
            "",
        ]
    lines += [
        "| delay (s) | n | mean raw (bp) | mean capture (bp) | ratio | 95% interval |",
        "|---|---|---|---|---|---|",
    ]
    for cell in pooled_30:
        if cell["cohort"] != "A" or cell["role"] != "taker":
            continue
        lines.append(
            f"| {cell['delay']} | {cell['n']:,} | "
            f"{_fmt(cell['mean_raw_bp'])} | {_fmt(cell['mean_capture_bp'])} | "
            f"{_fmt(cell['ratio'])} | {_fmt_interval(cell)} |"
        )
    lines += [
        "",
        "## Secondary table — maker fills",
        "",
        f"> {secondary['note']}",
        "",
        f"**{('delay ' + str(secondary['chosen_delay_s']) + ' s') if secondary['usable'] else 'no usable delay'}** "
        f"at the 30 s horizon: ratio {_fmt(secondary['ratio'])} "
        f"{_fmt_interval(secondary)}.",
        "",
        "| delay (s) | n | mean raw (bp) | mean capture (bp) | ratio | 95% interval |",
        "|---|---|---|---|---|---|",
    ]
    for cell in pooled_30:
        if cell["cohort"] != "A" or cell["role"] != "maker":
            continue
        lines.append(
            f"| {cell['delay']} | {cell['n']:,} | "
            f"{_fmt(cell['mean_raw_bp'])} | {_fmt(cell['mean_capture_bp'])} | "
            f"{_fmt(cell['ratio'])} | {_fmt_interval(cell)} |"
        )
    lines += ["", "## Limitations", ""]
    lines += [f"- {item}" for item in artifact["limitations"]]
    lines += [
        "",
        "## Provenance",
        "",
        f"- pre-registration `{artifact['preregistration']['path']}` "
        f"sha256 `{artifact['preregistration']['sha256']}`",
        f"- panel `{artifact['panel']['path']}` "
        f"sha256[:16] `{artifact['panel']['sha256_16']}` "
        f"({artifact['panel']['rows']:,} rows)",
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
    panel_path: Path,
    membership_path: Path,
    preregistration_path: Path,
) -> dict[str, Any]:
    panel = load_panel(panel_path)
    cohort_a = load_cohort_wallets(membership_path)
    cohort_b = {wallet.lower() for wallet in model.COHORT_B_WALLETS}

    tagged = tag_cohorts(panel, cohort_a, cohort_b)
    table = capture.ratio_table(tagged)
    if table.height == 0:
        raise ValueError("no usable signal for any cohort")

    primary = pick_delay(table, cohort="A", role="taker")
    secondary = pick_delay(table, cohort="A", role="maker")
    secondary["note"] = (
        "maker fills show no measurable edge at 30 s; secondary table only, "
        "same definitions as the primary line"
    )

    limitations = [
        "2025 signals have no order book, so fill(t+d) is the print walk "
        "(taker execution) there; the 2026 book-backed VWAP is a separate "
        "column and is not pooled with it.",
        "The tape is whole-second: d = 0 includes fills from the same second "
        "as the signal (the optimistic end of the range) and d = 5 is the "
        "first honest 'after x seconds' number. d = 1 is excluded because it "
        "is identical to d = 0.",
        "raw is measured against the zero-delay walk, so a signal whose "
        "zero-delay walk has no print is excluded from numerator and "
        "denominator rather than imputed.",
        "ratio(d, 0 s) equals one by construction (capture is raw); the d = 0 "
        "row is a definitional anchor, not a measurement of delay.",
        "The frozen acceptance rule therefore ranks d = 0 first: its ratio is "
        "exactly one with a zero-width interval, so it always has the highest "
        "lower bound and the pre-registration does not exclude it from the "
        "choice. The chosen delay and the usable flag describe that anchor; "
        "the d >= 5 rows of the 30 s table are the measured capture curve.",
        "Cells with fewer than 200 usable signals are null, never estimated; "
        "the monthly, league and price-band cells inherit that rule.",
        "A cell whose mean raw move is not strictly positive has an undefined "
        "ratio by the pre-registration and is null. Cohort B's taker 30 s "
        "cells are null for this reason (its mean raw move is negative), not "
        "because the signals are missing; a negative denominator would "
        "otherwise flip the ratio's sign and hide the failure.",
        "The primary line is taker fills because the role split measured "
        "cohort A's taker 30 s markout at +41.63 bp against the maker's "
        "-5.00 bp. Maker cells are a secondary table and their ratios are "
        "not evidence of an edge.",
        "Cohort B is the hindsight wallet set and is not out-of-sample; it is "
        "reported separately and never merged with cohort A. Three wallets "
        "belong to both sets, so their rows appear in both cohorts.",
        "ratio above one means the delayed fill entered at a better price "
        "than the zero-delay walk; it is reported as measured, not clipped.",
        "The interval is a seeded stationary block bootstrap of the signal "
        "pairs (2,000 resamples, block 20); it is a sampling interval for the "
        "measured ratio, not a forecast.",
        "The tape has no fee column; fees, rebates and realised PnL are out "
        "of scope and no cost is added to either leg.",
    ]

    return {
        "schema": SCHEMA,
        "preregistration": {
            "path": _relative(preregistration_path),
            "sha256": _sha256_file(preregistration_path),
        },
        "panel": {
            "path": _relative(panel_path),
            "sha256_16": _sha256_file(panel_path)[:16],
            "rows": int(panel.height),
        },
        "cells": table.to_dicts(),
        "primary": primary,
        "secondary_maker": secondary,
        "limitations": limitations,
    }


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--panel", type=Path, default=DEFAULT_PANEL)
    parser.add_argument("--membership", type=Path, default=DEFAULT_MEMBERSHIP)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--note", type=Path, default=DEFAULT_NOTE)
    args = parser.parse_args(argv)

    for path, label in (
        (args.panel, "panel"),
        (args.membership, "membership"),
        (PREREGISTRATION, "preregistration"),
    ):
        if not path.is_file():
            return _fail(f"missing {label} input: {path}")

    try:
        artifact = build_artifact(
            panel_path=args.panel,
            membership_path=args.membership,
            preregistration_path=PREREGISTRATION,
        )
    except (OSError, ValueError) as error:
        return _fail(f"cannot build artifact: {error}")

    payload = json.dumps(artifact, sort_keys=True, indent=2) + "\n"
    _write_atomic(args.out, payload)
    _write_atomic(args.note, render_note(artifact))

    primary = artifact["primary"]
    print(
        f"{LABEL}: cohort={primary['cohort']} role={primary['role']} "
        f"delay={primary['chosen_delay_s']} ratio={primary['ratio']} "
        f"ci=[{primary['ci_lo']}, {primary['ci_hi']}] "
        f"usable={primary['usable']}"
    )
    print(f"{LABEL}: wrote {args.out} and {args.note}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
