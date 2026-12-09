#!/usr/bin/env python3
"""Build the copy-trade event panel from the trade tape.

One row per cohort-wallet BUY fill, with causal wallet state, forward marks and
markouts, and a stateless capture walk.  The artifact is
``var/research/copy_trade_panel.parquet`` (schema ``copy_trade_panel.v1``) and
is the fact table every later role, capture and maker study reads.

Research only: read-only tape, no orders, no venue credentials, no network and
no profitability claim.  Missing prints stay ``null``; book columns are ``null``
until the order-book join lands.

Usage:
    uv run python scripts/build_copy_trade_panel.py \\
        --events var/factors/trader_tape_events.parquet \\
        --membership var/factors/walkforward_consistency.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import config
from backend.data.copy_trade import model, panel

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_EVENTS = Path(config.TRADER_TAPE_EVENTS_PATH)
DEFAULT_MEMBERSHIP = ROOT / "var" / "factors" / "walkforward_consistency.json"
DEFAULT_OUTPUT = Path(config.VAR_DIR) / "research" / "copy_trade_panel.parquet"

EVENT_COLUMNS: tuple[str, ...] = panel.EVENT_COLUMNS


def load_wallet_set(path: Path) -> list[str]:
    """Every wallet named by any membership variant/month, plus Cohort B.

    The union is deliberate: the panel is an event fact table, not a point-in-
    time cohort.  Each study applies its own month and variant filter later.
    """

    if not path.is_file():
        raise ValueError(
            f"membership file is missing: {path}; see docs/DATA_REGISTER.md"
        )
    document = json.loads(path.read_text(encoding="utf-8"))
    memberships = document.get("memberships")
    if not isinstance(memberships, dict):
        raise ValueError(
            f"membership artifact has no 'memberships' object: {path}"
        )
    wallets: set[str] = set()
    for variant in memberships.values():
        if isinstance(variant, dict):
            groups = list(variant.values())
        elif isinstance(variant, list):
            groups = [variant]
        else:
            continue
        for group in groups:
            if isinstance(group, (list, tuple)):
                wallets.update(
                    str(wallet).strip().lower()
                    for wallet in group
                    if str(wallet).strip()
                )
    wallets.update(model.COHORT_B_WALLETS)
    return sorted(wallets)


def load_event_frame(path: Path) -> pl.DataFrame:
    """Read the tape's BUY legs with only the panel's columns."""

    if not path.is_file():
        raise ValueError(f"events file is missing: {path}; see docs/DATA_REGISTER.md")
    return (
        pl.scan_parquet(path)
        .select(list(EVENT_COLUMNS))
        .filter(pl.col("side") == "BUY")
        .collect()
    )


def copied_wallet_sell_conditions(path: Path, wallets: list[str]) -> set[str]:
    """Condition ids that only appear on a copied wallet's SELL leg.

    The feasibility loader mints token ids over every BUY condition *plus* the
    copied wallets' SELL conditions; the panel must use the same universe or its
    integer ids would not join the simulator's print index.
    """

    if not path.is_file() or not wallets:
        return set()
    if "side" not in pl.scan_parquet(path).collect_schema():
        return set()
    frame = (
        pl.scan_parquet(path)
        .select(["condition_id", "wallet", "side"])
        .filter(
            (pl.col("side") == "SELL")
            & pl.col("wallet").str.to_lowercase().is_in(wallets)
        )
        .select(pl.col("condition_id").drop_nulls().unique())
        .collect()
    )
    return {str(item) for item in frame.to_series().to_list()}


def _write_parquet(panel_frame: pl.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    try:
        panel_frame.write_parquet(temporary, metadata={"schema": panel.SCHEMA})
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--events", type=Path, default=DEFAULT_EVENTS)
    parser.add_argument("--membership", type=Path, default=DEFAULT_MEMBERSHIP)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--limit-wallets", type=int, default=None)
    parser.add_argument("--dry-run", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        wallets = load_wallet_set(args.membership)
        if args.limit_wallets is not None:
            wallets = wallets[: max(0, int(args.limit_wallets))]
        buys = load_event_frame(args.events)
        conditions = sorted(
            set(copied_wallet_sell_conditions(args.events, wallets))
            | {str(item) for item in buys["condition_id"].drop_nulls().unique().to_list()}
        )
        panel_frame = panel.build_panel(
            buys, wallets=wallets, condition_ids=conditions
        )
        if args.dry_run:
            print(
                f"wallets={len(wallets)} rows={panel_frame.height} -> dry run (nothing written)"
            )
            return 0
        _write_parquet(panel_frame, args.out)
        print(f"wallets={len(wallets)} rows={panel_frame.height} -> {args.out}")
        return 0
    except (ValueError, KeyError, OSError, pl.exceptions.PolarsError) as error:
        print(f"build_copy_trade_panel: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
