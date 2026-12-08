#!/usr/bin/env python3
"""Bounded stage profiler for the copy-trade simulation pipeline.

Measures how long each existing stage of the copy-trade replay takes on a given
event tape, without re-implementing any of it.  The runner loads through
:func:`scripts.copy_trade_feasibility.load_events`, builds the real
``PrintIndex`` / ``SellIndex`` / ``PricePathIndex``, runs bounded window
lookups and bounded exit scans, and finally feeds the synthetic trade rows
produced by those scans through :func:`backend.data.copy_trade.portfolio.build_report`.

Diagnostic only: no order, no venue credential, and no profitability,
effectiveness or tradeability claim.  The artifact records measured seconds,
the tape's byte count and SHA-256, the checkout's git SHA, and nothing that
changes between two identical runs on the same host: no timestamp, no hostname,
no elapsed wall-clock date.

On the ``load_events`` stage: :func:`scripts.copy_trade_feasibility.load_events`
already returns prepared frames (``prepare_events`` plus ``add_token_ids`` run
inside it), so the tape scan and the preparation are one measured component.
There is deliberately no separate preparation stage, because no pipeline
performs one.

On the ``portfolio_report`` stage: the trade rows are a *profiling harness*, not
a backtest.  Each row is built from a real exit decision produced by
``scan_exit`` over real tape prints, sized at a fixed ``ENTRY_NOTIONAL_USD`` per
trade, so ``realized_net_usd = shares * (exit_price - entry_price)`` where
``shares = ENTRY_NOTIONAL_USD / entry_price``.  The resulting report measures
the cost of ``build_report``; its numbers are not a strategy result and must
never be read as one.

Usage:
    uv run python scripts/copy_trade_profile.py --events <parquet> --sample 500
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import platform
import subprocess
import sys
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import polars as pl

from backend.data.copy_trade import model, portfolio
from backend.data.copy_trade.exits import scan_exit
from backend.data.copy_trade.sltp import PricePathIndex
from backend.data.copy_trade.sltp_contracts import ExitSpec

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = "copy_trade_profile.v1"
DEFAULT_SAMPLE = 500
DEFAULT_OUTPUT = ROOT / "var" / "benchmarks" / "copy_trade_profile.json"

#: Frozen stage order: every stage is present in the artifact, always.
#:
#: ``load_events`` covers the whole event read: the bounded SELL-wallet scan
#: plus :func:`scripts.copy_trade_feasibility.load_events`, which already runs
#: ``prepare_events`` and ``add_token_ids`` on the frames it returns.  There is
#: no separate preparation stage, because no pipeline performs one.
STAGES: tuple[str, ...] = (
    "load_events",
    "print_index",
    "sell_index",
    "price_path_index",
    "window_lookups",
    "exit_scans",
    "portfolio_report",
)

#: Profiling-harness sizing constant, not a strategy parameter.  It only sets
#: the scale of the synthetic trade rows handed to ``build_report``.
ENTRY_NOTIONAL_USD = 1_000.0

#: Stop level used by the bounded exit scans (20% below the entry print).
PROFILE_STOP_FRACTION = 0.2

_POLARS_ERROR = getattr(pl, "exceptions", pl).PolarsError


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


#: Reuse the feasibility runner's event loader unchanged.
FEASIBILITY = _load_module(
    "htf_profile_feasibility", ROOT / "scripts" / "copy_trade_feasibility.py"
)


@contextmanager
def _stage(stages: list[dict[str, Any]], name: str) -> Iterator[None]:
    """Time one block with a monotonic clock and append its artifact row."""

    start = time.perf_counter()
    try:
        yield
    finally:
        stages.append({"stage": name, "seconds": round(time.perf_counter() - start, 9)})


def _sell_wallets(events_path: Path, sample: int) -> list[str]:
    """Wallets named by the first ``sample`` SELL rows, in tape order.

    ``load_events`` needs the copied wallets before it can filter, so this
    bounded projection runs first and is charged to the ``load_events`` stage:
    it is part of the same file read, not a hidden extra cost.
    """

    frame = (
        pl.scan_parquet(events_path)
        .select("wallet", "side")
        .filter(pl.col("side") == "SELL")
        .head(sample)
        .collect()
    )
    return frame["wallet"].unique(maintain_order=True).to_list()


def _environment() -> dict[str, Any]:
    """Host facts that are stable across identical runs, and nothing else."""

    return {
        "python": platform.python_version(),
        "platform": platform.system().lower(),
        "cpu_count": int(os.cpu_count() or 0),
    }


def _display_path(path: Path) -> str:
    """Repository-relative when the file lives inside it, else the path as given."""

    candidate = Path(path)
    try:
        return candidate.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return str(candidate)


def _tape_inputs(path: Path) -> dict[str, Any]:
    """Byte count and SHA-256 of the tape, streamed in bounded 1 MiB chunks."""

    digest = hashlib.sha256()
    total = 0
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
            total += len(chunk)
    return {"events_bytes": total, "events_sha256": digest.hexdigest()}


def _code_version() -> dict[str, Any]:
    """The checkout's HEAD, or ``null`` when git cannot answer for it."""

    try:
        completed = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return {"git_sha": None}
    sha = completed.stdout.strip()
    return {"git_sha": sha or None}


def run_profile(*, events_path: Path, sample: int = DEFAULT_SAMPLE) -> dict[str, Any]:
    """Profile every stage once, bounded by ``sample``, and return the artifact."""

    stages: list[dict[str, Any]] = []
    buys: pl.DataFrame
    sells: pl.DataFrame
    n_conditions = 0

    with _stage(stages, "load_events"):
        wallets = _sell_wallets(events_path, sample)
        # ``load_events`` prepares the frames itself (``prepare_events`` plus
        # ``add_token_ids``); the profiler must not prepare them a second time.
        buys, sells, n_conditions, _unusable_buys, _unusable_sells = (
            FEASIBILITY.load_events(event_frame=events_path, wallets=wallets)
        )

    with _stage(stages, "print_index"):
        # A tape with no usable BUY print never reaches this line: the loader
        # rejects it, so the empty case is not a stage the artifact can hold.
        prints = model.PrintIndex(buys)

    with _stage(stages, "sell_index"):
        # A tape with no copied-wallet sells builds an empty index; that is a
        # real measurement of the empty case, not a skipped stage.
        model.SellIndex(sells)

    with _stage(stages, "price_path_index"):
        paths = PricePathIndex(prints)

    tokens = paths.token_ids()
    token_count = len(tokens)
    first_ts = int(prints.times[0]) if prints.times.size else 0
    last_ts = int(prints.times[-1]) + 1 if prints.times.size else 0

    with _stage(stages, "window_lookups"):
        for token_id in tokens[:sample]:
            prints.window_before(token_id, since_ts=first_ts, until_ts=last_ts)

    exit_spec = ExitSpec(
        stop_bps=int(PROFILE_STOP_FRACTION * 10_000),
        take_bps=None,
        fill_model="first_fill_past",
    )
    decisions: list[dict[str, Any]] = []

    with _stage(stages, "exit_scans"):
        for token_id in tokens[:sample]:
            path = paths.path(token_id, after_ts=first_ts - 1, end_ts=last_ts)
            if path is None or not len(path.prices):
                # No print in the window: no path, no fabricated one.
                continue
            entry_ts = int(path.times[0])
            entry_price = float(path.prices[0])
            decision = scan_exit(
                price_path=path,
                entry_fill_ts=entry_ts,
                stop_price=entry_price * (1.0 - PROFILE_STOP_FRACTION),
                take_price=None,
                wallet_sell=None,
                settlement_price=None,
                settlement_known=False,
                evaluation_end=last_ts,
                spec=exit_spec,
            )
            if decision.fill_price is None:
                continue
            decisions.append(
                {
                    "token_id": token_id,
                    "entry_ts": entry_ts,
                    "entry_price": entry_price,
                    "exit_ts": int(decision.fill_ts or entry_ts),
                    "exit_price": float(decision.fill_price),
                    "exit_kind": str(decision.kind),
                }
            )

    with _stage(stages, "portfolio_report"):
        trade_rows = [_trade_row(index, row) for index, row in enumerate(decisions)]
        portfolio.build_report(trade_rows)

    return {
        "schema": SCHEMA,
        "events_path": _display_path(events_path),
        "sample": int(sample),
        "inputs": _tape_inputs(events_path),
        "code_version": _code_version(),
        "environment": _environment(),
        "stages": stages,
        "counts": {
            "prints": int(buys.height),
            "sells": int(sells.height),
            "conditions": int(n_conditions),
            "tokens": int(token_count),
            "trades": len(trade_rows),
        },
    }


def _trade_row(index: int, decision: dict[str, Any]) -> dict[str, Any]:
    """One harness trade row from a measured exit decision (see module docstring)."""

    entry_price = float(decision["entry_price"])
    shares = ENTRY_NOTIONAL_USD / entry_price
    return {
        "trade_index": index,
        "entry_ts": int(decision["entry_ts"]),
        "exit_ts": int(decision["exit_ts"]),
        "entry_cost_usd": ENTRY_NOTIONAL_USD,
        "realized_net_usd": shares * (float(decision["exit_price"]) - entry_price),
        "exit_kind": str(decision["exit_kind"]),
        "wallet": "profile",
        "token_id": str(decision["token_id"]),
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="copy_trade_profile.py",
        description="Measure every copy-trade replay stage once on an event tape.",
    )
    parser.add_argument(
        "--events",
        required=True,
        type=Path,
        help="event parquet to read (no default, no fallback)",
    )
    parser.add_argument(
        "--sample",
        type=int,
        default=DEFAULT_SAMPLE,
        help=f"bound on every sampled loop (default {DEFAULT_SAMPLE})",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help="artifact path (default var/benchmarks/copy_trade_profile.json)",
    )
    return parser


def _fail(message: str) -> int:
    sys.stderr.write(f"copy_trade_profile: {message}\n")
    return 2


def _write(path: Path, artifact: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(artifact, indent=2, sort_keys=False) + "\n"
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(payload, encoding="utf-8")
    temporary.replace(path)


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exit_error:  # argparse already wrote its own message
        return int(exit_error.code or 0)

    if args.sample < 1:
        return _fail("--sample must be >= 1")

    events = Path(args.events)
    if not events.is_file():
        return _fail(f"cannot read events: {events}")
    output = Path(args.output)
    artifact: dict[str, Any] | None = None
    try:
        artifact = run_profile(events_path=events, sample=int(args.sample))
        _write(output, artifact)
    except (OSError, ValueError, _POLARS_ERROR):
        # A missing, corrupt or unusable tape and an unwritable output are bad
        # arguments, not crashes: one line on stderr and exit 2, never a
        # traceback.
        if artifact is None:
            return _fail(f"cannot read events: {events}")
        return _fail(f"cannot write artifact: {output}")

    stages = artifact["stages"]
    sys.stdout.write(f"copy_trade_profile: {len(stages)} stages -> {output}\n")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
