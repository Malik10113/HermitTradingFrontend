#!/usr/bin/env python3
"""Wallet-level skill persistence: trailing markout deciles.

Implements ``docs/COPY_TRADE_WALLET_SKILL_PREREGISTRATION_2026-12-09.md``.
Among cohort A taker fills with a non-null 30 s markout, each fill is scored by
its wallet's notional-weighted, ±5,000 bp-clipped markout over the prior 30
days; deciles of that score are compared on the current fill's markout.  The
artifact records the decile table, the per-month breakdown, the Spearman
correlation between decile index and decile median, and the seeded stationary
block-bootstrap interval of the top-minus-bottom median difference.  The note
is rendered from the artifact alone.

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
    ROOT / "docs" / "COPY_TRADE_WALLET_SKILL_PREREGISTRATION_2026-12-09.md"
)

SCHEMA = "copy_trade_wallet_skill_v1"
LABEL = "copy_trade_wallet_skill"

PANEL_COLUMNS: tuple[str, ...] = (
    "wallet",
    "token_id",
    "timestamp",
    "role",
    "cost_usd",
    "markout_bp_30s",
)

LIMITATIONS: tuple[str, ...] = (
    "Cohort A was selected with hindsight; this measures persistence within the "
    "cohort, not the ability to select it in advance.",
    "A score needs 30 days of the wallet's own prior taker fills, so the first "
    "30 days of each wallet's history are unscoreable by construction.",
    "Decile assignment uses the full sample distribution of the trailing score; "
    "it describes this frozen panel and is not a walk-forward selection rule.",
    "The Spearman statistic is computed over ten decile medians, so it has low "
    "power; the bootstrap interval is reported alongside it.",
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
    """Cohort A taker fills with a 30 s markout, sorted causally."""

    frame = panel.with_columns(pl.col("wallet").cast(pl.String).str.to_lowercase())
    return (
        frame.filter(
            pl.col("wallet").is_in(sorted(wallets))
            & (pl.col("role") == "taker")
            & pl.col("markout_bp_30s").is_not_null()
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
    from backend.data.copy_trade.wallet_skill import _spearman as spearman

    if len(deciles) < 2:
        return None
    return spearman(
        [float(cell["decile"]) for cell in deciles],
        [float(cell["median_markout_bp"]) for cell in deciles],
    )


def _top_minus_bottom(
    scored: pl.DataFrame, deciles: list[dict[str, Any]]
) -> tuple[float | None, list[float] | None]:
    from backend.data.copy_trade.wallet_skill import top_minus_bottom_interval

    if len(deciles) < 2:
        return None, None
    frame = scored.filter(pl.col("trailing_score").is_not_null()).sort(
        ["trailing_score", "wallet", "timestamp"]
    )
    n = frame.height
    bottom_end = n // len(deciles)
    top_start = (len(deciles) - 1) * n // len(deciles)
    # Chronological order within each side, matching the bootstrap convention.
    bottom = frame.head(bottom_end).sort(["timestamp", "wallet"])
    top = frame.slice(top_start, n - top_start).sort(["timestamp", "wallet"])
    difference = float(
        top["markout_bp_30s"].cast(pl.Float64).median()
        - bottom["markout_bp_30s"].cast(pl.Float64).median()
    )
    interval = top_minus_bottom_interval(
        bottom["markout_bp_30s"].cast(pl.Float64).to_list(),
        top["markout_bp_30s"].cast(pl.Float64).to_list(),
    )
    return difference, (None if interval is None else [interval[0], interval[1]])


def build_artifact(
    *, panel_path: Path, membership_path: Path, preregistration_path: Path
) -> dict[str, Any]:
    wallets = load_cohort_wallets(membership_path)
    panel = load_panel(panel_path)
    universe = build_universe(panel, wallets)
    scored = wallet_skill.trailing_score(universe)
    deciles = wallet_skill.decile_table(scored)
    scoreable = scored.filter(pl.col("trailing_score").is_not_null())

    spearman = _spearman(deciles)
    difference, interval = _top_minus_bottom(scored, deciles)
    summary = {
        "spearman": None if spearman is None else float(round(spearman, 6)),
        "top_minus_bottom": {
            "median_bp": None if difference is None else float(round(difference, 6)),
            "ci": None
            if interval is None
            else [float(round(interval[0], 6)), float(round(interval[1], 6))],
        },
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
            month_difference, month_interval = _top_minus_bottom(block, cells)
            monthly.append(
                {
                    "month": month,
                    "scoreable_fills": int(block.height),
                    "spearman": None
                    if month_spearman is None
                    else float(round(month_spearman, 6)),
                    "top_minus_bottom": {
                        "median_bp": None
                        if month_difference is None
                        else float(round(month_difference, 6)),
                        "ci": None
                        if month_interval is None
                        else [
                            float(round(month_interval[0], 6)),
                            float(round(month_interval[1], 6)),
                        ],
                    },
                }
            )

    limitations = list(LIMITATIONS)
    if universe.height:
        zero_share = float((universe["markout_bp_30s"] == 0.0).mean())
        if zero_share >= 0.5:
            limitations.insert(
                0,
                f"{zero_share:.1%} of universe fills have a markout of exactly "
                "zero, so the decile median is flat at zero across cells and the "
                "Spearman statistic can be undefined.",
            )

    artifact: dict[str, Any] = {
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
        "universe": {
            "wallets": int(universe["wallet"].n_unique()),
            "fills": int(universe.height),
            "scoreable_fills": int(scoreable.height),
        },
        "deciles": deciles,
        "monthly": monthly,
        "spearman": summary["spearman"],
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
    lines = [
        "# Wallet-level markout persistence — results",
        "",
        "> Generated from the artifact. All numbers come from "
        "`var/factors/copy_trade_wallet_skill.json`; nothing here is a "
        "profitability claim.",
        "",
        f"- verdict: **{artifact['verdict']}**",
        f"- Spearman(decile index, decile median): {_fmt(artifact['spearman'])}",
        "- top-minus-bottom median 30 s markout: "
        f"{_fmt(artifact['top_minus_bottom']['median_bp'])} bp, 5% stationary "
        f"block-bootstrap interval {_fmt_ci(artifact['top_minus_bottom']['ci'])}",
        f"- cohort A taker fills: {universe['fills']:,} "
        f"({universe['scoreable_fills']:,} scoreable, "
        f"{universe['wallets']:,} wallets)",
        "",
        "## Decile table (lowest score first)",
        "",
        "| decile | n | median bp | winsorised mean bp | hit rate | score lo | score hi |",
        "|---|---|---|---|---|---|---|",
    ]
    for cell in artifact["deciles"]:
        lines.append(
            f"| {cell['decile']} | {cell['n']} | "
            f"{_fmt(cell['median_markout_bp'])} | "
            f"{_fmt(cell['winsorised_mean_markout_bp'])} | "
            f"{_fmt(cell['hit_rate'])} | {_fmt(cell['score_lo'])} | "
            f"{_fmt(cell['score_hi'])} |"
        )
    lines += [
        "",
        "## Per-month breakdown",
        "",
        "| month | scoreable fills | Spearman | top-minus-bottom bp | 95% CI |",
        "|---|---|---|---|---|",
    ]
    for cell in artifact["monthly"]:
        lines.append(
            f"| {cell['month']} | {cell['scoreable_fills']} | "
            f"{_fmt(cell['spearman'])} | "
            f"{_fmt(cell['top_minus_bottom']['median_bp'])} | "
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
        f"top_minus_bottom={artifact['top_minus_bottom']['median_bp']} "
        f"ci={artifact['top_minus_bottom']['ci']} "
        f"scoreable={artifact['universe']['scoreable_fills']}"
    )
    print(f"{LABEL}: wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
