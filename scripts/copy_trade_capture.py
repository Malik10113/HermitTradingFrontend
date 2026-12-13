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
import json
import sys
from pathlib import Path
from typing import Any

import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import config
from backend.data.copy_trade import capture, cohort_windows, model
from backend.data.copy_trade.research.fmt import fmt_number as _fmt
from backend.data.copy_trade.research.io import (
    atomic_write_text as _write_atomic,
    relative_path as _relative,
    sha256_file as _sha256_file,
)

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PANEL = Path(config.VAR_DIR) / "research" / "copy_trade_panel.parquet"
DEFAULT_MEMBERSHIP = Path(config.FACTORS_DIR) / "walkforward_consistency.json"
DEFAULT_OUT = Path(config.FACTORS_DIR) / "copy_trade_capture_curve.json"
DEFAULT_NOTE = Path(config.FACTORS_DIR) / "copy_trade_capture_curve_note.md"
PREREGISTRATION = (
    ROOT / "docs" / "COPY_TRADE_CAPTURE_CURVE_PREREGISTRATION_2026-12-09.md"
)
DEFAULT_OUT_V2 = Path(config.FACTORS_DIR) / "copy_trade_capture_curve_v2.json"
DEFAULT_NOTE_V2 = Path(config.FACTORS_DIR) / "copy_trade_capture_curve_v2_note.md"
PREREGISTRATION_V2 = (
    ROOT / "docs" / "COPY_TRADE_CAPTURE_CURVE_PREREGISTRATION_V2_2026-12-11.md"
)

SCHEMA = "copy_trade_capture_curve_v1"
SCHEMA_V2 = "copy_trade_capture_curve_v2"
LABEL = "copy_trade_capture"

#: Output and registration paths per ``--spec``.  v1 paths are never v2 paths.
SPEC_PATHS: dict[str, dict[str, Path]] = {
    "v1": {
        "out": DEFAULT_OUT,
        "note": DEFAULT_NOTE,
        "preregistration": PREREGISTRATION,
    },
    "v2": {
        "out": DEFAULT_OUT_V2,
        "note": DEFAULT_NOTE_V2,
        "preregistration": PREREGISTRATION_V2,
    },
}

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


def load_panel(path: Path) -> pl.DataFrame:
    return pl.read_parquet(path, columns=list(PANEL_COLUMNS))


def tag_cohorts(
    panel: pl.DataFrame,
    cohort_a: pl.Series,
    cohort_b: set[str],
) -> pl.DataFrame:
    """Tag rows with the cohort of their wallet.

    ``cohort_a`` is the boolean mask from ``cohort_windows.cohort_a_mask``: a
    row is Cohort A only inside a decision window for its wallet.  A wallet can
    belong to both the consistency memberships and the hindsight set (three do
    in the current data); such rows are kept in both cohorts so each cohort is
    measured on its own definition, never merged.
    """

    wallet = pl.col("wallet").str.to_lowercase()
    a = panel.filter(cohort_a).with_columns(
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
# Capture v2 (split-sample choice; registration V2, 2026-12-11)
# ---------------------------------------------------------------------------

V2_SECONDARY_NOTE = (
    "maker fills show no measurable edge at 30 s; secondary table only, "
    "same definitions as the primary line"
)

V2_LIMITATIONS: tuple[str, ...] = (
    "Split sample: distinct UTC months are numbered 1, 2, 3, ... ascending; "
    "even positions choose the execution delay and odd positions report it "
    "(owner decision 2026-12-11).",
    "The execution delay is chosen only among the registered candidates d = 5 "
    "and 15 s on CHOOSE months (d = 30 s has no cell at the 30 s horizon, since "
    "h > d). d = 0 is the anchor of raw and is never a candidate.",
    "The usable flag is the interval of the chosen delay on REPORT months. "
    "The choose-table cells are the choice's inputs, not a result; the "
    "CHOOSE-month interval is not reported as a result.",
    "2025 signals have no order book, so fill(t+d) is the print walk "
    "(taker execution) there; the 2026 book-backed VWAP is a separate "
    "column and is not pooled with it.",
    "The tape is whole-second: d = 0 includes fills from the same second as "
    "the signal, and d = 5 is the first 'after x seconds' number.",
    "raw is measured against the zero-delay walk, so a signal whose "
    "zero-delay walk has no print is excluded from numerator and denominator "
    "rather than imputed.",
    "Cells with fewer than 200 usable signals are null, never estimated. "
    "A cell whose mean raw move is not strictly positive is null.",
    "A sample with fewer than two distinct months has no CHOOSE month, so no "
    "delay is chosen and the report fields are null with a reason.",
    "Cohort B is the hindsight wallet set and is not out-of-sample; it is "
    "reported separately and never merged with cohort A.",
    "The interval is a seeded stationary block bootstrap of the signal pairs "
    "(2,000 resamples, block 20); it is a sampling interval for the measured "
    "ratio, not a forecast.",
    "The tape has no fee column; fees, rebates and realised PnL are out of "
    "scope and no cost is added to either leg.",
    "Results are historical simulation output only: not a profitability, "
    "tradeability or significance claim.",
)


def _build_artifact_v2(
    *,
    panel_path: Path,
    membership_path: Path,
    preregistration_path: Path,
) -> dict[str, Any]:
    panel = load_panel(panel_path)
    memberships = cohort_windows.load_cohort_a_memberships(membership_path)
    cohort_a = cohort_windows.cohort_a_mask(panel, memberships)
    cohort_b = {wallet.lower() for wallet in model.COHORT_B_WALLETS}

    tagged = tag_cohorts(panel, cohort_a, cohort_b)
    assignment = capture.month_assignment(tagged)
    if not assignment:
        raise ValueError("no usable signal for any cohort")
    choose_months = capture.months_in_role(assignment, capture.V2_CHOOSE)
    report_months = capture.months_in_role(assignment, capture.V2_REPORT)

    choose_table = capture.ratio_table(
        capture.restrict_to_months(tagged, choose_months)
    )
    report_table = capture.ratio_table(
        capture.restrict_to_months(tagged, report_months)
    )

    choose_primary = capture.choose_delay_v2(choose_table, cohort="A", role="taker")
    choose_secondary = capture.choose_delay_v2(
        choose_table, cohort="A", role="maker"
    )
    membership_sha256 = _sha256_file(membership_path)
    panel_sha256 = _sha256_file(panel_path)
    preregistration_sha256 = _sha256_file(preregistration_path)
    report_primary = capture.report_delay_v2(
        report_table,
        cohort="A",
        role="taker",
        chosen_delay_s=choose_primary["chosen_delay_s"],
    )
    report_secondary = capture.report_delay_v2(
        report_table,
        cohort="A",
        role="maker",
        chosen_delay_s=choose_secondary["chosen_delay_s"],
    )
    report_secondary["note"] = V2_SECONDARY_NOTE
    choose_secondary["note"] = V2_SECONDARY_NOTE

    return {
        "schema": SCHEMA_V2,
        "spec": "v2",
        "preregistration": {
            "path": _relative(preregistration_path),
            "sha256": preregistration_sha256,
        },
        "panel": {
            "path": _relative(panel_path),
            "sha256": panel_sha256,
            "sha256_16": panel_sha256[:16],
            "rows": int(panel.height),
        },
        # Every input the runner read, with its full sha256 (registration V2,
        # "The runner records the sha256 of each input").
        "inputs": {
            "panel": {
                "path": _relative(panel_path),
                "sha256": panel_sha256,
                "rows": int(panel.height),
            },
            "membership": {
                "path": _relative(membership_path),
                "sha256": membership_sha256,
            },
            "preregistration": {
                "path": _relative(preregistration_path),
                "sha256": preregistration_sha256,
            },
        },
        "month_assignment": assignment,
        "registered_delays_s": list(capture.V2_REGISTERED_DELAYS),
        # Evaluated candidates of the primary (cohort A, taker) choice, and the
        # registered delays that were not evaluable, each with its reason.
        "candidate_delays_s": choose_primary["candidate_delays_s"],
        "not_evaluable_delays": choose_primary["not_evaluable_delays"],
        "excluded_delays_s": [0],
        "choose": {
            "sample": "even-position months",
            "months": choose_months,
            "cells": choose_table.to_dicts(),
            "primary": choose_primary,
            "secondary_maker": choose_secondary,
        },
        "report": {
            "sample": "odd-position months",
            "months": report_months,
            "cells": report_table.to_dicts(),
            "primary": report_primary,
            "secondary_maker": report_secondary,
        },
        "limitations": list(V2_LIMITATIONS),
    }


def _status_text(reason: str) -> str:
    """A stored reason as a sentence fragment: 'not available: x' becomes 'x.'."""

    prefix = "not available: "
    body = reason[len(prefix) :] if reason.startswith(prefix) else reason
    return body + "."


def _v2_verdict(choice: dict[str, Any], cell: dict[str, Any]) -> str:
    """A status sentence for one line: the verdict, or why there is none."""

    if choice["chosen_delay_s"] is None:
        return f"No delay could be chosen: {_status_text(choice['reason'])}"
    delay = choice["chosen_delay_s"]
    if cell["usable"] is None:
        return (
            f"No usable verdict for delay {delay} s: "
            f"{_status_text(cell['reason'])}"
        )
    if cell["usable"]:
        return f"delay {delay} s usable on REPORT months"
    return f"no usable delay: delay {delay} s is not above 0.5 on REPORT months"


def _v2_line(choice: dict[str, Any], cell: dict[str, Any]) -> str:
    """One bold verdict line; the ratio clause is shown only when a delay exists."""

    verdict = _v2_verdict(choice, cell)
    if choice["chosen_delay_s"] is None:
        return f"**{verdict}**"
    return (
        f"**{verdict}** at the 30 s horizon, REPORT months only: "
        f"ratio {_fmt(cell['ratio'])} {_fmt_interval(cell)}."
    )


def render_note_v2(artifact: dict[str, Any]) -> str:
    """Render the v2 note from the artifact alone; no number is typed by hand."""

    primary = artifact["report"]["primary"]
    secondary = artifact["report"]["secondary_maker"]
    primary_choice = artifact["choose"]["primary"]
    secondary_choice = artifact["choose"]["secondary_maker"]
    lines: list[str] = [
        "# Capture curve v2 — split-sample result (2026-12-11)",
        "",
        "> Generated by `scripts/copy_trade_capture.py --spec v2` from "
        "`var/factors/copy_trade_capture_curve_v2.json`; every number below is "
        "read from that artifact. Descriptive measurement of execution, not a "
        "profitability or tradeability claim. No order was placed, no venue "
        "credential was used and no fund moved.",
        "",
        "## Month split",
        "",
        "| month | position | role |",
        "|---|---|---|",
    ]
    for row in artifact["month_assignment"]:
        lines.append(f"| {row['month']} | {row['position']} | {row['role']} |")
    lines += [
        "",
        "Candidate delays evaluated on CHOOSE months (primary): "
        + (
            ", ".join(f"{d} s" for d in artifact["candidate_delays_s"])
            if artifact["candidate_delays_s"]
            else "none evaluable"
        )
        + " (d = 0 is the anchor and is excluded from the choice).",
    ]
    for item in artifact["not_evaluable_delays"]:
        lines.append(
            f"Registered but not evaluable: {item['delay_s']} s, because "
            f"{item['reason']}."
        )
    lines += [
        "",
        "## Primary line — cohort A, taker fills",
        "",
        "Chosen on CHOOSE months: "
        + (
            f"{primary_choice['chosen_delay_s']} s"
            if primary_choice["chosen_delay_s"] is not None
            else "not available"
        )
        + ".",
        "",
        _v2_line(primary_choice, primary),
        "",
        "## Secondary table — maker fills",
        "",
        f"> {secondary['note']}",
        "",
        _v2_line(secondary_choice, secondary),
        "",
        "## Limitations",
        "",
    ]
    lines += [f"- {item}" for item in artifact["limitations"]]
    lines += [
        "",
        "## Provenance",
        "",
        f"- pre-registration `{artifact['preregistration']['path']}` "
        f"sha256 `{artifact['preregistration']['sha256']}`",
        f"- panel `{artifact['inputs']['panel']['path']}` "
        f"sha256 `{artifact['inputs']['panel']['sha256']}` "
        f"({artifact['inputs']['panel']['rows']:,} rows)",
        f"- cohort membership `{artifact['inputs']['membership']['path']}` "
        f"sha256 `{artifact['inputs']['membership']['sha256']}`",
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
    spec: str = "v1",
) -> dict[str, Any]:
    if spec == "v2":
        return _build_artifact_v2(
            panel_path=panel_path,
            membership_path=membership_path,
            preregistration_path=preregistration_path,
        )
    if spec != "v1":
        raise ValueError("spec must be 'v1' or 'v2'")
    panel = load_panel(panel_path)
    memberships = cohort_windows.load_cohort_a_memberships(membership_path)
    cohort_a = cohort_windows.cohort_a_mask(panel, memberships)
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--spec",
        choices=("v1", "v2"),
        default="v1",
        help="v1: all-months choice (default). v2: even-position months choose, "
        "odd-position months report; d = 0 excluded from the choice.",
    )
    parser.add_argument("--panel", type=Path, default=DEFAULT_PANEL)
    parser.add_argument("--membership", type=Path, default=DEFAULT_MEMBERSHIP)
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--note", type=Path, default=None)
    args = parser.parse_args(argv)

    paths = SPEC_PATHS[args.spec]
    out_path = args.out if args.out is not None else paths["out"]
    note_path = args.note if args.note is not None else paths["note"]
    preregistration = paths["preregistration"]

    for path, label in (
        (args.panel, "panel"),
        (args.membership, "membership"),
        (preregistration, "preregistration"),
    ):
        if not path.is_file():
            return _fail(f"missing {label} input: {path}")

    try:
        artifact = build_artifact(
            panel_path=args.panel,
            membership_path=args.membership,
            preregistration_path=preregistration,
            spec=args.spec,
        )
    except (OSError, ValueError) as error:
        return _fail(f"cannot build artifact: {error}")

    payload = json.dumps(artifact, sort_keys=True, indent=2) + "\n"
    _write_atomic(out_path, payload)
    if args.spec == "v2":
        _write_atomic(note_path, render_note_v2(artifact))
        choice = artifact["choose"]["primary"]
        report = artifact["report"]["primary"]
        print(
            f"{LABEL}: spec=v2 cohort={report['cohort']} role={report['role']} "
            f"choose_delay={choice['chosen_delay_s']} "
            f"report_delay={report['delay_s']} ratio={report['ratio']} "
            f"ci=[{report['ci_lo']}, {report['ci_hi']}] "
            f"usable={report['usable']}"
        )
        print(f"{LABEL}: wrote {out_path} and {note_path}")
        return 0

    _write_atomic(note_path, render_note(artifact))
    primary = artifact["primary"]
    print(
        f"{LABEL}: cohort={primary['cohort']} role={primary['role']} "
        f"delay={primary['chosen_delay_s']} ratio={primary['ratio']} "
        f"ci=[{primary['ci_lo']}, {primary['ci_hi']}] "
        f"usable={primary['usable']}"
    )
    print(f"{LABEL}: wrote {out_path} and {note_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
