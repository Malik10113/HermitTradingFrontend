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
counters, recovers the exact signal row behind every trade, then hands both to
:func:`backend.data.copy_trade.duplicate_audit.classify_signals`.

Research only: no orders, no venue credentials, no profitability claim.

Exit codes: 0 success (including an audit with zero rows: an empty window is
data, not a validation failure); 2 any validation/import/IO failure printed as
one stderr line.  ``argparse`` usage errors also exit 2 but print the usual
usage block; an unexpected exception is not caught and exits 1 with a
traceback.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import io
import json
import os
import sys
from collections import Counter
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import polars as pl

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend import config
from backend.data.copy_trade import duplicate_audit, model

SCHEMA = duplicate_audit.SCHEMA
DEFAULT_PANEL = ROOT / "var" / "research" / "copy_trade_panel.parquet"
DEFAULT_MEMBERSHIP = ROOT / "var" / "factors" / "walkforward_consistency.json"
DEFAULT_OUTPUT = ROOT / "var" / "factors" / "copy_trade_duplicate_audit.json"
DEFAULT_NOTE = ROOT / "var" / "factors" / "copy_trade_duplicate_audit_note.md"
DEFAULT_SKIPS = ROOT / "var" / "factors" / "copy_trade_duplicate_audit_skips.parquet"
DEFAULT_SIGNALS = ROOT / "var" / "factors" / "copy_trade_duplicate_audit_signals.parquet"
DEFAULT_DELAY = model.PRIMARY_DELAY_SECONDS

LIMITATIONS: tuple[str, ...] = (
    "Panel keys (wallet, token_id, timestamp, exec_price, cost_usd) are not "
    "unique; duplicated keys are reported as match_quality=ambiguous and their "
    "markout stays null. Both values are keyed because the panel row is the "
    "wallet's own print, not the engine's copy fill.",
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
    parser.add_argument(
        "--membership",
        type=Path,
        default=DEFAULT_MEMBERSHIP,
        help=(
            "membership artifact the replay reads: it replays the panel "
            "builder's wallet union (every membership variant + Cohort B), a "
            "superset of the feasibility run's consistency_primary union"
        ),
    )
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


def _load_panel_builder() -> Any:
    """The panel builder owns the wallet-union rule the audit must replay."""

    path = ROOT / "scripts" / "build_copy_trade_panel.py"
    spec = importlib.util.spec_from_file_location("htf_copy_trade_panel_audit", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot import the panel builder at {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    if not hasattr(module, "load_wallet_set"):
        raise ImportError(f"the panel builder at {path} has no 'load_wallet_set'")
    return module


def universe_wallets(membership_path: Path) -> list[str]:
    """The panel builder's wallet union: every membership variant + Cohort B.

    This is deliberately **wider** than the feasibility run, which loads only
    ``memberships["consistency_primary"]`` plus Cohort B
    (``scripts/copy_trade_feasibility.py``).  It has to be: the panel is built
    from this union and the audit joins the panel on ``token_id``, so replaying
    a narrower set would drop sell-only conditions and shift every later
    integer ``token_id``.  :func:`assert_primary_wallets_covered` proves the
    feasibility universe is a subset of this one, and
    :func:`assert_panel_token_mapping` proves every panel condition maps
    identically, so the wider replay still covers the feasibility run's
    conditions.
    """

    return list(_load_panel_builder().load_wallet_set(membership_path))


def assert_primary_wallets_covered(
    wallets: list[str], membership_path: Path
) -> None:
    """Require the feasibility loader's wallet union inside the replay's.

    The feasibility run reads ``memberships["consistency_primary"]``; the
    replay reads the panel builder's wider union.  Same event file and a wallet
    superset means the replay's condition universe is a superset of the
    feasibility run's, which is what lets the parity counters and the panel
    join describe the same token ids.  No event scan: the membership JSON is
    the whole check.
    """

    document = json.loads(membership_path.read_text(encoding="utf-8"))
    memberships = document.get("memberships")
    if not isinstance(memberships, dict) or "consistency_primary" not in memberships:
        raise ValueError(
            f"membership artifact has no 'consistency_primary' variant: "
            f"{membership_path}"
        )
    primary = memberships["consistency_primary"]
    groups = list(primary.values()) if isinstance(primary, dict) else [primary]
    primary_wallets = {
        str(wallet).strip().lower()
        for group in groups
        if isinstance(group, (list, tuple))
        for wallet in group
        if str(wallet).strip()
    } | {str(wallet).strip().lower() for wallet in model.COHORT_B_WALLETS}
    missing = primary_wallets - {str(wallet).strip().lower() for wallet in wallets}
    if missing:
        raise ValueError(
            "the replay's wallet union does not cover the feasibility run's "
            f"consistency_primary union: {len(missing)} wallets missing "
            f"(e.g. {sorted(missing)[:3]})"
        )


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
    signals: pl.DataFrame,
    trades: list[dict[str, Any]],
    *,
    fill_rows: dict[int, dict[str, Any]] | None = None,
) -> pl.DataFrame:
    """Attach the engine's fill decision and fill values to the signal frame.

    ``fill_rows`` is the exact map from signal row index to the engine trade that
    row produced (see :func:`simulate_with_fill_rows`).  It is the only exact
    answer when a ticket is shared by several signals: the engine may miss or
    cap the first row of a tie and fill a later one, so matching trades to
    tickets and crediting the earliest row would move ``seen`` two rows too
    early.  Without ``fill_rows`` the function falls back to ticket matching in
    frame order and raises if a fill ticket is tied, rather than guess.
    """

    if signals.height == 0:
        # No signal can fill, so the annotation is a typed zero-row frame.  The
        # generic path below would build ``_signal_row`` from an empty UInt32
        # index and a Null annotation column, and Polars rejects that join.
        return signals.with_columns(
            pl.Series("filled", [], dtype=pl.Boolean),
            pl.Series("fill_exec_price", [], dtype=pl.Float64),
            pl.Series("fill_shares", [], dtype=pl.Float64),
            pl.Series("fill_cost_usd", [], dtype=pl.Float64),
        )

    frame = signals.with_row_index("_signal_row")
    row_keys = [int(row) for row in frame["_signal_row"].to_list()]
    if fill_rows is not None:
        n_rows = frame.height
        if len(fill_rows) != len(trades):
            raise ValueError(
                "fill_rows and trades disagree: "
                f"{len(fill_rows)} rows for {len(trades)} engine fills"
            )
        filled = [False] * n_rows
        fill_exec_price: list[float | None] = [None] * n_rows
        fill_shares: list[float | None] = [None] * n_rows
        fill_cost_usd: list[float | None] = [None] * n_rows
        for index, trade in fill_rows.items():
            if not 0 <= index < n_rows:
                raise ValueError(f"engine fill row {index} is outside the signal frame")
            filled[index] = True
            fill_exec_price[index] = float(trade["raw_entry"])
            fill_shares[index] = float(trade["shares"])
            fill_cost_usd[index] = float(trade["entry_cost_usd"])
    else:
        remaining: Counter[tuple[str, int, int, str]] = Counter(
            _trade_ticket(trade) for trade in trades
        )
        values = {_trade_ticket(trade): trade for trade in trades}
        ticket_counts = Counter(
            _signal_ticket(row) for row in frame.iter_rows(named=True)
        )
        for trade in trades:
            if ticket_counts[_trade_ticket(trade)] > 1:
                raise ValueError(
                    "an engine fill ticket is shared by several signals; pass "
                    "fill_rows from simulate_with_fill_rows instead of guessing"
                )
        tickets_by_row = {
            int(row["_signal_row"]): _signal_ticket(row)
            for row in frame.iter_rows(named=True)
        }
        filled = []
        fill_exec_price = []
        fill_shares = []
        fill_cost_usd = []
        for index in row_keys:
            key = tickets_by_row[index]
            if remaining[key] > 0:
                remaining[key] -= 1
                trade = values[key]
                filled.append(True)
                fill_exec_price.append(float(trade["raw_entry"]))
                fill_shares.append(float(trade["shares"]))
                fill_cost_usd.append(float(trade["entry_cost_usd"]))
            else:
                filled.append(False)
                fill_exec_price.append(None)
                fill_shares.append(None)
                fill_cost_usd.append(None)
        leftovers = sum(remaining.values())
        if leftovers:
            raise ValueError(
                f"{leftovers} engine fills could not be attributed to a signal row"
            )

    annotations = pl.DataFrame(
        {
            "_signal_row": row_keys,
            "filled": filled,
            "fill_exec_price": fill_exec_price,
            "fill_shares": fill_shares,
            "fill_cost_usd": fill_cost_usd,
        },
        schema_overrides={
            "fill_exec_price": pl.Float64,
            "fill_shares": pl.Float64,
            "fill_cost_usd": pl.Float64,
        },
    )
    joined = frame.join(
        annotations, on="_signal_row", how="left", maintain_order="left"
    ).drop("_signal_row")
    if joined.height != frame.height:
        raise ValueError(
            "the fill annotation join changed the row count: "
            f"{frame.height} -> {joined.height}"
        )
    if not joined.select(["wallet", "timestamp", "token_id", "signal_price"]).equals(
        frame.select(["wallet", "timestamp", "token_id", "signal_price"])
    ):
        raise ValueError("the fill annotation join reordered the signal frame")
    return joined


#: Separator used to tag a signal row inside ``token_symbol`` for one engine run.
#: ``YES``/``NO`` never contain it, and the engine copies the field verbatim onto
#: each trade while never using it in a fill decision.
_ROW_TAG_SEPARATOR = "\x1f"


def simulate_with_fill_rows(
    signals: pl.DataFrame,
    *,
    prints: Any,
    sells: Any,
    delay: int | None,
) -> tuple[list[dict[str, Any]], dict[str, int], dict[int, dict[str, Any]]]:
    """Run ``model.simulate_fills`` and recover the exact filling signal row.

    The engine appends ``seen`` at the signal that actually filled, so the audit
    must know *which* signal a trade came from even when several signals share a
    ticket.  The engine carries ``token_symbol`` onto every trade and never reads
    it during a fill decision, so each row is temporarily tagged with its index;
    the tag is removed from the trade before it is returned.  One engine pass
    yields the trades, the counters and the exact row map: no print walk is
    re-implemented and no fill order is assumed.
    """

    if signals.height == 0:
        # Zero signals: the engine produced no fills and skipped nothing, so the
        # counters are zero by construction rather than by an engine pass.  The
        # runner marks counters.source ``empty_signals_zero``, never
        # ``engine_parity``.
        return [], {"filled": 0, "duplicate_position": 0}, {}
    tags = [
        f"{index}{_ROW_TAG_SEPARATOR}{symbol}"
        for index, symbol in enumerate(signals["token_symbol"].to_list())
    ]
    tagged = signals.with_columns(
        pl.Series("token_symbol", tags, dtype=pl.String)
    )
    trades = model.simulate_fills(
        tagged,
        prints=prints,
        sells=sells,
        delay=delay,
    )
    counters = (
        trades.pop()["__counters__"]
        if trades and "__counters__" in trades[-1]
        else {}
    )
    fill_rows: dict[int, dict[str, Any]] = {}
    for trade in trades:
        tagged_symbol = str(trade["token_symbol"])
        index_text, separator, symbol = tagged_symbol.partition(_ROW_TAG_SEPARATOR)
        if not separator:
            raise ValueError(
                "an engine trade lost its signal-row tag; cannot attribute the fill"
            )
        trade["token_symbol"] = symbol
        fill_rows[int(index_text)] = trade
    return trades, counters, fill_rows


def count_fill_ticket_ties(
    signals: pl.DataFrame, trades: list[dict[str, Any]]
) -> int:
    """Number of engine fills whose ticket matches more than one signal row."""

    tickets = Counter(_signal_ticket(row) for row in signals.iter_rows(named=True))
    return sum(1 for trade in trades if tickets[_trade_ticket(trade)] > 1)


def replay_from_feasibility(
    delay: int, event_frame: Path, wallets: list[str]
) -> tuple[
    pl.DataFrame,
    pl.DataFrame,
    dict[str, int],
    dict[tuple[str, int], Any],
    int,
]:
    feasibility = _load_feasibility()
    buys, sells, _conditions, _unusable_buys, _unusable_sells = feasibility.load_events(
        event_frame=event_frame, wallets=wallets
    )
    signals = model.build_cohort_b_signals(buys)
    cohort_b_wallets = list(model.COHORT_B_WALLETS)
    cohort_sells = (
        sells.filter(pl.col("wallet").is_in(cohort_b_wallets)) if sells.height else sells
    )
    prints = model.PrintIndex(buys)
    trades, counters, fill_rows = simulate_with_fill_rows(
        signals,
        prints=prints,
        sells=model.SellIndex(cohort_sells),
        delay=delay,
    )
    annotated = annotate_engine_fills(signals, trades, fill_rows=fill_rows)
    # Each key fills at most once, so the trade's exit stamp and kind are the
    # position's end.  An ``unresolved`` trade never sold: its stamp is a
    # settlement/window boundary and must not read as a close.
    exit_by_key: dict[tuple[str, int], Any] = {
        (str(trade["wallet"]), int(trade["token_id"])): (
            int(trade["exit_ts"]),
            str(trade["exit_kind"]),
        )
        for trade in trades
    }
    # ``buys`` is returned because its token ids are the mapping the panel must
    # share; the signals frame only covers Cohort B and cannot prove coverage.
    return (
        annotated,
        buys,
        counters,
        exit_by_key,
        count_fill_ticket_ties(signals, trades),
    )


def count_unresolved_exits(exit_by_key: Mapping[tuple[str, int], Any]) -> int:
    return sum(
        1
        for value in exit_by_key.values()
        if isinstance(value, (tuple, list)) and str(value[1]) == "unresolved"
    )


def assert_panel_token_mapping(
    token_source: pl.DataFrame, panel: pl.DataFrame
) -> None:
    """Require the replay's ``(condition_id, token_symbol) -> token_id`` mapping.

    ``add_token_ids`` assigns ids by sorted condition index, so one missing
    sell-only condition shifts every later id and the five-column panel join
    silently points at the wrong rows.  Every panel pair must exist in the
    replay with the same id; any mismatch is a failed audit.
    """

    required = ("condition_id", "token_symbol", "token_id")
    for frame, what in ((token_source, "token-id source"), (panel, "panel")):
        missing = [c for c in required if c not in frame.columns]
        if missing:
            raise ValueError(f"{what} frame is missing columns: {missing}")
    unique = token_source.select(list(required)).unique()
    replayed = {
        (str(condition), str(symbol)): int(token_id)
        for condition, symbol, token_id in unique.iter_rows()
    }
    if len(replayed) != unique.height:
        raise ValueError(
            "the replay has an ambiguous (condition_id, token_symbol) -> token_id "
            f"mapping: {unique.height} rows collapse to {len(replayed)} ids"
        )
    expected = {
        (str(condition), str(symbol)): int(token_id)
        for condition, symbol, token_id in panel.select(
            ["condition_id", "token_symbol", "token_id"]
        )
        .unique()
        .iter_rows()
    }
    conflicts = {
        key: (expected[key], replayed[key])
        for key in expected.keys() & replayed.keys()
        if expected[key] != replayed[key]
    }
    absent = sorted(set(expected) - set(replayed))[:5]
    if conflicts or absent:
        raise ValueError(
            "the replay's token-id mapping disagrees with the panel: "
            f"conflicts={dict(list(conflicts.items())[:5])} absent={absent}"
        )


# ---------------------------------------------------------------------------
# I/O helpers
# ---------------------------------------------------------------------------


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return "sha256:" + digest.hexdigest()


def _frame_sha256(frame: pl.DataFrame) -> str:
    """Hash the in-memory frame exactly as ``write_parquet`` serialises it."""

    buffer = io.BytesIO()
    frame.write_parquet(buffer)
    return "sha256:" + hashlib.sha256(buffer.getvalue()).hexdigest()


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
    signals_sha256: str | None,
    signals_hash_source: str,
    panel_path: Path,
    panel: pl.DataFrame,
    counts: dict[str, int],
    counters_source: str,
    parity_checked: bool,
    exit_map_source: str,
    n_exit_keys: int,
    n_unresolved_exits: int,
    n_wallets: int | None,
    wallets_source: str | None,
    token_mapping_checked: bool,
    fill_ticket_ties: int | None,
    delay: int | None,
    summary: dict[str, object],
) -> dict[str, Any]:
    limitations = list(LIMITATIONS)
    if fill_ticket_ties:
        limitations.append(
            f"{fill_ticket_ties} engine fills shared their "
            "(wallet, token_id, timestamp, decision_month) ticket with more than "
            "one signal row; the filling row is recovered from the engine run, "
            "not assumed from ticket order."
        )
    if exit_map_source == "absent":
        limitations.append(
            "No exit map was supplied, so every skip's position_state_at_skip is "
            "unknown, is_true_duplicate/is_reentry stay false, and "
            "opposite_token_open is null (closure unknown)."
        )
    if n_unresolved_exits:
        limitations.append(
            f"{n_unresolved_exits} engine positions never exited (settlement or "
            "window stamp); they are held_unresolved, never closed, so a later "
            "signal for the same key is not a re-entry."
        )
    if not parity_checked:
        if counters_source == "empty_signals_zero":
            limitations.append(
                "The signal frame is empty: no engine pass ran, so filled=0 and "
                "duplicate_position=0 are the replay's own counts over zero rows, "
                "not an engine parity result."
            )
        else:
            limitations.append(
                "No engine parity assertion ran for this artifact: the fill "
                "counters are unavailable or were not compared, so "
                "counters.source is not engine_parity."
            )
    return {
        "schema": SCHEMA,
        "inputs": {
            "signals": {
                "path": str(signals_path),
                "sha256": signals_sha256
                if signals_sha256 is not None
                else (_sha256(signals_path) if signals_path.exists() else None),
                "hash_source": signals_hash_source,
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
            "parity_checked": parity_checked,
            "engine_filled": counts.get("filled"),
            "engine_duplicate_position": counts.get("duplicate_position"),
            "replay_filled_first": summary["n_filled_first"],
            "replay_skipped": summary["n_skipped"],
            "exit_map": exit_map_source,
            "exit_keys": n_exit_keys,
            "unresolved_exits": n_unresolved_exits,
            "wallets_replayed": n_wallets,
            "wallets_source": wallets_source,
            "token_mapping_checked": token_mapping_checked,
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
    lines.append(
        f"- Engine parity checked: `{a['counters']['parity_checked']}`"
    )
    lines.append(f"- Wallets replayed: {a['counters']['wallets_replayed']}")
    if a["counters"].get("wallets_source"):
        lines.append(
            f"- Wallet universe: `{a['counters']['wallets_source']}` "
            "(the panel builder's union, a superset of the feasibility run's "
            "`consistency_primary` union)"
        )
    lines.append(
        f"- Token-id mapping checked against the panel: "
        f"`{a['counters']['token_mapping_checked']}`"
    )
    lines.append(f"- Filled first buys (replay): {summary['n_filled_first']:,}")
    lines.append(f"- Duplicate skips (replay): {summary['n_skipped']:,}")
    lines.append(
        f"- Exit map: `{a['counters']['exit_map']}` ({a['counters']['exit_keys']:,} keys)"
    )
    lines.append(
        f"- Unresolved (never-closed) engine exits: "
        f"{a['counters']['unresolved_exits']:,}"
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
    lines.append(f"- True duplicates (position held at the skip): {summary['n_true_duplicate']:,}")
    lines.append(f"- Re-entries (position already closed): {summary['n_reentry']:,}")
    lines.append(f"- Unknown state (no exit map): {summary['n_unknown_state']:,}")
    lines.append(
        f"- Held unresolved at the skip: {summary['n_unresolved_state']:,}"
    )
    lines.append(f"- Opposite token open at the signal: {summary['n_opposite_token_open']:,}")
    lines.append(
        f"- Opposite token closure unknown (no exit map): "
        f"{summary['n_opposite_unknown']:,}"
    )
    lines.append("")
    lines.append("## Markout by cohort")
    lines.append("")
    markouts = summary["markouts"]
    horizons = sorted(
        {horizon for cohort in markouts.values() for horizon in cohort},
        key=duplicate_audit.horizon_seconds,
    )
    if horizons:
        lines.append(
            "| Cohort | "
            + " | ".join(h.replace("markout_bp_", "") for h in horizons)
            + " |"
        )
        lines.append("|---" * (len(horizons) + 1) + "|")
        for cohort in sorted(markouts):
            cells = []
            for horizon in horizons:
                entry = markouts[cohort][horizon]
                cells.append(
                    "null" if entry["mean_bp"] is None else f"{entry['mean_bp']:.4f}"
                )
            lines.append(f"| {cohort} | " + " | ".join(cells) + " |")
        lines.append("")
        lines.append(
            "Notional-weighted mean markout in basis points; `null` means no "
            "usable panel row, never an imputed value."
        )
    else:
        lines.append(
            "No audit rows and no markout horizons in this run; nothing to "
            "average and nothing is imputed."
        )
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

    signals_sha256: str | None = None
    signals_hash_source = "input_file"
    parity_checked = False
    n_wallets: int | None = None
    wallets_source: str | None = None
    token_mapping_checked = False
    n_unresolved_exits = 0
    exit_by_key: dict[tuple[str, int], Any] | None = None
    fill_ticket_ties: int | None = None
    counters: dict[str, int] = {}

    if args.from_feasibility:
        event_frame = Path(config.TRADER_TAPE_EVENTS_PATH)
        if not event_frame.exists():
            raise ValueError(
                f"event frame not found: {event_frame}; it is the trader-tape "
                "event cache (see docs/DATA_REGISTER.md)"
            )
        if not args.membership.exists():
            raise ValueError(
                f"membership file not found: {args.membership}; the replay reads "
                "its wallet union to keep the panel's token ids"
            )
        wallets = universe_wallets(args.membership)
        assert_primary_wallets_covered(wallets, args.membership)
        n_wallets = len(wallets)
        wallets_source = "panel_builder_union"
        (
            signals,
            token_source,
            counters,
            exit_by_key,
            fill_ticket_ties,
        ) = replay_from_feasibility(args.delay_seconds, event_frame, wallets)
        assert_panel_token_mapping(token_source, panel)
        token_mapping_checked = True
        # An empty signal frame yields zero counters from the replay's own
        # early return, not from an engine pass; only a real engine run can
        # claim engine parity.
        parity_checked = bool(counters) and signals.height > 0
        counters_source = (
            "empty_signals_zero"
            if signals.height == 0
            else ("engine_parity" if parity_checked else "engine_replay_no_counters")
        )
        exit_map_source = "engine_trade_exit_ts_kind"
        n_unresolved_exits = count_unresolved_exits(exit_by_key)
        signals_path = args.signals
        # Always rewrite: a stale frame on disk must never be the one hashed
        # while a different frame is audited.
        _atomic_write_parquet(signals_path, signals)
        signals_sha256 = _frame_sha256(signals)
        on_disk = _sha256(signals_path)
        if on_disk != signals_sha256:
            raise ValueError(
                "the written signal frame does not hash to the audited frame: "
                f"disk={on_disk} frame={signals_sha256}"
            )
        signals_hash_source = "written_frame"
    else:
        if not args.signals.exists():
            raise ValueError(f"signals not found: {args.signals}")
        signals = pl.read_parquet(args.signals)
        exit_map_source = "absent"
        counters_source = (
            "signals_filled_column"
            if "filled" in signals.columns
            else "replay_first_per_key"
        )

    skips = duplicate_audit.classify_signals(
        signals,
        engine_counters=counters or None,
        exit_by_key=exit_by_key,
    )

    with_markouts = duplicate_audit.attach_markouts(skips, panel)
    summary = duplicate_audit.audit_summary(with_markouts)
    artifact = build_artifact(
        signals_path=args.signals,
        signals=signals,
        signals_sha256=signals_sha256,
        signals_hash_source=signals_hash_source,
        panel_path=args.panel,
        panel=panel,
        counts=counters,
        counters_source=counters_source,
        parity_checked=parity_checked,
        exit_map_source=exit_map_source,
        n_exit_keys=len(exit_by_key or {}),
        n_unresolved_exits=n_unresolved_exits,
        n_wallets=n_wallets,
        wallets_source=wallets_source,
        token_mapping_checked=token_mapping_checked,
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
        f"match_quality={summary['match_quality']} "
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
