#!/usr/bin/env python3
"""Run the markout direction model and write its artifact.

Implements
``docs/COPY_TRADE_MARKOUT_DIRECTION_PREREGISTRATION_V3_2026-12-09.md``: among
cohort A taker fills, is the sign of the 30 s markout predictable from pre-fill
public state?  The runner reads the frozen panel and the cohort membership
read-only, fits the registered L2 logistic walk-forward, and writes a
deterministic artifact plus a note rendered from that artifact alone.

v3 removes ``m0_price`` (the markout's own anchor) from the features and makes
the decile statistic the median, with the top-decile test on a mean winsorised
using training-fold 1%/99% bounds.  v2's leaked AUC is carried as a documented
constant reference and is not recomputed.

Research only: no orders, no venue credentials, no fund movement.  The panel is
never written to.  A result says the sign is predictable in rank, not that
acting on it is profitable; no cost is modelled.

Usage:
    uv run python scripts/copy_trade_direction.py
    uv run python scripts/copy_trade_direction.py --panel … --membership … \
        --out … --note …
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
from backend.data.copy_trade import direction

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PANEL = Path(config.VAR_DIR) / "research" / "copy_trade_panel.parquet"
DEFAULT_MEMBERSHIP = Path(config.FACTORS_DIR) / "walkforward_consistency.json"
DEFAULT_OUT = Path(config.FACTORS_DIR) / "copy_trade_direction.json"
DEFAULT_NOTE = Path(config.FACTORS_DIR) / "copy_trade_direction_note.md"
PREREGISTRATION = (
    ROOT / "docs" / "COPY_TRADE_MARKOUT_DIRECTION_PREREGISTRATION_V3_2026-12-09.md"
)

SCHEMA = "copy_trade_direction_v1"
LABEL = "copy_trade_direction"

PANEL_COLUMNS: tuple[str, ...] = direction.PANEL_COLUMNS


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
    resolved = path.resolve()
    for base in (ROOT, Path(config.VAR_DIR).resolve().parent):
        try:
            return str(resolved.relative_to(base))
        except ValueError:
            continue
    return str(path)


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


def load_panel(path: Path) -> pl.DataFrame:
    return pl.read_parquet(path, columns=list(PANEL_COLUMNS))


# ---------------------------------------------------------------------------
# Artifact
# ---------------------------------------------------------------------------


def build_artifact(
    *,
    panel_path: Path,
    membership_path: Path,
    preregistration_path: Path,
) -> dict[str, Any]:
    panel = load_panel(panel_path)
    cohort_a = load_cohort_wallets(membership_path)
    dataset = direction.build_dataset(panel, cohort_wallets=cohort_a)
    if dataset.height == 0:
        raise ValueError("no cohort A taker fill has a determinate 30 s markout")

    cohort_taker = (
        panel.select(
            pl.col("wallet").cast(pl.String).str.to_lowercase().alias("wallet"),
            pl.col("role").cast(pl.String),
        )
        .filter(
            pl.col("wallet").is_in(sorted(cohort_a))
            & (pl.col("role") == "taker")
        )
        .height
    )
    scored = dataset.filter(pl.col("markout_bp_30s").is_not_null()).height

    summary = direction.walk_forward_direction(dataset)
    verdict = direction.verdict(summary)

    positives = int(dataset.filter(pl.col("label") == 1).height)
    negatives = int(dataset.filter(pl.col("label") == 0).height)

    limitations = [
        "v1 required `price_delta_60s`, `spread_proxy` and "
        "`maker_share_token_30m`; the panel has none of them and v2 (kept by "
        "v3) drops them with no proxy. Momentum and liquidity "
        "context are therefore absent, which weakens the model rather than "
        "biasing the split.",
        "The flow features are that wallet's own signed BUY notional, not the "
        "token-level cohort flow the v1 wording implied; the per-wallet "
        "definition is what a copier can observe about the wallet it follows.",
        "`m0_price` was in v2's feature set although it is the markout's own "
        "anchor, observed at the start of the 30 s window; v3 removes it, so "
        "this estimate is not inflated by the outcome. v2's pooled AUC is "
        "recorded as a leaked reference and is not recomputed.",
        "Deciles are summarised by their median markout, the v3 headline, "
        "because the per-row markout is strongly fat-tailed; the mean stays in "
        "the table for compatibility but the acceptance uses the median.",
        "Markout is winsorised at the 1st/99th percentile with bounds fitted on "
        "each fold's training months and applied unchanged to its test month; "
        "the per-month bounds are in `summary.winsor_bounds`. A test value is "
        "clipped by the training bounds, never by its own month's quantiles.",
        "Out-of-sample results are the model's own walk-forward folds; cohort "
        "A was selected with hindsight over the same tape, so the wallet set "
        "is not an out-of-sample population even though the monthly split is.",
        "The tape is whole-second and the panel's marks are sampled at fixed "
        "horizons, so the 30 s markout is a fixed-horizon mid-price move, not "
        "an executable fill.",
        "No fee, spread, slippage or impact is modelled. A directional verdict "
        "says the sign is predictable in rank, not that acting on it pays.",
        "Null features are set to the training fold's median and then "
        "standardised with training-fold statistics only; the test fold's "
        "labels are never read. A null is never replaced by a fabricated zero.",
        "The league encoding keeps the eight most frequent training-fold "
        "leagues plus `other`; a league unseen in training maps to `other`, "
        "and the encoding never sees the test fold.",
        "The model is a single fixed L2 logistic (C = 1.0, 200 iterations, "
        "deterministic zero start); no feature selection, hyper-parameter "
        "search, second model or threshold search was run.",
        "The top-decile interval is a 5% stationary block bootstrap over the "
        "top decile's winsorised markout values in pooled chronological order "
        "(geometric blocks, mean length 20, 2,000 resamples, seed 20261209).",
    ]

    return {
        "schema": SCHEMA,
        "registration": direction.REGISTRATION,
        "v2_reference": {"auc": direction.V2_REFERENCE_AUC},
        "preregistration": {
            "path": _relative(preregistration_path),
            "sha256": _sha256_file(preregistration_path),
        },
        "panel": {
            "path": _relative(panel_path),
            "sha256_16": _sha256_file(panel_path)[:16],
        },
        "dataset": {
            "rows": int(dataset.height),
            "cohort_taker": int(cohort_taker),
            "scored": int(scored),
            "positives": positives,
            "negatives": negatives,
            "months": sorted(
                str(value) for value in dataset["month"].unique().to_list()
            ),
            "features": list(direction.FEATURES),
            "removed_features": ["m0_price"],
            "dropped_features": [
                "price_delta_60s",
                "spread_proxy",
                "maker_share_token_30m",
            ],
        },
        "summary": summary,
        "verdict": verdict,
        "limitations": limitations,
    }


# ---------------------------------------------------------------------------
# Note
# ---------------------------------------------------------------------------


def _fmt(value: Any, digits: int = 3) -> str:
    if value is None:
        return "not available"
    return f"{float(value):,.{digits}f}"


def render_note(artifact: dict[str, Any]) -> str:
    """Render the note from the artifact alone; no number is typed by hand."""

    summary = artifact["summary"]
    dataset = artifact["dataset"]
    interval = summary["top_decile_ci"]
    lines: list[str] = [
        "# Markout direction model — result (2026-12-09)",
        "",
        "> Generated by `scripts/copy_trade_direction.py` from "
        "`var/factors/copy_trade_direction.json`; every number below is read "
        "from that artifact. Rank evidence only: nothing here says a strategy "
        "is profitable. No order was placed and no fund moved.",
        "",
        "## Question",
        "",
        "Among cohort A taker fills, can the sign of the 30 s markout "
        "(> +1 bp versus < −1 bp) be predicted from pre-fill public state?",
        "",
        "## Verdict",
        "",
        f"**{artifact['verdict'].replace('_', ' ')}** — pooled out-of-fold "
        f"AUC {_fmt(summary['pooled_auc'])}, median Spearman "
        f"{_fmt(summary['spearman_median'])}, top-decile winsorised mean "
        f"{_fmt(summary['top_decile_winsor_mean_bp'])} bp with 95% interval "
        f"[{_fmt(interval[0])}, {_fmt(interval[1])}] against an overall "
        f"winsorised mean of {_fmt(summary['overall_winsor_mean_bp'])} bp; the "
        f"top decile's raw median is "
        f"{_fmt(summary['top_decile_median_bp'])} bp over "
        f"{summary['n']:,} scored rows.",
        "",
        f"v2's leaked reference (not recomputed): AUC "
        f"{_fmt(artifact['v2_reference']['auc'])}.",
        "",
        "## Dataset",
        "",
        f"- cohort A taker fills {dataset['cohort_taker']:,}; determinate "
        f"30 s markout {dataset['rows']:,}; scored {dataset['scored']:,}",
        f"- positives {dataset['positives']:,}; negatives "
        f"{dataset['negatives']:,}; months {len(dataset['months'])}",
        f"- features: "
        f"{', '.join('`' + name + '`' for name in dataset['features'])}",
        f"- removed in v3: "
        f"{', '.join('`' + name + '`' for name in dataset['removed_features'])}",
        f"- dropped from v1 with no replacement: "
        f"{', '.join('`' + name + '`' for name in dataset['dropped_features'])}",
        "",
        "## Monthly walk-forward",
        "",
        "| month | AUC | n | positives |",
        "|---|---|---|---|",
    ]
    for cell in summary["monthly"]:
        lines.append(
            f"| {cell['month']} | {_fmt(cell['auc'])} | "
            f"{cell['n']:,} | {cell['positives']:,} |"
        )
    lines += [
        "",
        "## Deciles (lowest score first)",
        "",
        "| decile | n | median (bp) | mean (bp) | hit rate | score lo | score hi |",
        "|---|---|---|---|---|---|---|",
    ]
    for cell in summary["deciles"]:
        lines.append(
            f"| {cell['decile']} | {cell['n']:,} | "
            f"{_fmt(cell['median_markout_bp'])} | "
            f"{_fmt(cell['mean_markout_bp'])} | {_fmt(cell['hit_rate'])} | "
            f"{_fmt(cell['score_lo'])} | {_fmt(cell['score_hi'])} |"
        )
    lines += [
        "",
        "## Winsorisation (training-fold bounds, applied to the test month)",
        "",
        "| test month | lower (bp) | upper (bp) |",
        "|---|---|---|",
    ]
    for cell in summary["winsor_bounds"]:
        lines.append(
            f"| {cell['month']} | {_fmt(cell['lower_bp'])} | "
            f"{_fmt(cell['upper_bp'])} |"
        )
    lines += [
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

    for path, name in (
        (args.panel, "panel"),
        (args.membership, "membership"),
        (PREREGISTRATION, "preregistration"),
    ):
        if not path.is_file():
            return _fail(f"missing {name} input: {path}")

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

    summary = artifact["summary"]
    print(
        f"{LABEL}: verdict={artifact['verdict']} "
        f"auc={summary['pooled_auc']} "
        f"spearman_median={summary['spearman_median']} "
        f"top_winsor={summary['top_decile_winsor_mean_bp']} "
        f"overall_winsor={summary['overall_winsor_mean_bp']} "
        f"months={len(summary['monthly'])} n={summary['n']}"
    )
    print(f"{LABEL}: wrote {args.out} and {args.note}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
