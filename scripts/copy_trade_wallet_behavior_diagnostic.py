#!/usr/bin/env python3
"""Read-only wallet-behavior diagnostic for the copy-trade signal set.

Reproduces §3 of
``docs/COPY_TRADE_VOLATILITY_TREND_HANDOFF_2026-12-04.md`` as a deterministic
analysis: for every copy signal, classify the followed wallet's own behaviour
inside the entry delay and after it, then group the copy's **filled** positions
by exit kind with their net/gross PnL, and record the delay move from the
wallet's fill to the copy's entry VWAP.

Research only: no orders, no venue credentials, no profitability claim.  The
tape has no fee column, so fees stay ``null``.  This script never changes the
frozen fixed-grid study or its artifact.

Usage:
    uv run python scripts/copy_trade_wallet_behavior_diagnostic.py
    uv run python scripts/copy_trade_wallet_behavior_diagnostic.py --note-only
"""

from __future__ import annotations

import argparse
import bisect
import importlib.util
import json
import math
import os
import statistics
import sys
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import config
from backend.data.copy_trade import model, sltp
from backend.data.copy_trade.sltp_contracts import ExitSpec, SizingSpec
from backend.data.copy_trade.wallet_behavior import (
    WalletBehavior,
    classify_wallet_behavior,
)

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_EVENT_FRAME = Path(config.TRADER_TAPE_EVENTS_PATH)
DEFAULT_MEMBERSHIP = ROOT / "var" / "factors" / "walkforward_consistency.json"
DEFAULT_PANEL = ROOT / "var" / "cache" / "walkforward" / "panel.parquet"
DEFAULT_OUTPUT = ROOT / "var" / "factors" / "copy_trade_wallet_behavior_diagnostic.json"
DEFAULT_NOTE = ROOT / "var" / "factors" / "copy_trade_wallet_behavior_diagnostic_note.md"
BASE_REGISTRATION = ROOT / "docs" / "copy_trade_feasibility_preregistration_v2_2026-12-03.json"

ARTIFACT_SCHEMA = "copy_trade_wallet_behavior_diagnostic_v1"
HANDOFF_PATH = "docs/COPY_TRADE_VOLATILITY_TREND_HANDOFF_2026-12-04.md"
CLASSES: tuple[str, ...] = ("sold_before_entry", "sold_after_entry", "no_sell")
CANONICAL_EXIT_KINDS: tuple[str, ...] = ("settlement", "wallet_sell", "unresolved")
REFERENCE_DELAY_SECONDS = 30
REFERENCE_LABEL = "30 s Conservative reference"


def _load_sltp():
    """Load the fixed-grid runner so its cohort loader is reused verbatim."""

    path = ROOT / "scripts" / "copy_trade_sizing_sltp.py"
    spec = importlib.util.spec_from_file_location("htf_wallet_behavior_sltp", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


SLTP = _load_sltp()
BASE = SLTP.BASE

BASELINE_EXIT = ExitSpec(stop_bps=None, take_bps=None, fill_model="wallet_only")
BASELINE_SIZING = SizingSpec(mode="fixed_stake")


# ---------------------------------------------------------------------------
# Pure helpers (unit-tested with synthetic frames)
# ---------------------------------------------------------------------------


def _share(count: int, total: int) -> float | None:
    if total <= 0:
        return None
    return round(float(count) / float(total), 6)


def index_by_wallet_token(
    frame: pl.DataFrame,
) -> dict[tuple[str, int], tuple[list[int], list[float]]]:
    """Pre-index trade rows by ``(wallet, token_id)`` in timestamp order.

    The classifier only needs the rows of one instrument, so slicing by key
    turns each of the tens of thousands of classifications into a binary
    search instead of a scan over the whole tape.
    """

    index: dict[tuple[str, int], tuple[list[int], list[float]]] = {}
    if frame.height == 0:
        return index
    ordered = frame.sort(["wallet", "token_id", "timestamp", "exec_price"])
    for wallet, token_id, timestamp, price in zip(
        ordered["wallet"].to_list(),
        ordered["token_id"].to_list(),
        ordered["timestamp"].to_list(),
        ordered["exec_price"].to_list(),
    ):
        key = (str(wallet), int(token_id))
        entry = index.get(key)
        if entry is None:
            index[key] = ([int(timestamp)], [float(price)])
        else:
            entry[0].append(int(timestamp))
            entry[1].append(float(price))
    return index


def _window_rows(
    index: Mapping[tuple[str, int], tuple[list[int], list[float]]],
    wallet: str,
    token_id: int,
    *,
    after_ts: int,
    up_to_ts: int,
) -> list[dict[str, Any]]:
    """Rows with ``after_ts < timestamp <= up_to_ts`` for one instrument."""

    entry = index.get((str(wallet), int(token_id)))
    if entry is None:
        return []
    times, prices = entry
    left = bisect.bisect_right(times, int(after_ts))
    right = bisect.bisect_right(times, int(up_to_ts))
    if right <= left:
        return []
    return [
        {
            "wallet": str(wallet),
            "token_id": int(token_id),
            "timestamp": times[position],
            "exec_price": prices[position],
        }
        for position in range(left, right)
    ]


def classify_rows(
    *,
    buys_index: Mapping[tuple[str, int], tuple[list[int], list[float]]],
    sells_index: Mapping[tuple[str, int], tuple[list[int], list[float]]],
    wallet: str,
    token_id: int,
    signal_ts: int,
    decision_ts: int,
    window_end: int,
    complement_token_id: int | None,
) -> WalletBehavior:
    """Classify one signal using the frozen wave-1 contract over pre-indexed rows."""

    sells = _window_rows(
        sells_index, wallet, token_id, after_ts=signal_ts, up_to_ts=window_end
    )
    buys = _window_rows(
        buys_index, wallet, token_id, after_ts=signal_ts, up_to_ts=decision_ts
    )
    if complement_token_id is not None:
        buys.extend(
            _window_rows(
                buys_index,
                wallet,
                complement_token_id,
                after_ts=signal_ts,
                up_to_ts=decision_ts,
            )
        )
    return classify_wallet_behavior(
        buys=buys,
        sells=sells,
        wallet=str(wallet),
        token_id=int(token_id),
        signal_ts=int(signal_ts),
        decision_ts=int(decision_ts),
        window_end=int(window_end),
        complement_token_id=None
        if complement_token_id is None
        else int(complement_token_id),
    )


def summarise_behaviors(behaviors: Sequence[WalletBehavior]) -> dict[str, Any]:
    """Class counts/shares plus the two diagnostic flags (never filters)."""

    counts = {kind: 0 for kind in CLASSES}
    complement = 0
    added = 0
    for behavior in behaviors:
        counts[behavior.kind] = counts.get(behavior.kind, 0) + 1
        if behavior.reason == "complement_exit_unmodeled":
            complement += 1
        if behavior.added_after_first_buy:
            added += 1
    total = len(behaviors)
    return {
        "signals": total,
        "classes": {
            kind: {"count": int(counts[kind]), "share": _share(counts[kind], total)}
            for kind in CLASSES
        },
        "complement_exit_unmodeled": int(complement),
        "added_after_first_buy": int(added),
    }


def group_filled_positions(
    trades: Sequence[Mapping[str, Any]],
    pnl_by_index: Mapping[int, Mapping[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Group filled positions by exit kind, summing conservative net/gross.

    Unresolved positions are counted but never contribute to net or gross.
    """

    groups: dict[str, dict[str, Any]] = {
        kind: {
            "count": 0,
            "net_usd": None if kind == "unresolved" else 0.0,
            "gross_usd": None if kind == "unresolved" else 0.0,
        }
        for kind in CANONICAL_EXIT_KINDS
    }
    for position, trade in enumerate(trades):
        kind = str(trade["exit_kind"])
        group = groups.setdefault(kind, {"count": 0, "net_usd": 0.0, "gross_usd": 0.0})
        group["count"] = int(group["count"]) + 1
        if kind == "unresolved":
            group["net_usd"] = None
            group["gross_usd"] = None
            continue
        row = pnl_by_index.get(position) or {}
        if not row.get("closed"):
            continue
        group["net_usd"] = round(float(group["net_usd"] or 0.0) + float(row["net"]), 6)
        group["gross_usd"] = round(
            float(group["gross_usd"] or 0.0) + float(row["gross"]), 6
        )
    return groups


def delay_move_stats(trades: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Mean/median absolute move from the wallet fill to the copy entry VWAP."""

    moves: list[float] = []
    for trade in trades:
        bps = trade.get("delay_bps")
        if bps is None:
            continue
        fraction = abs(float(bps)) / 10_000.0
        if math.isfinite(fraction):
            moves.append(fraction)
    if not moves:
        return {"mean_abs_fraction": None, "median_abs_fraction": None, "n": 0}
    return {
        "mean_abs_fraction": round(math.fsum(moves) / len(moves), 6),
        "median_abs_fraction": round(statistics.median(moves), 6),
        "n": len(moves),
    }


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------


def condition_code_map(cohorts: Mapping[str, Any]) -> dict[str, int]:
    """``condition_id -> token code`` from the cohort signals (``token_id // 2``)."""

    codes: dict[str, int] = {}
    for cohort in cohorts.values():
        frame = cohort.signals
        if frame.height == 0:
            continue
        for condition_id, token_id in zip(
            frame["condition_id"].to_list(), frame["token_id"].to_list()
        ):
            key = str(condition_id)
            code = int(token_id) // 2
            previous = codes.get(key)
            if previous is not None and previous != code:
                raise ValueError(
                    f"inconsistent token code for condition {key}: "
                    f"{previous} != {code}"
                )
            codes[key] = code
    return codes


def load_wallet_trades(
    *,
    event_frame: Path,
    wallets: Sequence[str],
    codes: Mapping[str, int],
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Load the copied wallets' BUY and SELL rows with the study's token ids."""

    columns = list(model.EVENT_COLUMNS)
    raw = (
        pl.scan_parquet(event_frame)
        .select(columns)
        .filter(
            pl.col("wallet").is_in(list(wallets))
            & pl.col("side").is_in(["BUY", "SELL"])
        )
        .collect()
    )
    prepared = model.prepare_events(raw)
    if prepared.height == 0:
        empty = prepared
        return empty, empty
    prepared = prepared.with_columns(
        pl.col("condition_id")
        .replace_strict(codes, default=-1, return_dtype=pl.Int32)
        .alias("condition_code")
    ).with_columns(
        (
            pl.col("condition_code") * 2
            + pl.when(pl.col("token_symbol") == "NO")
            .then(1)
            .otherwise(0)
            .cast(pl.Int32)
        )
        .cast(pl.Int32)
        .alias("token_id")
    )
    prepared = prepared.filter(pl.col("token_id") >= 0)
    return (
        prepared.filter(pl.col("side") == "BUY"),
        prepared.filter(pl.col("side") == "SELL"),
    )


# ---------------------------------------------------------------------------
# Artifact
# ---------------------------------------------------------------------------


def build_settings() -> dict[str, Any]:
    return {
        "delays": [model.BAND_DELAY_LABELS[delay] for delay in model.BAND_DELAYS],
        "delay_seconds": list(model.BAND_DELAYS),
        "reference_label": REFERENCE_LABEL,
        "reference_delay_seconds": REFERENCE_DELAY_SECONDS,
        "sizing": {
            "mode": BASELINE_SIZING.mode,
            "fixed_stake_usd": float(BASELINE_SIZING.fixed_stake_usd),
            "max_position_fraction": float(BASELINE_SIZING.max_position_fraction),
            "signal_notional_fraction": float(
                BASELINE_SIZING.signal_notional_fraction
            ),
        },
        "baseline_exit": {
            "profile": "conservative",
            "fill_model": BASELINE_EXIT.fill_model,
            "stop_bps": BASELINE_EXIT.stop_bps,
            "take_bps": BASELINE_EXIT.take_bps,
            "fill_timing": "next print strictly after the decision second",
        },
        "classification_window": {
            "sold_before_entry": "(signal_ts, decision_ts]",
            "sold_after_entry": "(decision_ts, window_end]",
            "no_sell": "no same-token wallet sell in (signal_ts, window_end]",
            "complement": "buy of token_id ^ 1 in (signal_ts, decision_ts] is "
            "recorded, not modelled as an exit",
            "added_after_first_buy": "same-token buy in (signal_ts, decision_ts]",
        },
        "fees": "not available: the tape has no fee or rebate column",
    }


def assemble_artifact(
    *,
    data: dict[str, Any],
    settings: dict[str, Any],
    cohorts: dict[str, Any],
    diagnostics: dict[str, Any],
) -> dict[str, Any]:
    return {
        "schema": ARTIFACT_SCHEMA,
        "handoff": {
            "document": HANDOFF_PATH,
            "section": "6",
            "title": "wallet-behavior diagnostic",
        },
        "data": data,
        "settings": settings,
        "cohorts": cohorts,
        "diagnostics": diagnostics,
        "provenance": {
            "script": "scripts/copy_trade_wallet_behavior_diagnostic.py",
            "git_sha": config.code_version(),
        },
    }


# ---------------------------------------------------------------------------
# Note
# ---------------------------------------------------------------------------


def _pct(value: Any) -> str:
    if value is None:
        return "n/a"
    return f"{100.0 * float(value):.2f}%"


def _money(value: Any) -> str:
    if value is None:
        return "n/a"
    return f"{float(value):,.2f}"


def render_note(artifact: Mapping[str, Any]) -> str:
    """Render the compact note from the artifact only (no clock, no trade rows)."""

    settings = artifact.get("settings") or {}
    cohorts = artifact.get("cohorts") or {}
    lines: list[str] = []
    lines.append("# Copy-trade wallet-behavior diagnostic (2026-12-04)")
    lines.append("")
    lines.append(
        "> **Research diagnostic, not a verdict.** Read-only classification of "
        "what the followed wallet did around each copy signal. Not a "
        "profitability, significance, effectiveness or tradeability claim. "
        "Fees are **not available** in the tape; every net figure is "
        "`net_usd` excluding fees, and unresolved positions never contribute "
        "to net."
    )
    lines.append("")
    lines.append(
        "- Handoff: "
        f"`{(artifact.get('handoff') or {}).get('document', 'n/a')}` "
        f"§{(artifact.get('handoff') or {}).get('section', 'n/a')}."
    )
    lines.append(
        "- Baseline: wallet-only exit, `conservative` profile, fixed stake "
        f"${float((settings.get('sizing') or {}).get('fixed_stake_usd', 0)):,.0f}. "
        "The classification itself is profile-free."
    )
    lines.append(
        "- Shares are of all signals in the cohort/delay; `complement` and "
        "`added` are diagnostic flags, never entry filters."
    )
    lines.append("")
    for cohort_id in ("A", "B"):
        cohort = cohorts.get(cohort_id)
        if not cohort:
            continue
        suffix = (
            " — hindsight set, not a tradeable selector"
            if cohort.get("hindsight")
            else ""
        )
        lines.append(f"## Cohort {cohort_id}{suffix}")
        lines.append("")
        if not cohort.get("hindsight"):
            lines.append(f"- {cohort.get('label', '')}")
        lines.append(f"- Signals: {int(cohort.get('signals_total', 0)):,}.")
        lines.append("")
        lines.append(
            "| Delay | Sold before | Sold after | No sell | Complement | Added | "
            "Filled | Delay move mean / median (n) |"
        )
        lines.append("|---|---:|---:|---:|---:|---:|---:|---|")
        for block in cohort.get("delays") or []:
            classes = block.get("classes") or {}
            move = block.get("delay_move") or {}
            filled = sum(
                int(cell.get("count", 0))
                for cell in (block.get("filled_positions") or {}).values()
            )
            lines.append(
                "| {} | {} | {} | {} | {:,} | {:,} | {:,} | {} / {} ({:,}) |".format(
                    block.get("delay", "n/a"),
                    _pct((classes.get("sold_before_entry") or {}).get("share")),
                    _pct((classes.get("sold_after_entry") or {}).get("share")),
                    _pct((classes.get("no_sell") or {}).get("share")),
                    int(block.get("complement_exit_unmodeled", 0)),
                    int(block.get("added_after_first_buy", 0)),
                    filled,
                    _pct(move.get("mean_abs_fraction")),
                    _pct(move.get("median_abs_fraction")),
                    int(move.get("n", 0)),
                )
            )
        lines.append("")
        lines.append("### Filled positions by exit kind (wallet-only baseline)")
        lines.append("")
        lines.append("| Delay | Exit kind | Count | Net excl fees (USD) | Gross (USD) |")
        lines.append("|---|---|---:|---:|---:|")
        for block in cohort.get("delays") or []:
            for kind, cell in (block.get("filled_positions") or {}).items():
                lines.append(
                    "| {} | {} | {:,} | {} | {} |".format(
                        block.get("delay", "n/a"),
                        kind,
                        int(cell.get("count", 0)),
                        _money(cell.get("net_usd")),
                        _money(cell.get("gross_usd")),
                    )
                )
        lines.append("")
    lines.append("## What this does not say")
    lines.append("")
    lines.append(
        "- It does not say the wallet, the copy, or any exit kind is profitable "
        "or that a filter would improve a result."
    )
    lines.append(
        "- A complement buy or a sell after the copy entry is recorded as an "
        "exit the copy cannot yet mirror; neither is treated as an entry filter."
    )
    lines.append(
        "- Fees are unavailable, so every net figure excludes fees. Unresolved "
        "positions are counted and excluded from net, never zeroed into it."
    )
    lines.append("")
    return "\n".join(lines) + "\n"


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
        json.dumps(payload, sort_keys=True, indent=2, allow_nan=False) + "\n",
    )


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


def _cohort_block(
    cohort_id: str,
    cohort: Any,
    *,
    buys_index: Mapping[tuple[str, int], tuple[list[int], list[float]]],
    sells_index: Mapping[tuple[str, int], tuple[list[int], list[float]]],
) -> tuple[dict[str, Any], dict[str, Any]]:
    signals = cohort.signals
    wallets = signals["wallet"].to_list()
    token_ids = [int(value) for value in signals["token_id"].to_list()]
    timestamps = [int(value) for value in signals["timestamp"].to_list()]
    window_ends = [int(value) for value in signals["window_end"].to_list()]

    delay_blocks: list[dict[str, Any]] = []
    counters: dict[str, Any] = {}
    for delay in model.BAND_DELAYS:
        behaviors = [
            classify_rows(
                buys_index=buys_index,
                sells_index=sells_index,
                wallet=wallets[position],
                token_id=token_ids[position],
                signal_ts=timestamps[position],
                decision_ts=timestamps[position] + delay,
                window_end=window_ends[position],
                complement_token_id=token_ids[position] ^ 1,
            )
            for position in range(signals.height)
        ]
        summary = summarise_behaviors(behaviors)

        cohort.prints.reset()
        result = sltp.simulate(
            signals=cohort.signal_frame,
            prints=cohort.prints,
            sells=cohort.sells,
            price_paths=cohort.paths,
            sizing=BASELINE_SIZING,
            exit_spec=BASELINE_EXIT,
            delay_s=delay,
            profiles=("conservative",),
            collect_trades=True,
        )
        trades = result["trades"]
        pnl_by_index = result["profiles"]["conservative"]["_trade_rows"]
        counters[f"{cohort_id}|{delay}s"] = result["counters"]
        delay_blocks.append(
            {
                "delay": model.BAND_DELAY_LABELS[delay],
                "delay_seconds": delay,
                **summary,
                "filled_positions": group_filled_positions(trades, pnl_by_index),
                "delay_move": delay_move_stats(trades),
            }
        )
        print(
            f"  {cohort_id} {delay}s: {summary['signals']} signals, "
            f"{len(trades)} filled",
            file=sys.stderr,
            flush=True,
        )

    return (
        {
            "id": cohort_id,
            "label": cohort.label,
            "hindsight": bool(cohort.hindsight),
            "signals_total": int(signals.height),
            "signals_by_decision_month": cohort.by_month(),
            "delays": delay_blocks,
        },
        counters,
    )


def _display_path(path: Path) -> str:
    """A deterministic provenance path: repo-relative, else just the name."""

    candidate = Path(path)
    try:
        return candidate.relative_to(ROOT).as_posix()
    except ValueError:
        return candidate.name


def run(args: argparse.Namespace) -> int:
    spec, _digest = BASE.load_preregistration(BASE_REGISTRATION)
    versions = BASE.validate_versions(
        spec=spec,
        event_frame=args.event_frame,
        membership_path=args.membership,
        panel_path=args.panel,
        tape_path=Path(config.FOOTBALL_TAPE),
    )
    for key in (
        "event_frame_path",
        "membership_path",
        "panel_path",
        "settlement_path",
    ):
        versions[key] = _display_path(Path(versions[key]))
    cohorts, data_counts = SLTP.load_cohorts(
        event_frame=args.event_frame,
        membership_path=args.membership,
    )
    codes = condition_code_map(cohorts)
    wallets = sorted(
        {wallet for cohort in cohorts.values() for wallet in cohort.wallets}
    )
    buys, sells = load_wallet_trades(
        event_frame=args.event_frame, wallets=wallets, codes=codes
    )
    buys_index = index_by_wallet_token(buys)
    sells_index = index_by_wallet_token(sells)
    del buys, sells

    cohort_blocks: dict[str, Any] = {}
    counters: dict[str, Any] = {}
    for cohort_id in ("A", "B"):
        block, cohort_counters = _cohort_block(
            cohort_id,
            cohorts[cohort_id],
            buys_index=buys_index,
            sells_index=sells_index,
        )
        cohort_blocks[cohort_id] = block
        counters.update(cohort_counters)

    artifact = assemble_artifact(
        data={**versions, "counts": data_counts},
        settings=build_settings(),
        cohorts=cohort_blocks,
        diagnostics={
            "counts": data_counts,
            "counters": counters,
            "fees": "not available: the tape has no fee or rebate column",
            "wall_time": "not recorded: the artifact is deterministic",
            "warnings": [
                "fees_usd stays null: the tape has no fee or rebate column",
                "complement_exit_unmodeled is recorded, never modelled as an exit",
                "added_after_first_buy is a diagnostic flag, not a filter",
                "unresolved exits are counted and excluded from net, not zeroed",
                "Cohort B is a hindsight set, not a tradeable selector",
            ],
        },
    )
    _atomic_write_json(args.output, artifact)
    _atomic_write_text(args.note, render_note(artifact))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--event-frame", type=Path, default=DEFAULT_EVENT_FRAME)
    parser.add_argument("--membership", type=Path, default=DEFAULT_MEMBERSHIP)
    parser.add_argument("--panel", type=Path, default=DEFAULT_PANEL)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--note", type=Path, default=DEFAULT_NOTE)
    parser.add_argument("--note-only", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.note_only:
            artifact = json.loads(args.output.read_text(encoding="utf-8"))
            if artifact.get("schema") != ARTIFACT_SCHEMA:
                raise ValueError(
                    f"artifact schema is {artifact.get('schema')!r}, "
                    f"expected {ARTIFACT_SCHEMA!r}"
                )
            _atomic_write_text(args.note, render_note(artifact))
            print(f"copy_trade_wallet_behavior_diagnostic: note={args.note}")
            return 0
        run(args)
    except (ValueError, KeyError, OSError, pl.exceptions.PolarsError) as error:
        print(f"copy_trade_wallet_behavior_diagnostic: {error}", file=sys.stderr)
        return 2
    print(
        "copy_trade_wallet_behavior_diagnostic: "
        f"artifact={args.output} note={args.note}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
