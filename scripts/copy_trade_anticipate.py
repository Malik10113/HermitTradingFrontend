#!/usr/bin/env python3
"""Run the anticipation model and write its artifact.

Runs the anticipation model: is a cohort A taker fill predictable from public
state strictly before the prediction instant?  The runner reads the frozen event
panel and the tape's print series read-only, samples the case-control buckets,
runs the monthly walk-forward and writes a deterministic artifact whose
case-control probabilities are **not** calibrated and imply no profitability.

Which pre-registration governs a run is decided by :data:`REGISTRY`, the pinned
set of registrations (V2 2026-12-10, V3 2026-12-11, V4 2026-12-13).  Each entry
pins the file's sha256 and carries its schema, positives floor and default
``--out``/``--note``.  ``--prereg`` accepts only a registered file whose bytes
match its pin, and defaults to V4.  The thresholds come from the registry, not
from a flag.

Research only: no orders, no venue credentials, no fund movement.  The panel
and tape are never written to; the artifact and its note are written atomically
and the note is rendered from the artifact alone.

Usage:
    uv run python scripts/copy_trade_anticipate.py
    uv run python scripts/copy_trade_anticipate.py --panel … --membership … \
        --events … [--prereg <V2|V3|V4 registration>] [--out …] [--note …]
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import config
from backend.data.copy_trade import anticipate, cohort_windows
from backend.data.copy_trade.research.fmt import fmt_number as _fmt
from backend.data.copy_trade.research.io import (
    atomic_write_text as _write_atomic,
    relative_path as _relative,
    sha256_file as _sha256_file,
)

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PANEL = Path(config.VAR_DIR) / "research" / "copy_trade_panel.parquet"
DEFAULT_MEMBERSHIP = Path(config.FACTORS_DIR) / "walkforward_consistency.json"
DEFAULT_EVENTS = Path(config.FACTORS_DIR) / "trader_tape_events.parquet"
LABEL = "copy_trade_anticipation"


@dataclass(frozen=True)
class Registration:
    """One pinned pre-registration and everything a run takes from it."""

    path: Path
    sha256: str
    schema: str
    min_positives: int
    default_out: Path
    default_note: Path


#: The only registrations a run may cite.  ``sha256`` is the digest of the
#: file's bytes as committed (git-independent); an edited registration no longer
#: matches its pin and is refused.
REGISTRY: tuple[Registration, ...] = (
    Registration(
        path=ROOT / "docs" / "COPY_TRADE_ANTICIPATION_PREREGISTRATION_V2_2026-12-10.md",
        sha256="56a3ac1ef57b5e742ca1215253ed53776ac2cc8e31cb73dac70e46d9ab939f2d",
        schema="copy_trade_anticipation_v2",
        min_positives=2_000,
        default_out=Path(config.FACTORS_DIR) / "copy_trade_anticipation.json",
        default_note=Path(config.FACTORS_DIR) / "copy_trade_anticipation_note.md",
    ),
    Registration(
        path=ROOT / "docs" / "COPY_TRADE_ANTICIPATION_PREREGISTRATION_V3_2026-12-11.md",
        sha256="d9e746d43904f2495ee59c35af6c150ed6da8a45accd720e28abab452aee43b6",
        schema="copy_trade_anticipation_v3",
        min_positives=2_000,
        default_out=Path(config.FACTORS_DIR) / "copy_trade_anticipation_v3.json",
        default_note=Path(config.FACTORS_DIR) / "copy_trade_anticipation_v3_note.md",
    ),
    Registration(
        path=ROOT / "docs" / "COPY_TRADE_ANTICIPATION_PREREGISTRATION_V4_2026-12-13.md",
        sha256="ecc3f3d2a7e6dababcbd2906466f685eb648df8ace479dc623da3378910a838b",
        schema="copy_trade_anticipation_v4",
        min_positives=200,
        default_out=Path(config.FACTORS_DIR) / "copy_trade_anticipation_v4.json",
        default_note=Path(config.FACTORS_DIR) / "copy_trade_anticipation_v4_note.md",
    ),
)

#: The default registration: V4.
PREREGISTRATION = REGISTRY[-1].path

PANEL_COLUMNS: tuple[str, ...] = (
    "wallet",
    "token_id",
    "condition_id",
    "token_symbol",
    "timestamp",
    "role",
    "cost_usd",
    "phase",
    "time_to_kickoff_s",
)


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------


def _fail(message: str) -> int:
    print(f"{LABEL}: {message}", file=sys.stderr)
    return 2


def registration_for(path: Path) -> Registration | None:
    """The registry entry for ``path``, matched by resolved location."""

    wanted = path.resolve()
    for entry in REGISTRY:
        if entry.path.resolve() == wanted:
            return entry
    return None


def resolve_registration(path: Path) -> Registration:
    """Return the pinned entry for ``path`` or raise ``ValueError``.

    A file that is not registered, or whose bytes no longer match its pin, is
    refused: the artifact must not cite a registration that did not govern it.
    """

    entry = registration_for(path)
    if entry is None:
        allowed = ", ".join(_relative(item.path) for item in REGISTRY)
        raise ValueError(
            f"{_relative(path)} is not a pinned preregistration; "
            f"--prereg must be one of: {allowed}"
        )
    actual = _sha256_file(path)
    if actual != entry.sha256:
        raise ValueError(
            f"preregistration {_relative(path)} sha256 {actual} does not match "
            f"the pinned sha256 {entry.sha256}; the file changed after it was pinned"
        )
    return entry


def load_panel(path: Path) -> pl.DataFrame:
    return pl.read_parquet(path, columns=list(PANEL_COLUMNS))


def build_prices(events_path: Path, mapping: pl.DataFrame) -> pl.DataFrame:
    """Print series and observed lifecycle schedule for the panel's tokens.

    ``token_id`` is taken from the panel's own ``(condition_id,
    token_symbol)`` mapping, so the price index joins the panel without a
    translation table.  Dates come from the tape's observed lifecycle columns;
    a missing kickoff stays null and yields ``phase = unknown`` downstream.
    """

    conditions = sorted(mapping["condition_id"].unique().to_list())
    prints = (
        pl.scan_parquet(events_path)
        .select(["condition_id", "token_symbol", "timestamp", "exec_price"])
        .filter(pl.col("condition_id").is_in(conditions))
        .join(mapping.lazy(), on=["condition_id", "token_symbol"], how="inner")
        .select(
            pl.col("token_id").cast(pl.Int64),
            pl.col("timestamp").cast(pl.Int64),
            pl.col("exec_price").cast(pl.Float64).alias("price"),
        )
        .unique(subset=["token_id", "timestamp", "price"], keep="first")
        .collect()
    )
    schedule = (
        pl.scan_parquet(events_path)
        .select(["condition_id", "actual_kickoff_utc", "actual_end_utc"])
        .filter(pl.col("condition_id").is_in(conditions))
        .unique()
        .collect()
        .join(mapping, on="condition_id", how="inner")
        .select(
            pl.col("token_id").cast(pl.Int64),
            pl.col("actual_kickoff_utc").dt.epoch("s").cast(pl.Int64).alias("kickoff_ts"),
            pl.col("actual_end_utc").dt.epoch("s").cast(pl.Int64).alias("end_ts"),
        )
        .group_by("token_id")
        .agg(pl.col("kickoff_ts").max(), pl.col("end_ts").max())
    )
    return prints.join(schedule, on="token_id", how="left").sort(
        ["token_id", "timestamp", "price"]
    )


# ---------------------------------------------------------------------------
# Artifact
# ---------------------------------------------------------------------------


def build_artifact(
    *,
    panel_path: Path,
    membership_path: Path,
    events_path: Path,
    preregistration_path: Path,
) -> dict[str, Any]:
    registration = resolve_registration(preregistration_path)
    panel = load_panel(panel_path)
    memberships = cohort_windows.load_cohort_a_memberships(membership_path)
    cohort = panel.filter(cohort_windows.cohort_a_mask(panel, memberships))
    if cohort.height == 0:
        raise ValueError("no cohort A wallet appears in the panel")

    mapping = (
        cohort.select(["condition_id", "token_symbol", "token_id"])
        .unique()
        .sort(["condition_id", "token_symbol"])
    )
    prices = build_prices(events_path, mapping)
    if prices.height == 0:
        raise ValueError("no print for any cohort token")

    dataset = anticipate.sample_buckets(cohort, prices)
    summary = anticipate.walk_forward(
        dataset, min_positives=registration.min_positives
    )
    verdict = anticipate.verdict(summary)

    positives = int(dataset.filter(pl.col("label") == 1).height)
    negatives = int(dataset.filter(pl.col("label") == 0).height)
    counts = anticipate.positive_counts(cohort)

    limitations = [
        "Case-control 1:4 sampling is not the population base rate: the "
        "reported probabilities and Brier skill describe the sampled set and "
        "are not calibrated probabilities. AUC and lift are the primary "
        "statistics.",
        "The tape is whole-second, so '5 s before' is one to five seconds "
        "before the fill, not a sub-second instant.",
        "A missing feature is set to the training fold's median before "
        "standardisation; every row is scored, the median is a training-fold "
        "statistic applied unchanged to the test fold, and no test-fold "
        "information is used. A null is never replaced by a fabricated zero.",
        "A positive result says the fill is predictable in rank, not that "
        "acting on it is profitable; the costed evaluation is a later, "
        "separately registered measurement. No fee, slippage or impact is "
        "modelled here.",
        "Only cohort A (the consistency memberships) is used. The cohort was "
        "selected with hindsight over the same tape, so the wallet set is not "
        "an out-of-sample population even though the monthly split is.",
        "Negatives are uniform buckets over each token's observed print span; "
        "a bucket within 60 s of any cohort fill, or inside its own 5 s "
        "prediction window, is dropped rather than replaced.",
        "Positives are cohort taker fills with no other cohort fill on the "
        "token in the preceding 60 s, matching the negatives' exclusion "
        "(pre-registration v2); fills inside a burst are out of scope.",
        "Phase and time-to-kickoff come from the observed ESPN lifecycle "
        "schedule only; a missing kickoff row yields phase unknown, never a "
        "nominal duration.",
        "The model is a fixed L2 logistic on the ten frozen features; no "
        "feature selection, hyper-parameter search or second model was run.",
    ]

    # Share of sampled rows whose 60 s cohort-fill count is non-zero, per class.
    # Null fills_60s is excluded from the denominator; an empty class is None.
    fills_60s_nonzero_share: dict[str, float | None] = {}
    for label_value, class_name in ((1, "positive"), (0, "negative")):
        values = (
            dataset.filter(pl.col("label") == label_value)
            .get_column("fills_60s")
            .drop_nulls()
        )
        fills_60s_nonzero_share[class_name] = (
            None if values.len() == 0 else float((values != 0).sum()) / values.len()
        )

    panel_sha256 = _sha256_file(panel_path)
    artifact: dict[str, Any] = {
        "schema": registration.schema,
        "preregistration": {
            "path": _relative(preregistration_path),
            "sha256": _sha256_file(preregistration_path),
        },
        "inputs": {
            "panel": {
                "path": _relative(panel_path),
                "sha256": f"sha256:{panel_sha256}",
            },
            "membership": {
                "path": _relative(membership_path),
                "sha256": f"sha256:{_sha256_file(membership_path)}",
            },
            "events": {
                "path": _relative(events_path),
                "sha256": f"sha256:{_sha256_file(events_path)}",
            },
        },
        "panel": {
            "path": _relative(panel_path),
            "sha256_16": panel_sha256[:16],
        },
        "dataset": {
            "positives": positives,
            "negatives": negatives,
            **counts,
            "features": list(anticipate.FEATURES),
        },
        "diagnostics": {
            "fills_60s_nonzero_share": fills_60s_nonzero_share,
        },
        "summary": summary,
        "verdict": verdict,
        "limitations": limitations,
    }
    # Present only when the label is not a predictability verdict; it states
    # the evaluated-month count that made it so.
    reason = anticipate.verdict_reason(summary)
    if reason is not None:
        artifact["verdict_reason"] = reason
    return artifact


# ---------------------------------------------------------------------------
# Note
# ---------------------------------------------------------------------------


#: Test months the v4 registration expects (its "Expected consequence" section).
V4_EXPECTED_TEST_MONTHS: tuple[str, ...] = (
    "2025-12",
    "2026-01",
    "2026-02",
    "2026-03",
    "2026-04",
    "2026-05",
)


def _registered_floor(schema: str) -> int | None:
    """The positives floor the registry pins for ``schema``; ``None`` if absent."""

    return next(
        (entry.min_positives for entry in REGISTRY if entry.schema == schema), None
    )


def _v4_sections(artifact: dict[str, Any]) -> list[str]:
    """The v4 note's disclosure and expected-consequence check.

    Empty for every other schema, so the v2 and v3 notes are unchanged.  The
    floor and the evaluated months come from the registry and the artifact.
    """

    if artifact["schema"] != REGISTRY[-1].schema:
        return []
    v3_floor = _registered_floor("copy_trade_anticipation_v3")
    expected = list(V4_EXPECTED_TEST_MONTHS)
    evaluated = [
        cell["month"]
        for cell in artifact["summary"]["monthly"]
        if cell["auc"] is not None
    ]
    missing = [month for month in expected if month not in evaluated]
    unexpected = [month for month in evaluated if month not in expected]
    if evaluated == expected:
        check = (
            "**Match.** The evaluated test months are the expected test months."
        )
    else:
        check = (
            "**Mismatch.** The run is not read as a v4 result until the difference "
            "is explained in this note. "
            f"Missing from the evaluated set: {', '.join(missing) or 'none'}. "
            f"Evaluated but not expected: {', '.join(unexpected) or 'none'}."
        )
    return [
        "## Disclosure",
        "",
        "The earlier measurements were not run on the pre-registered design. "
        "v2 (`copy_trade_anticipation.json`) is superseded and its verdict is not "
        "a result: commit `2572ac6` tagged Cohort A from the union of every "
        "variant and every month, which used future information, and replaced it "
        "with tagging inside each decision month's window. v3 is superseded: its "
        f"floor of {_fmt(v3_floor, 0)} positives per month was met by no test month, so "
        "its `not_predictable` verdict rests on zero test months and is vacuous. "
        "Neither earlier artifact is cited here as evidence for or against "
        "predictability.",
        "",
        "## Expected consequence",
        "",
        f"- expected test months (registration): {', '.join(expected)}",
        "- evaluated test months (artifact): "
        f"{', '.join(evaluated) if evaluated else 'none'}",
        "",
        check,
        "",
    ]


def render_note(artifact: dict[str, Any]) -> str:
    """Render the note from the artifact alone; no number is typed by hand."""

    summary = artifact["summary"]
    dataset = artifact["dataset"]
    monthly = summary["monthly"]
    lines: list[str] = [
        f"# Anticipation model — result (`{artifact['schema']}`)",
        "",
        "> Generated by `scripts/copy_trade_anticipate.py` from the artifact "
        "alone; every number below is read from that artifact. Rank evidence "
        "only: the case-control "
        "probabilities are not calibrated and nothing here says a strategy is "
        "profitable. No order was placed and no fund moved.",
        "",
        "## Question",
        "",
        "Can a cohort A taker fill be ranked above a same-token bucket with no "
        "cohort fill, using only public state strictly before the prediction "
        "instant (`fill_ts - 5 s`)?",
        "",
        "## Verdict",
        "",
        f"**{artifact['verdict'].replace('_', ' ')}** — pooled out-of-fold "
        f"AUC {_fmt(summary['pooled_auc'])}, Brier skill "
        f"{_fmt(summary['brier_skill'])}, top-decile lift "
        f"{_fmt(summary['top_decile_lift'])} over {summary['pooled_n']:,} "
        "scored rows.",
        "",
        *(
            [f"Verdict reason: {artifact['verdict_reason']}.", ""]
            if "verdict_reason" in artifact
            else []
        ),
        *_v4_sections(artifact),
        "## Dataset",
        "",
        f"- positives {dataset['positives']:,}; negatives "
        f"{dataset['negatives']:,}",
        f"- taker fills before matching {dataset['taker_fills']:,}; matched "
        f"positives {dataset['matched_positives']:,}; dropped by the 60 s "
        f"matching rule {dataset['dropped_by_matching']:,}",
        f"- features: {', '.join('`' + name + '`' for name in dataset['features'])}",
        "",
        "## Monthly walk-forward",
        "",
        "| month | AUC | n | positives |",
        "|---|---|---|---|",
    ]
    for cell in monthly:
        lines.append(
            f"| {cell['month']} | {_fmt(cell['auc'])} | "
            f"{cell['n']:,} | {cell['positives']:,} |"
        )
    lines += [
        "",
        "## Calibration",
        "",
        f"- slope {_fmt(summary['calibration_slope'])}",
        f"- intercept {_fmt(summary['calibration_intercept'])}",
        "",
        "## Limits",
        "",
    ]
    lines += [f"- {item}" for item in artifact["limitations"]]
    lines += [
        "",
        "## Provenance",
        "",
        f"- pre-registration `{artifact['preregistration']['path']}` "
        f"sha256 `{artifact['preregistration']['sha256']}`",
        f"- panel `{artifact['panel']['path']}` sha256[:16] "
        f"`{artifact['panel']['sha256_16']}`",
        "",
        f"Schema `{artifact['schema']}`.",
        "",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--panel", type=Path, default=DEFAULT_PANEL)
    parser.add_argument("--membership", type=Path, default=DEFAULT_MEMBERSHIP)
    parser.add_argument("--events", type=Path, default=DEFAULT_EVENTS)
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="artifact path (default: the registration's default_out)",
    )
    parser.add_argument(
        "--note",
        type=Path,
        default=None,
        help="note path (default: the registration's default_note)",
    )
    parser.add_argument(
        "--prereg",
        type=Path,
        default=PREREGISTRATION,
        help="a pinned registration: one of the REGISTRY files (default: V4)",
    )
    args = parser.parse_args(argv)

    for path, label in (
        (args.panel, "panel"),
        (args.membership, "membership"),
        (args.events, "events"),
        (args.prereg, "preregistration"),
    ):
        if not path.is_file():
            return _fail(f"missing {label} input: {path}")

    try:
        registration = resolve_registration(args.prereg)
    except ValueError as error:
        return _fail(str(error))
    out = args.out if args.out is not None else registration.default_out
    note = args.note if args.note is not None else registration.default_note

    try:
        artifact = build_artifact(
            panel_path=args.panel,
            membership_path=args.membership,
            events_path=args.events,
            preregistration_path=args.prereg,
        )
    except (OSError, ValueError) as error:
        return _fail(f"cannot build artifact: {error}")

    payload = json.dumps(artifact, sort_keys=True, indent=2) + "\n"
    _write_atomic(out, payload)
    _write_atomic(note, render_note(artifact))

    summary = artifact["summary"]
    print(
        f"{LABEL}: verdict={artifact['verdict']} "
        f"auc={summary['pooled_auc']} brier_skill={summary['brier_skill']} "
        f"months={len(summary['monthly'])} pooled_n={summary['pooled_n']}"
    )
    print(f"{LABEL}: wrote {out} and {note}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
