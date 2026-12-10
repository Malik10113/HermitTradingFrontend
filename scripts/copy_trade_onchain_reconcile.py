#!/usr/bin/env python3
"""Reproducible runner for the on-chain wallet reconciliation artifact.

Reads the parquet pair and manifest written by ``scripts/fetch_wallet_inventory.py``,
reconciles the reconstructed ``(wallet, token)`` ledger against the end-of-day
position snapshots with ``backend.data.copy_trade.onchain.reconcile``, and writes
one deterministic JSON artifact plus a research note rendered from it.

Research only: this is a data-validity study, not a profitability claim.  No
order is placed, no venue credential is used and no fund moves.

Usage:
    uv run python scripts/copy_trade_onchain_reconcile.py
    uv run python scripts/copy_trade_onchain_reconcile.py \
        --activity var/onchain/activity.parquet \
        --snapshots var/onchain/snapshots.parquet \
        --manifest var/onchain/manifest.json
    uv run python scripts/copy_trade_onchain_reconcile.py \
        --tape var/factors/tape.parquet \
        --token-map var/onchain/token_map.parquet

The tape flags fold the football tape's fills back into the scoped activity feed
(which omits ``TRADE`` rows), mapping ``(condition_id, YES|NO)`` to the decimal
ERC-1155 token id before the same reconciliation runs.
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

from backend.data.copy_trade.onchain import (  # noqa: E402
    ACTIVITY_COLUMNS,
    LEDGER_SCHEMA,
    TOKEN_MAP_COLUMNS,
    reconcile,
    tape_trades_frame,
)

ARTIFACT_SCHEMA = "copy_trade_onchain_reconciliation_v1"
FETCH_SCHEMA = "copy_trade_onchain_fetch_v1"
SCRIPT = "copy_trade_onchain_reconcile"
#: Recorded verbatim in the artifact when tape trades are folded in: the tape is
#: football-only, and the feed has no wallet-to-wallet ERC-1155 transfers.
TAPE_LIMITATION = (
    "the residual includes trades in markets outside the football tape and any "
    "wallet-to-wallet transfer"
)
#: Worst-token rows shown in the note; the artifact keeps the full ``reconcile``
#: slice of 50.
NOTE_WORST_TOKENS = 10

DEFAULT_ACTIVITY = ROOT / "var" / "onchain" / "activity.parquet"
DEFAULT_SNAPSHOTS = ROOT / "var" / "onchain" / "snapshots.parquet"
DEFAULT_MANIFEST = ROOT / "var" / "onchain" / "manifest.json"
DEFAULT_OUTPUT = ROOT / "var" / "factors" / "copy_trade_onchain_ledger.json"
DEFAULT_NOTE = ROOT / "var" / "factors" / "copy_trade_onchain_ledger_note.md"


class ReconcileError(Exception):
    """A user-facing input error; ``main`` reports it on one stderr line."""


# ---------------------------------------------------------------------------
# IO
# ---------------------------------------------------------------------------


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    _atomic_write_text(
        path,
        json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
        + "\n",
    )


def _write_artifact(path: Path, artifact: Mapping[str, Any]) -> None:
    """Write the reconciliation artifact atomically, sorted and timestamp-free."""

    _atomic_write_json(path, artifact)


def _read_parquet(path: Path, *, label: str) -> pl.DataFrame:
    if not path.is_file():
        raise ReconcileError(f"{label} file not found: {path}")
    try:
        return pl.read_parquet(path)
    except (OSError, pl.exceptions.PolarsError) as error:
        raise ReconcileError(f"cannot read {label} file {path}: {error}") from error


def _read_manifest(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise ReconcileError(f"manifest file not found: {path}")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ReconcileError(f"cannot read manifest {path}: {error}") from error
    if not isinstance(payload, Mapping):
        raise ReconcileError(f"manifest {path} is not a JSON object")
    schema = payload.get("schema")
    if schema != FETCH_SCHEMA:
        raise ReconcileError(
            f"manifest {path} schema is {schema!r}, expected {FETCH_SCHEMA!r}"
        )
    return dict(payload)


def _fetch_block(manifest: Mapping[str, Any], path: Path) -> dict[str, Any]:
    """Copy the fetch identity fields verbatim; never recompute or invent them."""

    wallets = manifest.get("wallets")
    params = manifest.get("params")
    api = manifest.get("api")
    files = manifest.get("files")
    if not isinstance(wallets, Mapping):
        raise ReconcileError(f"manifest {path} has no wallets block")
    if not isinstance(params, Mapping):
        raise ReconcileError(f"manifest {path} has no params block")
    if not isinstance(api, Mapping) or "base" not in api or "status" not in api:
        raise ReconcileError(f"manifest {path} has no complete api block")
    if not isinstance(files, Mapping):
        raise ReconcileError(f"manifest {path} has no files block")
    for name in ("activity.parquet", "snapshots.parquet"):
        if not isinstance(files.get(name), Mapping):
            raise ReconcileError(f"manifest {path} has no files[{name!r}] record")
    for field, value in (
        ("data_version", manifest.get("data_version")),
        ("wallets.sha256", wallets.get("sha256")),
        ("fetched_at", manifest.get("fetched_at")),
    ):
        if not isinstance(value, str) or not value:
            raise ReconcileError(f"manifest {path} has no {field}")
    dates = params.get("dates")
    if not isinstance(dates, list):
        raise ReconcileError(f"manifest {path} has no params.dates list")
    return {
        "data_version": manifest["data_version"],
        "wallets_sha256": wallets["sha256"],
        "fetched_at": manifest["fetched_at"],
        "api": {"base": api["base"], "status": api["status"]},
        "dates": list(dates),
        "files": {
            "activity.parquet": dict(files["activity.parquet"]),
            "snapshots.parquet": dict(files["snapshots.parquet"]),
        },
    }


def _load_inputs(
    activity_path: Path, snapshots_path: Path, manifest_path: Path
) -> tuple[pl.DataFrame, pl.DataFrame, dict[str, Any]]:
    """Load the three inputs and the fetch identity block from the manifest."""

    manifest = _read_manifest(manifest_path)
    fetch = _fetch_block(manifest, manifest_path)
    activity = _read_parquet(activity_path, label="activity")
    snapshots = _read_parquet(snapshots_path, label="snapshots")
    if snapshots.height == 0:
        raise ReconcileError(
            f"snapshots file has no rows: {snapshots_path} "
            "(a checkpoint-free run cannot reconcile)"
        )
    return activity, snapshots, fetch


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

    report = artifact["report"]
    summary = report["summary"]
    fetch = artifact["fetch"]
    inputs = artifact["inputs"]
    wallets = int(inputs["wallets"])
    dates = int(inputs["dates"])

    lines = [
        f"# On-chain wallet reconciliation — {wallets} wallets, {dates} checkpoints",
        "",
        "> Data-validity study, not a profitability claim. It asks whether the wallet",
        "> inventories the copy-trade research divides by are real, by replaying",
        "> Polymarket's activity feed into a ledger and comparing it with the",
        "> end-of-day position snapshots. No order was placed, no venue credential was",
        "> used and no fund moved. Every number below comes from the stored fetch and",
        "> the reconciliation of it; nothing is estimated or interpolated.",
        "",
        f"- Wallets: {_fmt(wallets)}",
        f"- Checkpoints (`dates`): {_fmt(dates)}",
        f"- Checkpoint pairs (wallet × date): {_fmt(report['checkpoints'])}",
        f"- Activity rows: {_fmt(inputs['activity_rows'])}",
        f"- Snapshot rows: {_fmt(inputs['snapshot_rows'])}",
        f"- Data version: `{fetch['data_version']}`",
        f"- Fetched at: `{fetch['fetched_at']}`",
        f"- Trade source: `{artifact.get('trade_source', 'activity')}`",
        "",
        "## Aggregate residual",
        "",
    ]
    lines.extend(
        _table(
            ["Measure", "Value"],
            [
                ["Ledger shares", summary["ledger_shares"]],
                ["Snapshot shares", summary["snapshot_shares"]],
                ["Signed residual shares", summary["signed_residual_shares"]],
                ["Absolute residual shares", summary["abs_residual_shares"]],
                ["Unexplained fraction", summary["unexplained_fraction"]],
                ["Matched tokens", summary["matched_tokens"]],
                ["Ledger-only tokens", summary["ledger_only_tokens"]],
                ["Snapshot-only tokens", summary["snapshot_only_tokens"]],
            ],
        )
    )
    lines.append("")
    lines.extend(
        [
            "`unexplained_fraction` is "
            "`abs_residual_shares / max(snapshot_shares, ε)`,",
            "clamped at zero; it is `—` when the snapshot side has no rows.",
            "",
            "## Contribution by event type",
            "",
        ]
    )
    by_type = summary["by_type"]
    if by_type:
        lines.extend(
            _table(
                ["Event type", "Rows", "Signed shares"],
                [
                    [type_, block["rows"], block["shares"]]
                    for type_, block in by_type.items()
                ],
            )
        )
    else:
        lines.append("No activity rows fall inside the checkpoint window.")
    lines.append("")

    worst = list(report["worst_tokens"])[:NOTE_WORST_TOKENS]
    lines.extend(["## Ten worst tokens", ""])
    if worst:
        lines.extend(
            _table(
                [
                    "Wallet",
                    "Date",
                    "Token",
                    "Ledger shares",
                    "Snapshot shares",
                    "Residual shares",
                ],
                [
                    [
                        row["wallet"],
                        row["date"],
                        row["token_id"],
                        row["ledger_shares"],
                        row["snapshot_shares"],
                        row["residual_shares"],
                    ]
                    for row in worst
                ],
            )
        )
    else:
        lines.append("Every token matched its checkpoint exactly.")
    lines.append("")

    tape_trades = artifact.get("tape_trades")
    if tape_trades:
        lines.extend(
            [
                "## Tape-sourced trades",
                "",
                f"- Mapped trade rows: {_fmt(tape_trades['rows'])}",
                f"- Unmapped rows dropped: {_fmt(tape_trades['unmapped_rows'])}",
                "- Unmapped conditions: "
                + (
                    ", ".join(
                        f"`{condition}`"
                        for condition in tape_trades["unmapped_conditions"]
                    )
                    if tape_trades["unmapped_conditions"]
                    else "none"
                ),
                "",
                "> " + TAPE_LIMITATION,
                "",
            ]
        )

    lines.extend(
        [
            "## Limits",
            "",
            "- `CONVERSION` rows carry no token id; they are counted, never applied",
            "  to a token balance.",
            "- Wallet-to-wallet ERC-1155 transfers are not in the activity feed, so",
            "  they show up as a residual rather than a transaction.",
            "- Snapshots are Polymarket's point-in-time view of its own indexer,",
            "  not an independent chain read.",
            "",
            "## Reproduce",
            "",
            "```bash",
            "uv run python scripts/copy_trade_onchain_reconcile.py",
            "uv run pytest tests/data/test_copy_trade_onchain_reconcile.py -q",
            "```",
            "",
        ]
    )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


def run(args: argparse.Namespace) -> dict[str, Any]:
    """Load, reconcile, and write the artifact and note; return the artifact."""

    activity, snapshots, fetch = _load_inputs(
        args.activity, args.snapshots, args.manifest
    )
    wallets = sorted(
        {str(wallet) for wallet in snapshots["wallet"].drop_nulls().unique().to_list()}
    )
    dates = sorted(
        {str(day) for day in snapshots["date"].drop_nulls().unique().to_list()}
    )
    if not wallets or not dates:
        raise ReconcileError(
            f"snapshots file has no wallet/date rows: {args.snapshots}"
        )

    tape_path = getattr(args, "tape", None)
    token_map_path = getattr(args, "token_map", None)
    if (tape_path is None) != (token_map_path is None):
        raise ReconcileError("--tape and --token-map must be given together")

    trade_source = "activity"
    tape_report: dict[str, Any] | None = None
    if tape_path is not None and token_map_path is not None:
        if activity.height and (activity["type"] == "TRADE").any():
            raise ReconcileError(
                "--tape folds tape trades into the activity feed, but the activity "
                "file already contains TRADE rows; refetch with --exclude-trades or "
                "omit --tape"
            )
        tape = _read_parquet(Path(tape_path), label="tape")
        token_map = _read_parquet(Path(token_map_path), label="token map")
        missing = [
            column for column in TOKEN_MAP_COLUMNS if column not in token_map.columns
        ]
        if missing:
            raise ReconcileError(
                f"token map {token_map_path} is missing column(s): "
                + ", ".join(missing)
            )
        # The token endpoint lists more than one module per condition. Prefer the
        # token id the wallet actually holds, so a trade is attributed to the
        # module the snapshot reconciles against.
        held = set()
        if snapshots.height and "asset" in snapshots.columns:
            held = {str(value) for value in snapshots["asset"].drop_nulls().to_list()}
        tape_frame, tape_report = tape_trades_frame(
            tape, wallets=wallets, token_map=token_map, assets=held
        )
        activity = pl.concat(
            [activity.select(ACTIVITY_COLUMNS), tape_frame.select(ACTIVITY_COLUMNS)],
            how="diagonal_relaxed",
        ).sort(
            ["wallet", "timestamp", "type", "transaction_hash", "token_id"],
            nulls_last=True,
        )
        trade_source = "tape"

    report = reconcile(activity, snapshots, wallets=wallets, dates=dates)
    if report.get("schema") != LEDGER_SCHEMA:
        raise ReconcileError(
            f"reconcile returned schema {report.get('schema')!r}, "
            f"expected {LEDGER_SCHEMA!r}"
        )

    artifact: dict[str, Any] = {
        "schema": ARTIFACT_SCHEMA,
        "fetch": fetch,
        "inputs": {
            "activity_rows": int(activity.height),
            "snapshot_rows": int(snapshots.height),
            "wallets": len(wallets),
            "dates": len(dates),
        },
        "report": report,
        "trade_source": trade_source,
    }
    if tape_report is not None:
        artifact["tape_trades"] = tape_report
        artifact["limitations"] = [TAPE_LIMITATION]
    _write_artifact(args.output, artifact)
    _atomic_write_text(args.note, _render_note(artifact))
    return artifact


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--activity", type=Path, default=DEFAULT_ACTIVITY)
    parser.add_argument("--snapshots", type=Path, default=DEFAULT_SNAPSHOTS)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument(
        "--tape",
        type=Path,
        default=None,
        help="football tape parquet supplying the TRADE rows the scoped feed omits",
    )
    parser.add_argument(
        "--token-map",
        type=Path,
        default=None,
        help="token map parquet from scripts/fetch_token_map.py (required with --tape)",
    )
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--note", type=Path, default=DEFAULT_NOTE)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        run(args)
    except (
        ReconcileError,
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
