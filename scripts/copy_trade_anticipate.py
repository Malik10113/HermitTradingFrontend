#!/usr/bin/env python3
"""Run the anticipation model and write its artifact.

Runs the anticipation model: is a cohort A taker fill predictable from public
state strictly before the prediction instant?  The runner reads the frozen event
panel and the tape's print series read-only, samples the case-control buckets,
runs the monthly walk-forward and writes a deterministic artifact whose
case-control probabilities are **not** calibrated and imply no profitability.

Which pre-registration governs a run is decided by :data:`REGISTRY` and
:data:`REGISTRY_V5`, the pinned set of registrations (V2 2026-12-10, V3
2026-12-11, V4 2026-12-13, V5 2026-12-13).  Each entry pins the file's sha256
and carries its schema, positives floor and default ``--out``/``--note``.
``--prereg`` accepts only a registered file whose bytes match its pin, and
defaults to V5.  The thresholds come from the registry, not from a flag.  Each
artifact records the code commit (``code_sha``) and whether the working tree
was dirty (``code_dirty``); both are ``null`` when git is unavailable.

Research only: no orders, no venue credentials, no fund movement.  The panel
and tape are never written to; the artifact and its note are written atomically
and the note is rendered from the artifact alone.

Usage:
    uv run python scripts/copy_trade_anticipate.py
    uv run python scripts/copy_trade_anticipate.py --panel … --membership … \
        --events … [--prereg <V2|V3|V4|V5 registration>] [--out …] [--note …]
"""

from __future__ import annotations

import argparse
import json
import subprocess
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
    #: V5 only: negatives are drawn from their positive's realised phase window.
    phase_matched: bool = False
    #: V5 only: model features removed from the frozen list.
    drop_features: tuple[str, ...] = ()
    #: V5 only: wallets excluded from each test month in the secondary result.
    secondary_top_n: int = 0
    #: V5 only: keep a positive with fewer negatives than the target.
    allow_fewer_negatives: bool = False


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

#: The V5 registration (2026-12-13).  Kept apart from :data:`REGISTRY`, which
#: pins exactly the v2-v4 files, so v2-v4 behaviour and their tests are untouched.
#: Selected only by ``--prereg`` pointing at this file.
REGISTRY_V5: tuple[Registration, ...] = (
    Registration(
        path=ROOT / "docs" / "COPY_TRADE_ANTICIPATION_PREREGISTRATION_V5_2026-12-13.md",
        sha256="c964129f48d975c261dec784276c12d76f0de7f695d8abbf0a680d7f7d98ad77",
        schema="copy_trade_anticipation_v5",
        min_positives=200,
        default_out=Path(config.FACTORS_DIR) / "copy_trade_anticipation_v5.json",
        default_note=Path(config.FACTORS_DIR) / "copy_trade_anticipation_v5_note.md",
        phase_matched=True,
        drop_features=("phase_code", "time_to_kickoff_s"),
        secondary_top_n=3,
        allow_fewer_negatives=True,
    ),
)

#: The default registration: V5 (2026-12-13).  V2-V4 remain selectable with
#: ``--prereg`` and keep their own tests, which pin ``REGISTRY[-1]`` explicitly.
PREREGISTRATION = REGISTRY_V5[-1].path

#: Digits for every AUC shown in a note.  Three digits rounded 0.5497 to "0.550",
#: which reads as meeting the 0.55 month threshold; four keep it honest.
AUC_DIGITS = 4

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


def _git_stdout(*args: str) -> str | None:
    """Stdout of ``git <args>`` run in the repo root; ``None`` on any failure."""

    try:
        completed = subprocess.run(
            ["git", *args],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return completed.stdout


def code_provenance() -> dict[str, Any]:
    """The code commit and whether its working tree is dirty.

    Both are ``None`` when git cannot be run or fails; no value is invented.
    """

    sha = _git_stdout("rev-parse", "HEAD")
    status = _git_stdout("status", "--porcelain")
    if sha is None or status is None or not sha.strip():
        return {"code_sha": None, "code_dirty": None}
    return {"code_sha": sha.strip(), "code_dirty": bool(status.strip())}


def _registrations() -> tuple[Registration, ...]:
    """Every pinned registration: the v2-v4 tuple, then V5."""

    return (*REGISTRY, *REGISTRY_V5)


def registration_for(path: Path) -> Registration | None:
    """The registry entry for ``path``, matched by resolved location."""

    wanted = path.resolve()
    for entry in _registrations():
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
        allowed = ", ".join(_relative(item.path) for item in _registrations())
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
    if registration.phase_matched:
        return _build_artifact_v5(
            panel_path=panel_path,
            membership_path=membership_path,
            events_path=events_path,
            preregistration_path=preregistration_path,
            registration=registration,
        )
    cohort, prices = _cohort_and_prices(panel_path, membership_path, events_path)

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
        **code_provenance(),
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


def _cohort_and_prices(
    panel_path: Path, membership_path: Path, events_path: Path
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """The cohort A panel subset and its print series (shared by V4 and V5)."""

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
    return cohort, prices


def _fills_60s_nonzero_share(dataset: pl.DataFrame) -> dict[str, float | None]:
    """Share of rows whose 60 s cohort-fill count is non-zero, per class."""

    shares: dict[str, float | None] = {}
    for label_value, class_name in ((1, "positive"), (0, "negative")):
        values = (
            dataset.filter(pl.col("label") == label_value)
            .get_column("fills_60s")
            .drop_nulls()
        )
        shares[class_name] = (
            None if values.len() == 0 else float((values != 0).sum()) / values.len()
        )
    return shares


def _secondary_block(
    dataset: pl.DataFrame,
    *,
    min_positives: int,
    features: list[str],
    top_n: int,
) -> dict[str, Any] | None:
    """Walk-forward with the top wallets of each test month excluded from its test rows.

    Training is unchanged.  The excluded rows are those wallets' positives and
    the negatives paired with them (``pair_wallet``).  Not part of the verdict.
    """

    if top_n <= 0:
        return None
    excluded: dict[str, list[tuple[str, int]]] = {}

    def exclude(month: str, test: pl.DataFrame) -> pl.DataFrame:
        wallets = anticipate.top_positive_wallets(dataset, month, top_n)
        excluded[month] = wallets
        addresses = pl.Series([wallet for wallet, _ in wallets], dtype=pl.String)
        listed = pl.col("pair_wallet").is_in(addresses.implode()).fill_null(False)
        return test.filter(~listed)

    result = anticipate.walk_forward(
        dataset,
        min_positives=min_positives,
        features=features,
        test_filter=exclude,
    )
    return {
        "top_n": top_n,
        "rule": (
            f"per test month, the {top_n} wallets with the most positives in that "
            "month (ties: ascending address) are excluded from that month's test "
            "rows, with the negatives paired with their positives; training is "
            "unchanged; not part of the verdict"
        ),
        "monthly": [
            {
                "month": cell["month"],
                "excluded_wallets": [
                    {"wallet": wallet, "positives": count}
                    for wallet, count in excluded.get(cell["month"], [])
                ],
                "n": cell["n"],
                "positives": cell["positives"],
                "auc": cell["auc"],
            }
            for cell in result["monthly"]
        ],
        "pooled_auc": result["pooled_auc"],
        "pooled_n": result["pooled_n"],
    }


#: Limitations stated in every V5 artifact.  Items unchanged from V4 keep V4's text.
_V5_LIMITATIONS: tuple[str, ...] = (
    "Case-control sampling is not the population base rate: the reported "
    "probabilities and Brier skill describe the sampled set and are not "
    "calibrated probabilities. AUC and lift are the primary statistics.",
    "The tape is whole-second, so '5 s before' is one to five seconds before "
    "the fill, not a sub-second instant.",
    "A missing feature is set to the training fold's median before "
    "standardisation; every row is scored, the median is a training-fold "
    "statistic applied unchanged to the test fold, and no test-fold information "
    "is used. A null is never replaced by a fabricated zero.",
    "A positive result says the fill is predictable in rank, not that acting on "
    "it is profitable; the costed evaluation is a later, separately registered "
    "measurement. No fee, slippage or impact is modelled here.",
    "Only cohort A (the consistency memberships) is used. The cohort was selected "
    "with hindsight over the same tape, so the wallet set is not an out-of-sample "
    "population even though the monthly split is.",
    "Negatives are phase-matched (pre-registration V5): each negative is drawn from "
    "the realised lifecycle phase of its positive, on the same token, over the "
    "token's print span. A bucket within 60 s of any cohort fill, or inside its "
    "own 5 s prediction window, is dropped rather than replaced.",
    "Phase is used only to choose where negatives are drawn. It is not a model "
    "feature. Because the phase windows use realised kickoff and end times, the "
    "result is conditional on realised phase; it does not show that phase is known "
    "in advance.",
    "Positives are cohort taker fills with no other cohort fill on the token in the "
    "preceding 60 s (pre-registration v2 matching); fills inside a burst are out of "
    "scope.",
    "Phase and time-to-kickoff come from the observed ESPN lifecycle schedule only; "
    "a missing kickoff row yields phase unknown, never a nominal duration.",
    "The model is a fixed L2 logistic on the eight V5 features (phase_code and "
    "time_to_kickoff_s dropped); no feature selection, hyper-parameter search or "
    "second model was run.",
    "The secondary result excludes the top wallets per test month from the test "
    "rows only; it does not enter the verdict.",
)


def _build_artifact_v5(
    *,
    panel_path: Path,
    membership_path: Path,
    events_path: Path,
    preregistration_path: Path,
    registration: Registration,
) -> dict[str, Any]:
    """The V5 artifact: phase-matched negatives, reduced features, secondary block."""

    cohort, prices = _cohort_and_prices(panel_path, membership_path, events_path)
    features = [
        name for name in anticipate.FEATURES if name not in registration.drop_features
    ]
    dataset, sampling = anticipate.sample_buckets_phase_matched(
        cohort,
        prices,
        allow_fewer_negatives=registration.allow_fewer_negatives,
    )
    summary = anticipate.walk_forward(
        dataset,
        min_positives=registration.min_positives,
        features=features,
    )
    verdict = anticipate.verdict(summary)
    secondary = _secondary_block(
        dataset,
        min_positives=registration.min_positives,
        features=features,
        top_n=registration.secondary_top_n,
    )

    panel_sha256 = _sha256_file(panel_path)
    artifact: dict[str, Any] = {
        "schema": registration.schema,
        **code_provenance(),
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
            "positives": int(dataset.filter(pl.col("label") == 1).height),
            "negatives": int(dataset.filter(pl.col("label") == 0).height),
            **anticipate.positive_counts(cohort),
            "features": features,
        },
        "sampling": sampling,
        "diagnostics": {
            "fills_60s_nonzero_share": _fills_60s_nonzero_share(dataset),
        },
        "summary": summary,
        "verdict": verdict,
        "limitations": list(_V5_LIMITATIONS),
    }
    if secondary is not None:
        artifact["secondary_excluding_top3"] = secondary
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
        (entry.min_positives for entry in _registrations() if entry.schema == schema),
        None,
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


def _v5_sections(artifact: dict[str, Any]) -> list[str]:
    """The V5 note's disclosure and expected-consequence check.

    Empty for every other schema, so the v2-v4 notes are unchanged.
    """

    if artifact["schema"] != "copy_trade_anticipation_v5":
        return []
    expected = list(V4_EXPECTED_TEST_MONTHS)
    evaluated = [
        cell["month"]
        for cell in artifact["summary"]["monthly"]
        if cell["auc"] is not None
    ]
    missing = [month for month in expected if month not in evaluated]
    unexpected = [month for month in evaluated if month not in expected]
    if evaluated == expected:
        check = "**Match.** The evaluated test months are the expected test months."
    else:
        check = (
            "**Mismatch.** The run is not read as a v5 result until the difference "
            "is explained in this note. "
            f"Missing from the evaluated set: {', '.join(missing) or 'none'}. "
            f"Evaluated but not expected: {', '.join(unexpected) or 'none'}."
        )
    return [
        "## Disclosure",
        "",
        "v4 was not run as a registered study: its uniform negative sampling over the "
        "whole print span is superseded (see the findings record of 2026-12-13). "
        "Diagnostic probes of the v4 design are not registered results and are not "
        "cited here. v2 and v3 are superseded as in v4; neither is evidence for or "
        "against predictability. Phase is used only to choose where negatives are "
        "drawn, and it is not a model feature.",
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


def _v5_tables(artifact: dict[str, Any]) -> list[str]:
    """Negatives, phase counts and the secondary result (V5 only; else empty)."""

    secondary = artifact.get("secondary_excluding_top3")
    if secondary is None:
        return []
    sampling = artifact["sampling"]
    distribution = sampling["negatives_per_positive"]
    phases = sampling["phase_counts"]

    def _phase_line(label: str) -> str:
        parts = ", ".join(f"{name} {count:,}" for name, count in phases[label].items())
        return f"- phase counts, {label}s: {parts}"

    lines = [
        "## Negatives and phase",
        "",
        "- negatives per positive (number of positives): "
        + ", ".join(f"{key}: {distribution[key]:,}" for key in distribution),
        f"- positives kept {sampling['positives_kept']:,} of matched "
        f"{sampling['positives_matched']:,}; with zero negatives "
        f"{sampling['positives_with_zero_negatives']:,} (kept as positives and counted)",
        f"- draws {sampling['draws']:,}; without a phase window "
        f"{sampling['draws_without_phase_window']:,}; removed by the 60 s and 5 s "
        f"rules {sampling['draws_removed_by_exclusion']:,}; negatives kept "
        f"{sampling['negatives_kept']:,}",
        _phase_line("positive"),
        _phase_line("negative"),
        f"- phase mismatch between a negative and its positive: "
        f"{sampling['phase_mismatch_negatives']:,} (required to be 0)",
        "",
        "## Secondary: top wallets excluded from each test month",
        "",
        "Not part of the verdict. Excluded rows are the top wallets' positives and the "
        "negatives paired with them, removed from that month's test rows only.",
        "",
        "| month | excluded wallets (positives) | n | positives | AUC |",
        "|---|---|---|---|---|",
    ]
    for cell in secondary["monthly"]:
        wallets = ", ".join(
            f"`{item['wallet']}` ({item['positives']:,})"
            for item in cell["excluded_wallets"]
        ) or "none"
        lines.append(
            f"| {cell['month']} | {wallets} | {cell['n']:,} | "
            f"{cell['positives']:,} | {_fmt(cell['auc'], AUC_DIGITS)} |"
        )
    lines += [
        "",
        f"- secondary pooled AUC over the remaining test rows "
        f"{_fmt(secondary['pooled_auc'], AUC_DIGITS)} "
        f"over {secondary['pooled_n']:,} scored rows",
        "",
    ]
    return lines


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
        f"AUC {_fmt(summary['pooled_auc'], AUC_DIGITS)}, Brier skill "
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
        *_v5_sections(artifact),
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
            f"| {cell['month']} | {_fmt(cell['auc'], AUC_DIGITS)} | "
            f"{cell['n']:,} | {cell['positives']:,} |"
        )
    lines += [
        "",
        "## Calibration",
        "",
        f"- slope {_fmt(summary['calibration_slope'])}",
        f"- intercept {_fmt(summary['calibration_intercept'])}",
        "",
        *_v5_tables(artifact),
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
        help="a pinned registration: one of the REGISTRY or REGISTRY_V5 files (default: V5)",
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
