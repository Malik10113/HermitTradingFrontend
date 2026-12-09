#!/usr/bin/env python3
"""Wallet-level skill persistence: trailing markout deciles (v2, 300 s).

Implements ``docs/COPY_TRADE_WALLET_SKILL_PREREGISTRATION_V2_2026-12-09.md``.
Among cohort A taker fills with a non-null 300 s markout, each fill is scored by
its wallet's notional-weighted, ±5,000 bp-clipped markout over the prior 30
days; deciles of that score are compared on the current fill's markout.  The
headline statistic is the decile's winsorised mean (1%/99% within the decile),
with the hit rate among non-zero movers as the second check; medians are kept
for reference only.  The artifact records the decile table, the per-month
breakdown, the Spearman correlation between decile index and decile winsorised
mean, the seeded stationary block-bootstrap interval of the top-minus-bottom
winsorised-mean difference, and the zero share that decides whether the metric
is usable at all.  The note is rendered from the artifact alone.

Research only: the panel and membership are read-only; no orders, no venue
credentials, no fund movement.  Cohort A was selected with hindsight, so this
measures persistence *within* that cohort, not the ability to pick it in
advance.  A verdict of ``persistent`` is a statistical statement about this
frozen sample, not a profitability claim.

Usage:
    uv run python scripts/copy_trade_wallet_skill.py
    uv run python scripts/copy_trade_wallet_skill.py --panel … --membership … \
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
from backend.data.copy_trade import wallet_skill

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PANEL = Path(config.VAR_DIR) / "research" / "copy_trade_panel.parquet"
DEFAULT_MEMBERSHIP = Path(config.FACTORS_DIR) / "walkforward_consistency.json"
DEFAULT_OUT = Path(config.FACTORS_DIR) / "copy_trade_wallet_skill.json"
DEFAULT_NOTE = Path(config.FACTORS_DIR) / "copy_trade_wallet_skill_note.md"
PREREGISTRATION = (
    ROOT
    / "docs"
    / "COPY_TRADE_WALLET_SKILL_PREREGISTRATION_V2_2026-12-09.md"
)

SCHEMA = "copy_trade_wallet_skill_v2"
LABEL = "copy_trade_wallet_skill"

PANEL_COLUMNS: tuple[str, ...] = (
    "wallet",
    "token_id",
    "timestamp",
    "role",
    "cost_usd",
    "markout_bp_300s",
)

LIMITATIONS: tuple[str, ...] = (
    "Cohort A was selected with hindsight; this measures persistence within the "
    "cohort, not the ability to select it in advance.",
    "A score needs 30 days of the wallet's own prior taker fills, so the first "
    "30 days of each wallet's history are unscoreable by construction.",
    "Decile assignment uses the full sample distribution of the trailing score; "
    "it describes this frozen panel and is not a walk-forward selection rule.",
    "The Spearman statistic is computed over ten decile winsorised means, so it "
    "has low power; the bootstrap interval and the mover hit-rate check are "
    "reported alongside it.",
    "The winsorised mean clips each decile at its own 1%/99% quantiles, so a "
    "single extreme fill cannot carry a cell; it is noisier than a median and "
    "is paired with the mover hit rate rather than used alone.",
    "Markouts are clipped to ±5,000 bp before averaging; the clip is fixed in "
    "the pre-registration, not tuned.",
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
    resolved = path.resolve()
    for base in (ROOT, Path(config.VAR_DIR).resolve().parent):
        try:
            return str(resolved.relative_to(base))
        except ValueError:
            continue
    return str(path)


def load_cohort_wallets(path: Path) -> set[str]:
    """Every wallet in any variant and month of the memberships block."""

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


def build_universe(panel: pl.DataFrame, wallets: set[str]) -> pl.DataFrame:
    """Cohort A taker fills with a 300 s markout, sorted causally."""

    frame = panel.with_columns(pl.col("wallet").cast(pl.String).str.to_lowercase())
    return (
        frame.filter(
            pl.col("wallet").is_in(sorted(wallets))
            & (pl.col("role") == "taker")
            & pl.col("markout_bp_300s").is_not_null()
            & pl.col("timestamp").is_not_null()
            & pl.col("cost_usd").is_not_null()
        )
        .select(list(PANEL_COLUMNS))
        .sort(["wallet", "timestamp"])
    )


# ---------------------------------------------------------------------------
# Statistics
# ---------------------------------------------------------------------------


def _spearman(deciles: list[dict[str, Any]]) -> float | None:
    """Spearman(decile index, decile winsorised mean) — the v2 statistic."""

    from backend.data.copy_trade.wallet_skill import _spearman as spearman

    if len(deciles) < 2:
        return None
    return spearman(
        [float(cell["decile"]) for cell in deciles],
        [float(cell["winsorised_mean_markout_bp"]) for cell in deciles],
    )


def _top_minus_bottom(
    scored: pl.DataFrame, deciles: list[dict[str, Any]]
) -> dict[str, Any]:
    from backend.data.copy_trade.wallet_skill import (
        MARKOUT_COLUMN,
        _winsorised_mean,
        top_minus_bottom_interval,
    )

    empty: dict[str, Any] = {
        "winsorised_mean_bp": None,
        "median_bp": None,
        "ci": None,
    }
    if len(deciles) < 2:
        return empty
    frame = scored.filter(pl.col("trailing_score").is_not_null()).sort(
        ["trailing_score", "wallet", "timestamp"]
    )
    n = frame.height
    bottom_end = n // len(deciles)
    top_start = (len(deciles) - 1) * n // len(deciles)
    if bottom_end <= 0 or top_start >= n:
        return empty
    # Chronological order within each side, matching the bootstrap convention.
    bottom = frame.head(bottom_end).sort(["timestamp", "wallet"])
    top = frame.slice(top_start, n - top_start).sort(["timestamp", "wallet"])
    bottom_marks = bottom[MARKOUT_COLUMN].cast(pl.Float64).to_list()
    top_marks = top[MARKOUT_COLUMN].cast(pl.Float64).to_list()
    winsorised = _winsorised_mean(top_marks) - _winsorised_mean(bottom_marks)
    median = float(top[MARKOUT_COLUMN].cast(pl.Float64).median()) - float(
        bottom[MARKOUT_COLUMN].cast(pl.Float64).median()
    )
    interval = top_minus_bottom_interval(bottom_marks, top_marks)
    return {
        "winsorised_mean_bp": float(round(winsorised, 6)),
        "median_bp": float(round(median, 6)),
        "ci": None
        if interval is None
        else [float(round(interval[0], 6)), float(round(interval[1], 6))],
    }


def build_artifact(
    *, panel_path: Path, membership_path: Path, preregistration_path: Path
) -> dict[str, Any]:
    wallets = load_cohort_wallets(membership_path)
    panel = load_panel(panel_path)
    universe = build_universe(panel, wallets)
    scored = wallet_skill.trailing_score(universe)
    deciles = wallet_skill.decile_table(scored)
    scoreable = scored.filter(pl.col("trailing_score").is_not_null())

    if universe.height:
        zero_share = float((universe["markout_bp_300s"] == 0.0).mean())
    else:
        zero_share = None

    spearman = _spearman(deciles)
    difference = _top_minus_bottom(scored, deciles)
    summary: dict[str, Any] = {
        "zero_share": None if zero_share is None else float(round(zero_share, 6)),
        "spearman": None if spearman is None else float(round(spearman, 6)),
        "top_minus_bottom": difference,
        "hit_rate_movers": [cell["hit_rate_movers"] for cell in deciles],
    }

    monthly: list[dict[str, Any]] = []
    if scoreable.height:
        tagged = scoreable.with_columns(
            pl.from_epoch("timestamp", time_unit="s")
            .dt.strftime("%Y-%m")
            .alias("month")
        )
        for month in sorted(tagged["month"].unique().to_list()):
            block = tagged.filter(pl.col("month") == month)
            cells = wallet_skill.decile_table(block)
            month_spearman = _spearman(cells)
            month_difference = _top_minus_bottom(block, cells)
            monthly.append(
                {
                    "month": month,
                    "scoreable_fills": int(block.height),
                    "spearman": None
                    if month_spearman is None
                    else float(round(month_spearman, 6)),
                    "top_minus_bottom": month_difference,
                }
            )

    limitations = list(LIMITATIONS)
    if zero_share is not None and zero_share >= 0.5:
        limitations.insert(
            0,
            f"{zero_share:.1%} of universe fills have a 300 s markout of exactly "
            "zero, so the reference decile median is flat at zero across cells "
            "and the median Spearman can be undefined; the winsorised mean and "
            "the mover hit rate are the v2 statistic.",
        )

    artifact: dict[str, Any] = {
        "schema": SCHEMA,
        "registration": "v2",
        "preregistration": {
            "path": _relative(preregistration_path),
            "sha256": _sha256_file(preregistration_path),
        },
        "panel": {
            "path": _relative(panel_path),
            "sha256_16": _sha256_file(panel_path)[:16],
            "rows": int(panel.height),
        },
        "universe": {
            "wallets": int(universe["wallet"].n_unique()),
            "fills": int(universe.height),
            "scoreable_fills": int(scoreable.height),
        },
        "zero_share": summary["zero_share"],
        "deciles": deciles,
        "monthly": monthly,
        "spearman": summary["spearman"],
        "hit_rate_movers": summary["hit_rate_movers"],
        "top_minus_bottom": summary["top_minus_bottom"],
        "verdict": wallet_skill.verdict(summary),
        "limitations": limitations,
    }
    return artifact


# ---------------------------------------------------------------------------
# Note
# ---------------------------------------------------------------------------


def _fmt(value: Any) -> str:
    if value is None:
        return "not available"
    if isinstance(value, float):
        return f"{value:,.2f}"
    return str(value)


def _fmt_ci(value: Any) -> str:
    if value is None:
        return "not available"
    return "[" + ", ".join(_fmt(float(item)) for item in value) + "]"


def render_note(artifact: dict[str, Any]) -> str:
    universe = artifact["universe"]
    zero_share = artifact.get("zero_share")
    zero_text = "not available" if zero_share is None else f"{zero_share:.1%}"
    lines = [
        "# Wallet-level markout persistence — results (v2, 300 s)",
        "",
        "> Generated from the artifact. All numbers come from "
        "`var/factors/copy_trade_wallet_skill.json`; nothing here is a "
        "profitability claim.",
        "",
        f"- verdict: **{artifact['verdict']}**",
        f"- Spearman(decile index, decile winsorised mean): "
        f"{_fmt(artifact['spearman'])}",
        "- top-minus-bottom winsorised mean 300 s markout: "
        f"{_fmt(artifact['top_minus_bottom']['winsorised_mean_bp'])} bp, 5% "
        f"stationary block-bootstrap interval "
        f"{_fmt_ci(artifact['top_minus_bottom']['ci'])}",
        f"- share of cohort 300 s markouts exactly zero: {zero_text}",
        f"- cohort A taker fills: {universe['fills']:,} "
        f"({universe['scoreable_fills']:,} scoreable, "
        f"{universe['wallets']:,} wallets)",
        "",
        "## Decile table (lowest score first)",
        "",
        "| decile | n | winsorised mean bp | median bp | hit rate movers | score lo | score hi |",
        "|---|---|---|---|---|---|---|",
    ]
    for cell in artifact["deciles"]:
        lines.append(
            f"| {cell['decile']} | {cell['n']} | "
            f"{_fmt(cell['winsorised_mean_markout_bp'])} | "
            f"{_fmt(cell['median_markout_bp'])} | "
            f"{_fmt(cell['hit_rate_movers'])} | {_fmt(cell['score_lo'])} | "
            f"{_fmt(cell['score_hi'])} |"
        )
    lines += [
        "",
        "## Per-month breakdown",
        "",
        "| month | scoreable fills | Spearman | top-minus-bottom winsorised mean bp | 95% CI |",
        "|---|---|---|---|---|",
    ]
    for cell in artifact["monthly"]:
        lines.append(
            f"| {cell['month']} | {cell['scoreable_fills']} | "
            f"{_fmt(cell['spearman'])} | "
            f"{_fmt(cell['top_minus_bottom']['winsorised_mean_bp'])} | "
            f"{_fmt_ci(cell['top_minus_bottom']['ci'])} |"
        )
    lines += ["", "## Limits", ""]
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
    note_path = args.note
    if note_path is not None:
        _write_atomic(note_path, render_note(artifact))

    print(
        f"{LABEL}: verdict={artifact['verdict']} "
        f"spearman={artifact['spearman']} "
        f"top_minus_bottom={artifact['top_minus_bottom']['winsorised_mean_bp']} "
        f"ci={artifact['top_minus_bottom']['ci']} "
        f"zero_share={artifact['zero_share']} "
        f"scoreable={artifact['universe']['scoreable_fills']}"
    )
    print(f"{LABEL}: wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
