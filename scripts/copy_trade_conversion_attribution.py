#!/usr/bin/env python3
"""Reproducible read-only attribution of full-set NegRisk conversions.

Reads the activity feed, the market structure and the position snapshots, turns
each attributable ``CONVERSION`` row into explicit YES/NO legs with
:mod:`backend.data.copy_trade.conversions`, and reports how the on-chain
reconciliation changes when the expanded activity is replayed.  Writes one
deterministic JSON artifact and a note rendered from it.

Research only: this is a data-validity study, not a profitability claim.  No
order is placed, no venue credential is used and no fund moves.

Usage:
    uv run python scripts/copy_trade_conversion_attribution.py
    uv run python scripts/copy_trade_conversion_attribution.py \
        --activity var/onchain/activity.parquet \
        --snapshots var/onchain/snapshots.parquet \
        --output var/factors/copy_trade_conversion_attribution.json

A conversion burn is attributed only when the evidence is unambiguous.  Rows
that are partial (``usdc_size != 0``), ambiguous (several candidate NO tokens)
or unresolvable (unknown event) stay ``CONVERSION`` and are counted with a
stable reason code; nothing is guessed.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence

import polars as pl

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.data.copy_trade.conversions import (  # noqa: E402
    ATTRIBUTION_SCHEMA,
    attribution_summary,
    build_event_map,
    conversion_plan,
)
from backend.data.copy_trade.onchain import (  # noqa: E402
    ACTIVITY_COLUMNS,
    SNAPSHOT_COLUMNS,
    reconcile,
)
from backend.data.versions import compute_version  # noqa: E402

ARTIFACT_SCHEMA = "copy_trade_conversion_attribution_artifact_v1"
DATA_VERSION_BUILDER = "conversion-attribution-1.0.0"
SCRIPT = "copy_trade_conversion_attribution"

#: The market structure columns the event map needs; the parquet holds 4M rows
#: and dozens of columns, so only these are read.
MARKET_COLUMNS: tuple[str, ...] = (
    "condition_id",
    "token1",
    "token2",
    "event_id",
    "event_slug",
)

DEFAULT_ACTIVITY = ROOT / "var" / "onchain" / "activity.parquet"
DEFAULT_MARKETS = Path(
    "/root/FundedBetBacktesting/data/polymarket/sii/markets.parquet"
)
DEFAULT_SNAPSHOTS = ROOT / "var" / "onchain" / "snapshots.parquet"
DEFAULT_OUTPUT = ROOT / "var" / "factors" / "copy_trade_conversion_attribution.json"
DEFAULT_NOTE = ROOT / "var" / "factors" / "copy_trade_conversion_attribution_note.md"

LIMITATIONS: tuple[str, ...] = (
    "CONVERSION rows carry no indexSet, so the burned outcome is inferred from "
    "the wallet's prior NO balance, not read from the chain",
    "partial conversions (usdc_size != 0) are flagged, never expanded, unless a "
    "unique holdings candidate covers the size exactly; this runner passes no "
    "holdings frame, so every partial conversion stays unattributed here",
    "a holdings frame must be cut-scoped (wallet, token_id, shares, timestamp) "
    "and is only read at or before each conversion's timestamp",
    "near-identical CONVERSION rows (same wallet, transaction hash, event and "
    "shares) are booked once and counted as duplicate_conversion_rows",
    "wallet-to-wallet transfers remain unattributed and still show as a residual",
)


class AttributionError(Exception):
    """A user-facing input error; ``main`` reports it on one stderr line."""


# ---------------------------------------------------------------------------
# IO
# ---------------------------------------------------------------------------


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


def _write_artifact(path: Path, artifact: Mapping[str, Any]) -> None:
    _atomic_write_text(
        path,
        json.dumps(artifact, sort_keys=True, separators=(",", ":"), allow_nan=False)
        + "\n",
    )


def _read_columns(path: Path, *, label: str, columns: Sequence[str]) -> pl.DataFrame:
    """Read exactly ``columns``; a missing file or column is a hard error."""

    if not path.is_file():
        raise AttributionError(f"{label} file not found: {path}")
    try:
        schema = pl.read_parquet_schema(path)
    except (OSError, pl.exceptions.PolarsError) as error:
        raise AttributionError(f"cannot read {label} file {path}: {error}") from error
    missing = [column for column in columns if column not in schema]
    if missing:
        raise AttributionError(
            f"{label} file {path} is missing column(s): " + ", ".join(missing)
        )
    try:
        return pl.read_parquet(path, columns=list(columns))
    except (OSError, pl.exceptions.PolarsError) as error:
        raise AttributionError(f"cannot read {label} file {path}: {error}") from error


def _load_inputs(
    activity_path: Path, markets_path: Path, snapshots_path: Path
) -> tuple[pl.DataFrame, pl.DataFrame, pl.DataFrame]:
    activity = _read_columns(
        activity_path, label="activity", columns=ACTIVITY_COLUMNS
    )
    markets = _read_columns(markets_path, label="markets", columns=MARKET_COLUMNS)
    snapshots = _read_columns(
        snapshots_path, label="snapshots", columns=SNAPSHOT_COLUMNS
    )
    if snapshots.height == 0:
        raise AttributionError(
            f"snapshots file has no rows: {snapshots_path} "
            "(a checkpoint-free run cannot reconcile)"
        )
    return activity, markets, snapshots


def _input_block(path: Path, frame: pl.DataFrame) -> dict[str, Any]:
    return {"path": str(path), "rows": int(frame.height)}


# ---------------------------------------------------------------------------
# Note
# ---------------------------------------------------------------------------


def _fmt(value: Any) -> str:
    """A stored number, never a rounded one; ``—`` for an absent value."""

    if value is None:
        return "—"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, str):
        return value
    if isinstance(value, int):
        return str(value)
    number = float(value)
    if not math.isfinite(number):
        return "—"
    return f"{number:,.6f}"


def _table(headers: Sequence[str], rows: Sequence[Sequence[Any]]) -> list[str]:
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for row in rows:
        lines.append("| " + " | ".join(_fmt(value) for value in row) + " |")
    return lines


def _render_note(artifact: Mapping[str, Any]) -> str:
    """Render the note from the artifact only, so both are reproducible."""

    summary = artifact["attribution"]["summary"]
    before = artifact["reconcile_before"]["summary"]
    after = artifact["reconcile_after"]["summary"]
    inputs = artifact["inputs"]

    lines = [
        f"# NegRisk conversion attribution — {_fmt(summary['n_conversions'])} "
        f"conversions, {_fmt(summary['n_attributed'])} attributed",
        "",
        "> Data-validity study, not a profitability claim. It asks whether a",
        "> full-set NegRisk conversion can be rewritten as explicit YES/NO legs so",
        "> the on-chain ledger replay sees it. No order was placed, no venue",
        "> credential was used and no fund moved. Every number below comes from the",
        "> stored fetch and the attribution of it; nothing is estimated or",
        "> interpolated.",
        "",
        f"- Activity rows: {_fmt(inputs['activity']['rows'])}",
        f"- Market rows: {_fmt(inputs['markets']['rows'])}",
        f"- Snapshot rows: {_fmt(inputs['snapshots']['rows'])}",
        f"- Data version: `{artifact['data_version']}`",
        "",
        "## Attribution",
        "",
    ]
    lines.extend(
        _table(
            ["Measure", "Value"],
            [
                ["Conversions", summary["n_conversions"]],
                ["Attributed", summary["n_attributed"]],
                ["Unattributed", summary["n_unattributed"]],
                ["Duplicate rows skipped", summary["duplicate_conversion_rows"]],
                ["Mint legs", summary["n_mint_legs"]],
                ["Shares attributed", summary["shares_attributed"]],
                ["Shares unattributed", summary["shares_unattributed"]],
            ],
        )
    )
    lines.append("")
    lines.extend(["## Reason codes", ""])
    reasons = summary["by_reason"]
    if reasons:
        lines.extend(
            _table(
                ["Reason", "Conversions"],
                [[reason, count] for reason, count in reasons.items()],
            )
        )
    else:
        lines.append("Every conversion was attributed; no reason code applies.")
    lines.append("")
    lines.extend(
        [
            "## Reconciliation",
            "",
            "`unexplained_fraction` is "
            "`abs_residual_shares / max(snapshot_shares, ε)`, clamped at zero;",
            "it is `—` when the snapshot side has no rows.",
            "",
        ]
    )
    lines.extend(
        _table(
            ["Measure", "Before", "After"],
            [
                [
                    "Unexplained fraction",
                    before["unexplained_fraction"],
                    after["unexplained_fraction"],
                ],
                [
                    "Absolute residual shares",
                    before["abs_residual_shares"],
                    after["abs_residual_shares"],
                ],
                ["Signed residual shares", before["signed_residual_shares"], after["signed_residual_shares"]],
                ["Ledger shares", before["ledger_shares"], after["ledger_shares"]],
                [
                    "Matched tokens",
                    before["matched_tokens"],
                    after["matched_tokens"],
                ],
                [
                    "Ledger-only tokens",
                    before["ledger_only_tokens"],
                    after["ledger_only_tokens"],
                ],
                [
                    "Snapshot-only tokens",
                    before["snapshot_only_tokens"],
                    after["snapshot_only_tokens"],
                ],
            ],
        )
    )
    lines.append("")
    lines.extend(["## Limits", ""])
    for limitation in artifact["limitations"]:
        lines.append(f"- {limitation}")
    lines.extend(
        [
            "",
            "## Reproduce",
            "",
            "```bash",
            "uv run python scripts/copy_trade_conversion_attribution.py",
            "uv run pytest tests/data/test_copy_trade_conversions.py -q",
            "```",
            "",
        ]
    )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


def run(args: argparse.Namespace) -> dict[str, Any]:
    """Load, attribute, reconcile and write the artifact and note."""

    activity, markets, snapshots = _load_inputs(
        args.activity, args.markets, args.snapshots
    )
    wallets = sorted(
        {str(wallet) for wallet in snapshots["wallet"].drop_nulls().unique().to_list()}
    )
    dates = sorted(
        {str(day) for day in snapshots["date"].drop_nulls().unique().to_list()}
    )
    if not wallets or not dates:
        raise AttributionError(
            f"snapshots file has no wallet/date rows: {args.snapshots}"
        )

    event_map = build_event_map(markets)
    plan = conversion_plan(activity, event_map)
    expanded = plan.expanded

    before = reconcile(activity, snapshots, wallets=wallets, dates=dates)
    after = reconcile(expanded, snapshots, wallets=wallets, dates=dates)

    data_version = compute_version(
        [
            (args.activity, None),
            (args.markets, None),
            (args.snapshots, None),
        ],
        builder_version=DATA_VERSION_BUILDER,
    )
    artifact: dict[str, Any] = {
        "schema": ARTIFACT_SCHEMA,
        "attribution_schema": ATTRIBUTION_SCHEMA,
        "data_version": data_version,
        "inputs": {
            "activity": _input_block(args.activity, activity),
            "markets": _input_block(args.markets, markets),
            "snapshots": _input_block(args.snapshots, snapshots),
        },
        "attribution": {
            "schema": ATTRIBUTION_SCHEMA,
            "summary": attribution_summary(
                plan.legs,
                duplicate_conversion_rows=plan.duplicate_conversion_rows,
            ),
        },
        "reconcile_before": before,
        "reconcile_after": after,
        "limitations": list(LIMITATIONS),
    }
    _write_artifact(args.output, artifact)
    _atomic_write_text(args.note, _render_note(artifact))
    return artifact


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--activity", type=Path, default=DEFAULT_ACTIVITY)
    parser.add_argument("--markets", type=Path, default=DEFAULT_MARKETS)
    parser.add_argument("--snapshots", type=Path, default=DEFAULT_SNAPSHOTS)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--note", type=Path, default=DEFAULT_NOTE)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        run(args)
    except (
        AttributionError,
        ValueError,
        KeyError,
        OSError,
        pl.exceptions.PolarsError,
    ) as error:
        print(f"{SCRIPT}: {error}", file=sys.stderr)
        return 2
    print(f"{SCRIPT}: artifact={args.output} note={args.note}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
