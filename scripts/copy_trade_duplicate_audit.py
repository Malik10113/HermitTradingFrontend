#!/usr/bin/env python3
"""Duplicate-position skip audit for the copy-trade feasibility run.

Read-only companion to ``scripts/copy_trade_feasibility.py``.  It replays the
engine's signal order and permanent ``seen`` set, splits the feasibility
``duplicate_position_skips`` counter into filled first buys and duplicate skips,
labels each skip by the state of the position it collided with, and joins the
forward markouts from the event panel so the two cohorts can be compared.

The one-position-per-token rule is not changed and no engine function is
re-implemented: with ``--from-feasibility`` the runner calls the feasibility
loader/finaliser and ``model.simulate_fills`` for the fill decisions and the
counters, then hands both to :func:`backend.data.copy_trade.duplicate_audit.classify_signals`.

Research only: no orders, no venue credentials, no profitability claim.

Exit codes: 0 success, 2 any validation/import/IO failure (one stderr line).
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import polars as pl

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend import config
from backend.data.copy_trade import duplicate_audit, model

SCHEMA = duplicate_audit.SCHEMA
DEFAULT_PANEL = ROOT / "var" / "research" / "copy_trade_panel.parquet"
DEFAULT_OUTPUT = ROOT / "var" / "factors" / "copy_trade_duplicate_audit.json"
DEFAULT_NOTE = ROOT / "var" / "factors" / "copy_trade_duplicate_audit_note.md"
DEFAULT_SKIPS = ROOT / "var" / "factors" / "copy_trade_duplicate_audit_skips.parquet"
DEFAULT_SIGNALS = ROOT / "var" / "factors" / "copy_trade_duplicate_audit_signals.parquet"
DEFAULT_DELAY = model.PRIMARY_DELAY_SECONDS

LIMITATIONS: tuple[str, ...] = (
    "Panel keys (wallet, token_id, timestamp) are not unique; duplicated keys "
    "are reported as match_quality=ambiguous and their markout stays null.",
    "The audit is descriptive: it splits an existing counter and adds forward "
    "markouts. It makes no profitability, significance or tradeability claim.",
    "The one-position-per-token rule is unchanged; a re-entry after an exit is "
    "still skipped because the engine's seen set is permanent.",
    "Fees are not available in the tape; no markout here includes a fee.",
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--signals",
        type=Path,
        default=None,
        help=(
            "signal frame to audit and the path the --from-feasibility replay "
            f"writes to; optional with --from-feasibility (defaults to "
            f"{DEFAULT_SIGNALS})"
        ),
    )
    parser.add_argument("--panel", type=Path, default=DEFAULT_PANEL)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--note", type=Path, default=DEFAULT_NOTE)
    parser.add_argument("--skips", type=Path, default=DEFAULT_SKIPS)
    parser.add_argument(
        "--from-feasibility",
        action="store_true",
        help="rebuild the cohort-B signals and fills instead of reading --signals",
    )
    parser.add_argument(
        "--delay-seconds",
        type=int,
        default=DEFAULT_DELAY,
        help="delay level for the --from-feasibility replay",
    )
    return parser


def parse_args(
    argv: list[str] | None = None,
    parser: argparse.ArgumentParser | None = None,
) -> argparse.Namespace:
    """Parse the CLI and settle the ``--signals`` default.

    ``--signals`` is optional only because ``--from-feasibility`` derives the
    frame itself and writes it to that path; without the rebuild the path is
    required input.
    """

    parser = parser if parser is not None else build_parser()
    args = parser.parse_args(argv)
    if args.signals is None:
        if args.from_feasibility:
            args.signals = DEFAULT_SIGNALS
        else:
            parser.error("--signals is required unless --from-feasibility is set")
    return args


# ---------------------------------------------------------------------------
# Engine bridge
# ---------------------------------------------------------------------------


def _load_feasibility() -> Any:
    path = ROOT / "scripts" / "copy_trade_feasibility.py"
    spec = importlib.util.spec_from_file_location("htf_copy_trade_feasibility_audit", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot import the feasibility runner at {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for attribute in ("load_events",):
        if not hasattr(module, attribute):
            raise ImportError(
                f"the feasibility runner at {path} has no {attribute!r}"
            )
    return module


def _signal_ticket(row: dict[str, Any]) -> tuple[str, int, int, str]:
    return (
        str(row["wallet"]),
        int(row["token_id"]),
        int(row["timestamp"]),
        str(row["decision_month"]),
    )


def _trade_ticket(trade: dict[str, Any]) -> tuple[str, int, int, str]:
    """A trade records the signal's timestamp as ``signal_ts``."""

    return (
        str(trade["wallet"]),
        int(trade["token_id"]),
        int(trade["signal_ts"]),
        str(trade["decision_month"]),
    )


def annotate_engine_fills(
    signals: pl.DataFrame, trades: list[dict[str, Any]]
) -> pl.DataFrame:
    """Attach the engine's fill decision and fill values to the signal frame.

    Signals are matched to trades on ``(wallet, token_id, timestamp,
    decision_month)`` in engine order.  The engine fills a key at most once, so
    a ticket can be consumed at most once.  When several signals share a ticket,
    the earliest in signal order is attributed the fill; the number of such ties
    is reported as ``count_fill_ticket_ties`` and recorded in the artifact.
    """

    frame = signals.with_row_index("_signal_row")
    ordered = frame.sort(list(duplicate_audit.SIGNAL_SORT_KEYS), maintain_order=True)
    remaining: Counter[tuple[str, int, int, str]] = Counter(
        _trade_ticket(trade) for trade in trades
    )
    values = {_trade_ticket(trade): trade for trade in trades}
    filled: dict[int, bool] = {}
    for row in ordered.iter_rows(named=True):
        key = _signal_ticket(row)
        if remaining[key] > 0:
            remaining[key] -= 1
            filled[int(row["_signal_row"])] = True
        else:
            filled[int(row["_signal_row"])] = False
    leftovers = sum(remaining.values())
    if leftovers:
        raise ValueError(
            f"{leftovers} engine fills could not be attributed to a signal row"
        )

    # Fill price/shares/notional only exist for filled rows; skipped rows keep
    # the signal's own price and notional and a null share count.
    row_keys = [int(row) for row in frame["_signal_row"].to_list()]
    tickets_by_row = {
        int(row["_signal_row"]): _signal_ticket(row)
        for row in frame.iter_rows(named=True)
    }
    exec_price: list[float | None] = []
    shares: list[float | None] = []
    cost_usd: list[float | None] = []
    for index in row_keys:
        if filled.get(index):
            trade = values[tickets_by_row[index]]
            exec_price.append(float(trade["raw_entry"]))
            shares.append(float(trade["shares"]))
            cost_usd.append(float(trade["entry_cost_usd"]))
        else:
            exec_price.append(None)
            shares.append(None)
            cost_usd.append(None)

    annotations = pl.DataFrame(
        {
            "_signal_row": row_keys,
            "filled": [filled[index] for index in row_keys],
            "exec_price": exec_price,
            "shares": shares,
            "cost_usd": cost_usd,
        },
        schema_overrides={
            "exec_price": pl.Float64,
            "shares": pl.Float64,
            "cost_usd": pl.Float64,
        },
    )
    return frame.join(annotations, on="_signal_row", how="left").drop("_signal_row")


def count_fill_ticket_ties(
    signals: pl.DataFrame, trades: list[dict[str, Any]]
) -> int:
    """Number of engine fills whose ticket matches more than one signal row."""

    tickets = Counter(_signal_ticket(row) for row in signals.iter_rows(named=True))
    return sum(1 for trade in trades if tickets[_trade_ticket(trade)] > 1)


def replay_from_feasibility(
    delay: int, event_frame: Path
) -> tuple[pl.DataFrame, dict[str, int], dict[tuple[str, int], int]]:
    feasibility = _load_feasibility()
    wallets = list(model.COHORT_B_WALLETS)
    buys, sells, _conditions, _unusable_buys, _unusable_sells = feasibility.load_events(
        event_frame=event_frame, wallets=wallets
    )
    signals = model.build_cohort_b_signals(buys)
    cohort_sells = sells.filter(pl.col("wallet").is_in(wallets)) if sells.height else sells
    prints = model.PrintIndex(buys)
    trades = model.simulate_fills(
        signals,
        prints=prints,
        sells=model.SellIndex(cohort_sells),
        delay=delay,
    )
    counters = (
        trades.pop()["__counters__"]
        if trades and "__counters__" in trades[-1]
        else {}
    )
    annotated = annotate_engine_fills(signals, trades)
    # Each key fills at most once, so the trade's exit stamp is the position's
    # end time; an unresolved position is held to its settlement stamp.
    exit_by_key = {
        (str(trade["wallet"]), int(trade["token_id"])): int(trade["exit_ts"])
        for trade in trades
    }
    return annotated, counters, exit_by_key, count_fill_ticket_ties(signals, trades)


# ---------------------------------------------------------------------------
# I/O helpers
# ---------------------------------------------------------------------------


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return "sha256:" + digest.hexdigest()


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    _atomic_write_text(
        path, json.dumps(payload, sort_keys=True, indent=2, allow_nan=False) + "\n"
    )


def _atomic_write_parquet(path: Path, frame: pl.DataFrame) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    frame.write_parquet(temporary)
    os.replace(temporary, path)


# ---------------------------------------------------------------------------
# Artifact and note
# ---------------------------------------------------------------------------


def build_artifact(
    *,
    signals_path: Path,
    signals: pl.DataFrame,
    panel_path: Path,
    panel: pl.DataFrame,
    counts: dict[str, int],
    counters_source: str,
    exit_map_source: str,
    n_exit_keys: int,
    fill_ticket_ties: int | None,
    delay: int | None,
    summary: dict[str, object],
) -> dict[str, Any]:
    limitations = list(LIMITATIONS)
    if fill_ticket_ties:
        limitations.append(
            f"{fill_ticket_ties} engine fills matched more than one signal row on "
            "(wallet, token_id, timestamp, decision_month); the earliest signal "
            "in engine order is attributed the fill."
        )
    if exit_map_source == "absent":
        limitations.append(
            "No exit map was supplied, so every skip's position_state_at_skip is "
            "unknown and is_true_duplicate/is_reentry stay false."
        )
    return {
        "schema": SCHEMA,
        "inputs": {
            "signals": {
                "path": str(signals_path),
                "sha256": _sha256(signals_path) if signals_path.exists() else None,
                "rows": int(signals.height),
                "delay_seconds": delay,
            },
            "panel": {
                "path": str(panel_path),
                "sha256": _sha256(panel_path),
                "rows": int(panel.height),
            },
        },
        "counters": {
            "source": counters_source,
            "engine_filled": counts.get("filled"),
            "engine_duplicate_position": counts.get("duplicate_position"),
            "replay_filled_first": summary["n_filled_first"],
            "replay_skipped": summary["n_skipped"],
            "exit_map": exit_map_source,
            "exit_keys": n_exit_keys,
            "fill_ticket_ties": fill_ticket_ties,
        },
        "summary": summary,
        "match_quality": summary["match_quality"],
        "limitations": limitations,
        "provenance": {
            "script": "scripts/copy_trade_duplicate_audit.py",
            "code_version": config.code_version(),
            "python": sys.version.split()[0],
            "polars": pl.__version__,
        },
    }


def write_note(path: Path, artifact: dict[str, Any]) -> None:
    a = artifact
    summary = a["summary"]
    lines: list[str] = []
    lines.append("# Copy-trade duplicate-position skip audit")
    lines.append("")
    lines.append(
        "> **Descriptive audit, not a verdict.** This splits the feasibility "
        "`duplicate_position_skips` counter and reports forward markouts. It is "
        "not a profitability, significance or tradeability claim, and the "
        "one-position-per-token rule is unchanged."
    )
    lines.append("")
    lines.append("## Inputs")
    lines.append("")
    lines.append("| Item | Value |")
    lines.append("|---|---|")
    lines.append(f"| Signals | `{a['inputs']['signals']['path']}` |")
    lines.append(f"| Signals rows | {a['inputs']['signals']['rows']:,} |")
    lines.append(f"| Signals hash | `{a['inputs']['signals']['sha256']}` |")
    lines.append(f"| Delay | {a['inputs']['signals']['delay_seconds']} |")
    lines.append(f"| Panel | `{a['inputs']['panel']['path']}` |")
    lines.append(f"| Panel rows | {a['inputs']['panel']['rows']:,} |")
    lines.append(f"| Panel hash | `{a['inputs']['panel']['sha256']}` |")
    lines.append("")
    lines.append("## Counters")
    lines.append("")
    lines.append(f"- Counter source: `{a['counters']['source']}`")
    lines.append(f"- Filled first buys (replay): {summary['n_filled_first']:,}")
    lines.append(f"- Duplicate skips (replay): {summary['n_skipped']:,}")
    lines.append(
        f"- Exit map: `{a['counters']['exit_map']}` ({a['counters']['exit_keys']:,} keys)"
    )
    lines.append(f"- Engine filled: {a['counters']['engine_filled']}")
    lines.append(
        f"- Engine duplicate-position skips: {a['counters']['engine_duplicate_position']}"
    )
    lines.append("")
    lines.append("## Skip state")
    lines.append("")
    lines.append("| State | Rows |")
    lines.append("|---|---|")
    for state, count in sorted(summary["by_position_state"].items()):
        lines.append(f"| {state} | {count:,} |")
    lines.append("")
    lines.append(f"- True duplicates (position open at the skip): {summary['n_true_duplicate']:,}")
    lines.append(f"- Re-entries (position already closed): {summary['n_reentry']:,}")
    lines.append(f"- Unknown state (no exit map): {summary['n_unknown_state']:,}")
    lines.append(f"- Opposite token open at the signal: {summary['n_opposite_token_open']:,}")
    lines.append("")
    lines.append("## Markout by cohort")
    lines.append("")
    markouts = summary["markouts"]
    horizons = sorted(
        {horizon for cohort in markouts.values() for horizon in cohort}
    )
    lines.append("| Cohort | " + " | ".join(h.replace("markout_bp_", "") for h in horizons) + " |")
    lines.append("|---" * (len(horizons) + 1) + "|")
    for cohort in sorted(markouts):
        cells = []
        for horizon in horizons:
            entry = markouts[cohort][horizon]
            cells.append("null" if entry["mean_bp"] is None else f"{entry['mean_bp']:.4f}")
        lines.append(f"| {cohort} | " + " | ".join(cells) + " |")
    lines.append("")
    lines.append("Notional-weighted mean markout in basis points; `null` means no "
                 "usable panel row, never an imputed value.")
    lines.append("")
    lines.append("## Match quality")
    lines.append("")
    lines.append("| Quality | Rows |")
    lines.append("|---|---|")
    for quality, count in sorted(a["match_quality"].items()):
        lines.append(f"| {quality} | {count:,} |")
    lines.append("")
    lines.append(f"- Ambiguous panel keys: {summary['n_ambiguous_keys']:,}")
    lines.append("")
    lines.append("## Limitations")
    lines.append("")
    for limitation in a["limitations"]:
        lines.append(f"- {limitation}")
    lines.append("")
    lines.append(
        f"Code version `{a['provenance']['code_version']}`, polars "
        f"{a['provenance']['polars']}, python {a['provenance']['python']}."
    )
    _atomic_write_text(path, "\n".join(lines) + "\n")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def run(args: argparse.Namespace) -> int:
    if not args.panel.exists():
        raise ValueError(
            f"panel not found: {args.panel}; build it with "
            "scripts/build_copy_trade_panel.py before auditing markouts"
        )
    panel = pl.read_parquet(args.panel)

    if args.from_feasibility:
        event_frame = Path(config.TRADER_TAPE_EVENTS_PATH)
        if not event_frame.exists():
            raise ValueError(
                f"event frame not found: {event_frame}; it is the trader-tape "
                "event cache (see docs/DATA_REGISTER.md)"
            )
        signals, counters, exit_by_key, fill_ticket_ties = replay_from_feasibility(
            args.delay_seconds, event_frame
        )
        counters_source = "engine_parity"
        exit_map_source = "engine_trade_exit_ts"
        signals_path = args.signals
        if not signals_path.exists():
            _atomic_write_parquet(signals_path, signals)
    else:
        if not args.signals.exists():
            raise ValueError(f"signals not found: {args.signals}")
        signals = pl.read_parquet(args.signals)
        exit_by_key = None
        exit_map_source = "absent"
        fill_ticket_ties = None
        counters = {}
        counters_source = (
            "engine_parity" if "filled" in signals.columns else "replay_first_per_key"
        )

    skips = duplicate_audit.classify_signals(
        signals,
        engine_counters=counters or None,
        exit_by_key=exit_by_key,
    )
    if skips.height == 0:
        raise ValueError("the replay produced no audit rows; check the signal frame")

    with_markouts = duplicate_audit.attach_markouts(skips, panel)
    summary = duplicate_audit.audit_summary(with_markouts)
    artifact = build_artifact(
        signals_path=args.signals,
        signals=signals,
        panel_path=args.panel,
        panel=panel,
        counts=counters,
        counters_source=counters_source,
        exit_map_source=exit_map_source,
        n_exit_keys=len(exit_by_key or {}),
        fill_ticket_ties=fill_ticket_ties,
        delay=args.delay_seconds if args.from_feasibility else None,
        summary=summary,
    )

    _atomic_write_parquet(args.skips, with_markouts)
    _atomic_write_json(args.output, artifact)
    write_note(args.note, artifact)

    print(
        "copy_trade_duplicate_audit: "
        f"filled_first={summary['n_filled_first']} "
        f"skipped={summary['n_skipped']} "
        f"true_duplicate={summary['n_true_duplicate']} "
        f"reentry={summary['n_reentry']} "
        f"artifact={args.output}"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        return run(args)
    except (
        ImportError,
        ValueError,
        KeyError,
        OSError,
        pl.exceptions.PolarsError,
    ) as error:
        print(f"copy_trade_duplicate_audit: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
