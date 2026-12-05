#!/usr/bin/env python3
"""Wallet-inventory diagnosis for the frozen copy-trade study.

Runs the frozen reference execution (Conservative profile, ``wallet_only`` fill
model, fixed-stake sizing, ``permanent`` position policy) over the two copy
cohorts at every pre-registered delay, scores each followed wallet's YES/NO
inventory around the signal, writes one deterministic artifact, one per-trade
parquet and a research note rendered from the artifact only.

Research only: no orders, no venue credentials, no profitability claim.  Fees
are unavailable in the tape and stay ``null``.

Usage:
    uv run python scripts/copy_trade_wallet_inventory.py
    uv run python scripts/copy_trade_wallet_inventory.py --cohort A --delay 30
    uv run python scripts/copy_trade_wallet_inventory.py --note-only
"""

from __future__ import annotations

import argparse
import bisect
import importlib.util
import json
import math
import os
import sys
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import config
from backend.data.copy_trade import attribution, model, sltp
from backend.data.copy_trade.inventory import (
    BEHAVIOURS,
    InventoryBook,
    InventoryEvent,
    InventoryState,
    WalletBehaviour,
    behaviour_after,
    event_from_row,
)
from backend.data.copy_trade.sltp_contracts import ExitSpec, SizingSpec
from backend.data.factors.preregistration import preregistration_hash
from backend.data.versions import factor_data_version

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REGISTRATION = (
    ROOT / "docs" / "copy_trade_wallet_inventory_preregistration_2026-12-05.json"
)
DEFAULT_OUTPUT = ROOT / "var" / "factors" / "copy_trade_wallet_inventory.json"
DEFAULT_TRADES = (
    ROOT / "var" / "factors" / "copy_trade_wallet_inventory_trades.parquet"
)
DEFAULT_NOTE = ROOT / "var" / "factors" / "copy_trade_wallet_inventory_note.md"
DEFAULT_EVENT_FRAME = Path(config.TRADER_TAPE_EVENTS_PATH)
DEFAULT_MEMBERSHIP = ROOT / "var" / "factors" / "walkforward_consistency.json"

REGISTRATION_SCHEMA = "copy_trade_wallet_inventory_preregistration_v1"
ARTIFACT_SCHEMA = "copy_trade_wallet_inventory_v1"
COHORT_B_LABEL = "hindsight set, not a tradeable selector"
#: Pinned canonical hash of the checked-in registration document.
FROZEN_REGISTRATION_SHA256 = (
    "sha256:cbe54c13ad5ea09114f90fc77fc78adfb9a668b41e1f2e4c918956105e6582c9"
)
BEHAVIOUR_ORDER: tuple[str, ...] = BEHAVIOURS
NET_BUCKETS: tuple[str, ...] = ("net_long", "net_flat", "net_short")
HEDGE_BUCKETS: tuple[str, ...] = ("no_hedge", "partial_hedge", "full_hedge")
SHARE_EPSILON = 1e-9
INVENTORY_FIELDS: tuple[str, ...] = (
    "yes_shares",
    "no_shares",
    "net_shares",
    "gross_shares",
    "hedge_ratio",
    "realized_pnl_usd",
    "unmatched_sell_shares",
)
BEHAVIOUR_FIELDS: tuple[str, ...] = (
    "same_side_at_signal",
    "same_side_added",
    "same_side_sold",
    "complement_bought",
    "complement_sold",
    "reduction_fraction",
    "first_reduction_ts",
    "first_reduction_fraction",
)
#: Columns scanned from the event tape for inventory accounting.
EVENT_COLUMNS: tuple[str, ...] = (
    "wallet",
    "condition_id",
    "token_symbol",
    "side",
    "timestamp",
    "log_index",
    "tx_fingerprint",
    "exec_price",
    "cost_usd",
    "signed_tokens",
    "token_amount",
)
TRADE_COLUMNS: tuple[str, ...] = (
    "cohort",
    "delay_seconds",
    "wallet",
    "condition_id",
    "token_id",
    "signal_ts",
    "entry_ts",
    "exit_ts",
    "exit_kind",
    "signal_price",
    "signal_cost_usd",
    "holding_seconds",
    "gross_pnl_usd",
    "slippage_cost_usd",
    "net_pnl_excl_fees_usd",
    "fees_usd",
    *INVENTORY_FIELDS,
    *BEHAVIOUR_FIELDS,
    "closed",
    "reduced",
    "added",
    "hedged",
    "reversed",
    "behaviour_primary",
    "behaviour_event_count",
    "reduction_bucket",
)
TRADE_SCHEMA: dict[str, pl.DataType] = {
    "cohort": pl.String,
    "delay_seconds": pl.Int64,
    "wallet": pl.String,
    "condition_id": pl.String,
    "token_id": pl.Int64,
    "signal_ts": pl.Int64,
    "entry_ts": pl.Int64,
    "exit_ts": pl.Int64,
    "exit_kind": pl.String,
    "signal_price": pl.Float64,
    "signal_cost_usd": pl.Float64,
    "holding_seconds": pl.Int64,
    "gross_pnl_usd": pl.Float64,
    "slippage_cost_usd": pl.Float64,
    "net_pnl_excl_fees_usd": pl.Float64,
    "fees_usd": pl.Float64,
    "yes_shares": pl.Float64,
    "no_shares": pl.Float64,
    "net_shares": pl.Float64,
    "gross_shares": pl.Float64,
    "hedge_ratio": pl.Float64,
    "realized_pnl_usd": pl.Float64,
    "unmatched_sell_shares": pl.Float64,
    "same_side_at_signal": pl.Float64,
    "same_side_added": pl.Float64,
    "same_side_sold": pl.Float64,
    "complement_bought": pl.Float64,
    "complement_sold": pl.Float64,
    "reduction_fraction": pl.Float64,
    "first_reduction_ts": pl.Int64,
    "first_reduction_fraction": pl.Float64,
    "closed": pl.Boolean,
    "reduced": pl.Boolean,
    "added": pl.Boolean,
    "hedged": pl.Boolean,
    "reversed": pl.Boolean,
    "behaviour_primary": pl.String,
    "behaviour_event_count": pl.Int64,
    "reduction_bucket": pl.String,
}

_EXIT_MAP: dict[str, str] = {
    "sell": "wallet_sell",
    "wallet_sell": "wallet_sell",
    "settlement": "settlement",
    "unresolved": "unresolved",
}


# ---------------------------------------------------------------------------
# Reused runners
# ---------------------------------------------------------------------------


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


SLTP = _load_module(
    "htf_wallet_inventory_sltp", ROOT / "scripts" / "copy_trade_sizing_sltp.py"
)
ENTRY = _load_module(
    "htf_wallet_inventory_entry",
    ROOT / "scripts" / "copy_trade_entry_attribution.py",
)
BASE = SLTP.BASE


def _fail(message: str) -> None:
    raise ValueError(message)


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------


def validate_registration(spec: Mapping[str, Any]) -> None:
    """Reject any registration that is not the frozen wallet-inventory study."""

    if spec.get("schema") != REGISTRATION_SCHEMA:
        _fail(
            f"registration schema must be {REGISTRATION_SCHEMA!r}, "
            f"got {spec.get('schema')!r}"
        )
    if tuple(spec.get("delays_seconds", ())) != model.BAND_DELAYS:
        _fail("registration delay ladder changed")

    cohort_b = spec.get("cohorts", {}).get("B", {})
    if tuple(cohort_b.get("wallets", ())) != model.COHORT_B_WALLETS:
        _fail("registration Cohort B wallets changed")
    if cohort_b.get("label") != COHORT_B_LABEL:
        _fail("registration Cohort B label changed")

    execution = spec.get("execution", {})
    expected_execution = {
        "profile": "conservative",
        "fill_model": "wallet_only",
        "sizing": "fixed_stake",
        "position_policy": "permanent",
        "fees": "null",
    }
    for key, expected in expected_execution.items():
        if execution.get(key) != expected:
            _fail(f"registration execution.{key} changed")

    inventory = spec.get("inventory", {})
    if inventory.get("share_source") != (
        "abs(signed_tokens) when > 0, else token_amount, else abs(cost_usd)/exec_price"
    ):
        _fail("registration inventory.share_source changed")
    if inventory.get("price") != "exec_price":
        _fail("registration inventory.price changed")
    if inventory.get("notional") != "abs(cost_usd)":
        _fail("registration inventory.notional changed")
    if inventory.get("average_cost") != (
        "running weighted average per side; sells reduce at the running average"
    ):
        _fail("registration inventory.average_cost changed")
    if inventory.get("unmatched_sell") != (
        "if a side holds fewer shares than the sale, sell the held shares and add "
        "the excess to unmatched_sell_shares; never create negative share balances"
    ):
        _fail("registration inventory.unmatched_sell changed")
    if tuple(inventory.get("ordering", ())) != (
        "timestamp",
        "log_index",
        "tx_fingerprint",
        "token_symbol",
        "side",
        "shares",
        "exec_price",
    ):
        _fail("registration inventory.ordering changed")
    if inventory.get("complement_policy") != (
        "a complement purchase is a hedge and never an exit"
    ):
        _fail("registration inventory.complement_policy changed")
    same_second = str(inventory.get("same_second", ""))
    if (
        "timestamp <= signal_ts" not in same_second
        or "signal_ts < timestamp <= window_end" not in same_second
    ):
        _fail("registration inventory.same_second policy changed")

    behaviours = spec.get("behaviours", {})
    if tuple(behaviours.get("classes", ())) != BEHAVIOUR_ORDER:
        _fail("registration behaviour classes changed")
    if tuple(behaviours.get("primary_priority", ())) != BEHAVIOUR_ORDER:
        _fail("registration behaviour priority changed")
    if behaviours.get("reduction_fraction") != (
        "min(same-side shares sold, same-side shares at the signal) / "
        "same-side shares at the signal, capped at 1; the raw sold amount is "
        "retained in same_side_sold"
    ):
        _fail("registration reduction_fraction changed")

    buckets = spec.get("reduction_buckets", {})
    if tuple(buckets.get("edges", ())) != (
        0.0,
        0.000001,
        0.25,
        0.5,
        0.99,
        1_000_000.0,
    ):
        _fail("registration reduction bucket edges changed")
    if tuple(buckets.get("labels", ())) != (
        "no_reduction",
        "0-25pct",
        "25-50pct",
        "50-99pct",
        "100pct_or_more",
    ):
        _fail("registration reduction bucket labels changed")
    if buckets.get("unavailable") != "no_signal_side_holding":
        _fail("registration reduction bucket unavailable label changed")

    artifact = spec.get("artifact", {})
    if artifact.get("schema") != ARTIFACT_SCHEMA:
        _fail("registration artifact schema changed")
    if artifact.get("json") != "var/factors/copy_trade_wallet_inventory.json":
        _fail("registration artifact JSON path changed")
    if artifact.get("trades_parquet") != (
        "var/factors/copy_trade_wallet_inventory_trades.parquet"
    ):
        _fail("registration artifact trades path changed")
    if artifact.get("note") != "var/factors/copy_trade_wallet_inventory_note.md":
        _fail("registration artifact note path changed")

    claims = spec.get("claims", {})
    if claims.get("profitability_claim") is not False:
        _fail("registration must not claim profitability")
    if claims.get("ml_model") is not False:
        _fail("registration must not use an ML model")
    if claims.get("diagnostic_only") is not True:
        _fail("registration must be diagnostic only")

    determinism = spec.get("determinism", {})
    if determinism.get("canonical_json") != (
        "sorted keys, no spaces, allow_nan false"
    ):
        _fail("registration canonical JSON contract changed")
    if determinism.get("atomic_write") is not True:
        _fail("registration must write atomically")


def load_registration(path: Path) -> tuple[dict[str, Any], str]:
    """Load and validate the frozen registration plus its canonical hash."""

    try:
        spec = json.loads(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise ValueError(f"cannot read registration {path}: {error}") from error
    if not isinstance(spec, dict):
        _fail("registration must be a JSON object")
    validate_registration(spec)
    digest = "sha256:" + preregistration_hash(spec)
    if path.resolve() == DEFAULT_REGISTRATION.resolve() and digest != (
        FROZEN_REGISTRATION_SHA256
    ):
        _fail(
            "registration hash mismatch: "
            f"{digest} != {FROZEN_REGISTRATION_SHA256}"
        )
    return spec, digest


# ---------------------------------------------------------------------------
# Inventory event frame
# ---------------------------------------------------------------------------


def load_inventory_events(
    *,
    event_frame: Path,
    signals: pl.DataFrame,
    wallets: Sequence[str],
) -> tuple[dict[tuple[str, str], list[InventoryEvent]], dict[str, int]]:
    """Build the sorted inventory event lists, once per cohort.

    The frame is filtered to the cohort's wallets, the signals' conditions, real
    YES/NO fills with a price strictly inside ``(0, 1)`` and a usable share
    count.  Rows dropped for a price or a share are counted, never guessed at.
    """

    condition_ids = sorted(
        {str(value) for value in signals["condition_id"].to_list()}
    )
    base = (
        pl.scan_parquet(event_frame)
        .select(list(EVENT_COLUMNS))
        .filter(
            pl.col("wallet").cast(pl.String).is_in(list(wallets))
            & pl.col("condition_id").cast(pl.String).is_in(condition_ids)
            & pl.col("side").cast(pl.String).is_in(["BUY", "SELL"])
            & pl.col("token_symbol").cast(pl.String).is_in(["YES", "NO"])
        )
        .collect()
    )
    dropped_price = int(base.height)
    priced = base.filter(
        (pl.col("exec_price").cast(pl.Float64) > 0.0)
        & (pl.col("exec_price").cast(pl.Float64) < 1.0)
    )
    dropped_price -= int(priced.height)

    signed = pl.col("signed_tokens").cast(pl.Float64).abs()
    amount = pl.col("token_amount").cast(pl.Float64)
    price = pl.col("exec_price").cast(pl.Float64)
    shares = (
        pl.when(signed > 0.0)
        .then(signed)
        .when(amount > 0.0)
        .then(amount)
        .otherwise(pl.col("cost_usd").cast(pl.Float64).abs() / price)
    )
    usable = (
        priced.with_columns(
            shares.alias("shares"),
            pl.col("cost_usd").cast(pl.Float64).abs().alias("cost_usd"),
            price.alias("price"),
        )
        .filter(pl.col("shares") > 0.0)
        .sort(
            [
                "timestamp",
                "log_index",
                "tx_fingerprint",
                "token_symbol",
                "side",
                "shares",
                "price",
            ]
        )
    )
    dropped_share = int(priced.height - usable.height)

    events: dict[tuple[str, str], list[InventoryEvent]] = {}
    for row in usable.iter_rows(named=True):
        event = event_from_row(row)
        events.setdefault((event.wallet, event.condition_id), []).append(event)

    diagnostics = {
        "event_rows": int(usable.height),
        "conditions": len(condition_ids),
        "wallets": len(list(wallets)),
        "dropped_price_rows": dropped_price,
        "dropped_share_rows": dropped_share,
    }
    return events, diagnostics


def behaviour_by_signal(
    signals: pl.DataFrame,
    events: Mapping[tuple[str, str], Sequence[InventoryEvent]],
    *,
    buckets: Mapping[str, Any],
) -> dict[int, tuple[InventoryState, WalletBehaviour]]:
    """Advance one book per ``(wallet, condition)`` through the signals.

    A signal's ``at_signal`` snapshot includes every event with
    ``timestamp <= signal_ts`` (same-second wallet activity included); the
    post-signal behaviour sees ``signal_ts < timestamp <= window_end``.  Books
    never rewind, so a later signal keeps the earlier post-signal events.
    """

    grouped: dict[tuple[str, str], list[tuple[int, Mapping[str, Any]]]] = {}
    for index, row in enumerate(signals.iter_rows(named=True)):
        key = (str(row["wallet"]), str(row["condition_id"]))
        grouped.setdefault(key, []).append((index, row))

    result: dict[int, tuple[InventoryState, WalletBehaviour]] = {}
    for key, items in grouped.items():
        items.sort(key=lambda item: (int(item[1]["timestamp"]), item[0]))
        key_events = list(events.get(key, ()))
        timestamps = [int(event.timestamp) for event in key_events]
        book = InventoryBook(wallet=key[0], condition_id=key[1])
        pointer = 0
        for index, signal in items:
            signal_ts = int(signal["timestamp"])
            window_end = int(signal["window_end"])
            while pointer < len(key_events) and timestamps[pointer] <= signal_ts:
                book.apply(key_events[pointer])
                pointer += 1
            at_signal = book.snapshot()
            end = bisect.bisect_right(timestamps, window_end)
            if end < pointer:
                end = pointer
            behaviour = behaviour_after(
                signal_side=str(signal["token_symbol"]),
                at_signal=at_signal,
                signal_ts=signal_ts,
                events=key_events[pointer:end],
                window_end=window_end,
            )
            result[index] = (at_signal, behaviour)
    # ``buckets`` is carried for symmetry with the row builder; the bucket
    # itself is resolved there from the frozen registration.
    _ = buckets
    return result


# ---------------------------------------------------------------------------
# Buckets
# ---------------------------------------------------------------------------


def reduction_bucket(
    fraction: float | None,
    *,
    edges: Sequence[float],
    labels: Sequence[str],
    unavailable: str,
) -> str:
    """Bucket a reduction fraction onto the registration's frozen edges."""

    if fraction is None:
        return unavailable
    value = float(fraction)
    if not math.isfinite(value):
        return unavailable
    for index, label in enumerate(labels):
        lo = float(edges[index])
        hi = float(edges[index + 1])
        if lo <= value < hi:
            return str(label)
    return str(labels[-1])


def net_bucket(net_shares: float) -> str:
    """Net-exposure sign bucket with a symmetric share epsilon."""

    value = float(net_shares)
    if value > SHARE_EPSILON:
        return "net_long"
    if value < -SHARE_EPSILON:
        return "net_short"
    return "net_flat"


def hedge_bucket(hedge_ratio: float | None) -> str:
    """Hedge coverage bucket; a null ratio means one side is empty."""

    if hedge_ratio is None:
        return "no_hedge"
    value = float(hedge_ratio)
    if value >= 1.0 - SHARE_EPSILON:
        return "full_hedge"
    return "partial_hedge"


# ---------------------------------------------------------------------------
# Row assembly
# ---------------------------------------------------------------------------


def _exit_kind(value: Any) -> str:
    kind = str(value)
    mapped = _EXIT_MAP.get(kind)
    if mapped is None:
        _fail(f"unknown engine exit kind {kind!r}")
    return mapped


def build_trade_row(
    *,
    cohort_id: str,
    delay_seconds: int,
    signal: Mapping[str, Any],
    trade: Mapping[str, Any],
    pnl_row: Mapping[str, Any] | None,
    state: InventoryState,
    behaviour: WalletBehaviour,
    buckets: Mapping[str, Any],
) -> dict[str, Any]:
    """Assemble one per-trade row from a signal, a fill and its inventory state."""

    closed = bool(pnl_row and pnl_row.get("closed"))
    if closed:
        gross: float | None = float(pnl_row["gross"])
        slippage: float | None = float(pnl_row["slip"])
        net: float | None = float(pnl_row["net"])
    else:
        gross = None
        slippage = None
        net = None
    return {
        "cohort": str(cohort_id),
        "delay_seconds": int(delay_seconds),
        "wallet": str(trade["wallet"]),
        "condition_id": str(signal["condition_id"]),
        "token_id": int(trade["token_id"]),
        "signal_ts": int(trade["signal_ts"]),
        "entry_ts": int(trade["entry_ts"]),
        "exit_ts": int(trade["exit_ts"]),
        "exit_kind": _exit_kind(trade["exit_kind"]),
        "signal_price": float(signal["signal_price"]),
        "signal_cost_usd": float(signal["signal_cost_usd"]),
        "holding_seconds": int(trade["holding_seconds"]),
        "gross_pnl_usd": gross,
        "slippage_cost_usd": slippage,
        "net_pnl_excl_fees_usd": net,
        "fees_usd": None,
        "yes_shares": float(state.yes_shares),
        "no_shares": float(state.no_shares),
        "net_shares": float(state.net_shares),
        "gross_shares": float(state.gross_shares),
        "hedge_ratio": state.hedge_ratio,
        "realized_pnl_usd": float(state.realized_pnl_usd),
        "unmatched_sell_shares": float(state.unmatched_sell_shares),
        "same_side_at_signal": float(behaviour.same_side_at_signal),
        "same_side_added": float(behaviour.same_side_added),
        "same_side_sold": float(behaviour.same_side_sold),
        "complement_bought": float(behaviour.complement_bought),
        "complement_sold": float(behaviour.complement_sold),
        "reduction_fraction": behaviour.reduction_fraction,
        "first_reduction_ts": behaviour.first_reduction_ts,
        "first_reduction_fraction": behaviour.first_reduction_fraction,
        "closed": bool(behaviour.closed),
        "reduced": bool(behaviour.reduced),
        "added": bool(behaviour.added),
        "hedged": bool(behaviour.hedged),
        "reversed": bool(behaviour.reversed),
        "behaviour_primary": str(behaviour.primary),
        "behaviour_event_count": int(behaviour.event_count),
        "reduction_bucket": reduction_bucket(
            behaviour.reduction_fraction,
            edges=buckets["edges"],
            labels=buckets["labels"],
            unavailable=str(buckets["unavailable"]),
        ),
    }


def run_delay(
    cohort: Any,
    delay: int,
    *,
    spec: Mapping[str, Any],
    behaviour: Mapping[int, tuple[InventoryState, WalletBehaviour]],
) -> tuple[list[dict[str, Any]], dict[str, Any], int]:
    """Run one cohort at one delay and assemble its per-trade rows."""

    cohort.prints.reset()
    result = sltp.simulate(
        signals=cohort.signal_frame,
        prints=cohort.prints,
        sells=cohort.sells,
        price_paths=cohort.paths,
        sizing=SizingSpec(mode=str(spec["execution"]["sizing"])),
        exit_spec=ExitSpec(
            stop_bps=None,
            take_bps=None,
            fill_model=str(spec["execution"]["fill_model"]),
        ),
        delay_s=int(delay),
        profiles=("conservative",),
        collect_trades=True,
        position_policy=str(spec["execution"]["position_policy"]),
    )
    trades = result["trades"]
    pnl_by_index = result["profiles"]["conservative"]["_trade_rows"]
    pairs, mismatches = ENTRY.join_signal_trades(cohort.signals, trades)
    buckets = spec["reduction_buckets"]

    rows: list[dict[str, Any]] = []
    for signal_index, trade_index, signal, trade in pairs:
        state, wallet_behaviour = behaviour[signal_index]
        rows.append(
            build_trade_row(
                cohort_id=str(cohort.cohort_id),
                delay_seconds=int(delay),
                signal=signal,
                trade=trade,
                pnl_row=pnl_by_index.get(int(trade_index)),
                state=state,
                behaviour=wallet_behaviour,
                buckets=buckets,
            )
        )
    return rows, result["counters"], int(mismatches)


# ---------------------------------------------------------------------------
# Aggregation
# ---------------------------------------------------------------------------


def _finite(values: Iterable[Any]) -> list[float]:
    result: list[float] = []
    for value in values:
        if value is None or isinstance(value, bool):
            continue
        number = float(value)
        if math.isfinite(number):
            result.append(number)
    return result


def _mean(values: Iterable[Any]) -> float | None:
    numbers = _finite(values)
    return None if not numbers else math.fsum(numbers) / len(numbers)


def _summary(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    return attribution.summarise_rows(rows)


def behaviour_counts(rows: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    counts = {name: 0 for name in BEHAVIOUR_ORDER}
    for row in rows:
        label = str(row["behaviour_primary"])
        if label not in counts:
            raise ValueError(f"unknown behaviour class {label!r}")
        counts[label] += 1
    return counts


def behaviour_mix(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Count and share for every behaviour class, zeros included."""

    counts = behaviour_counts(rows)
    total = len(rows)
    return [
        {
            "behaviour_primary": name,
            "count": int(counts[name]),
            "share": None if total == 0 else counts[name] / total,
        }
        for name in BEHAVIOUR_ORDER
    ]


def pnl_by_behaviour(
    rows: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """PnL and inventory means per primary behaviour class.

    Unresolved exits are counted but excluded from PnL by
    :func:`attribution.summarise_rows`.
    """

    out: list[dict[str, Any]] = []
    for name in BEHAVIOUR_ORDER:
        subset = [row for row in rows if row["behaviour_primary"] == name]
        summary = _summary(subset)
        summary.update(
            {
                "behaviour_primary": name,
                "mean_same_side_at_signal": _mean(
                    row["same_side_at_signal"] for row in subset
                ),
                "mean_reduction_fraction": _mean(
                    row["reduction_fraction"] for row in subset
                ),
            }
        )
        out.append(summary)
    return out


def reduction_bucket_table(
    rows: Sequence[Mapping[str, Any]], buckets: Mapping[str, Any]
) -> list[dict[str, Any]]:
    """One summary per registration label plus the unavailable label."""

    labels = [str(label) for label in buckets["labels"]]
    labels.append(str(buckets["unavailable"]))
    out: list[dict[str, Any]] = []
    for label in labels:
        subset = [row for row in rows if row["reduction_bucket"] == label]
        out.append({"bucket": label, **_summary(subset)})
    return out


def inventory_at_signal(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """PnL split by net-exposure sign and by hedge coverage."""

    net_rows: list[dict[str, Any]] = []
    for name in NET_BUCKETS:
        subset = [row for row in rows if net_bucket(row["net_shares"]) == name]
        net_rows.append({"bucket": name, **_summary(subset)})
    hedge_rows: list[dict[str, Any]] = []
    for name in HEDGE_BUCKETS:
        subset = [
            row for row in rows if hedge_bucket(row["hedge_ratio"]) == name
        ]
        hedge_rows.append({"bucket": name, **_summary(subset)})
    return {
        "basis": "inventory after the signal buy (timestamp <= signal_ts)",
        "net_buckets": net_rows,
        "hedge_buckets": hedge_rows,
    }


def hedge_effect(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Hedged (complement bought, same side not sold) versus not hedged."""

    out: list[dict[str, Any]] = []
    for name, predicate in (
        ("hedged", lambda row: bool(row["hedged"])),
        ("not_hedged", lambda row: not bool(row["hedged"])),
    ):
        subset = [row for row in rows if predicate(row)]
        out.append({"bucket": name, **_summary(subset)})
    return out


def unmatched_sells(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Count and shares for signal-time inventory with an unmatched sell."""

    flagged = [
        row
        for row in rows
        if float(row["unmatched_sell_shares"]) > SHARE_EPSILON
    ]
    return {
        "count": len(flagged),
        "shares": math.fsum(
            float(row["unmatched_sell_shares"]) for row in flagged
        ),
        "no_signal_side_holding": sum(
            1 for row in rows if row["reduction_fraction"] is None
        ),
    }


def feature_availability(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Non-null counts for the inventory and behaviour fields."""

    total = len(rows)
    return {
        name: {
            "non_null": sum(row[name] is not None for row in rows),
            "total": total,
        }
        for name in (*INVENTORY_FIELDS, *BEHAVIOUR_FIELDS)
    }


def by_delay_table(
    rows_by_delay: Sequence[tuple[int, Sequence[Mapping[str, Any]]]]
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for delay, rows in rows_by_delay:
        summary = _summary(rows)
        counts = behaviour_counts(rows)
        total = len(rows)
        out.append(
            {
                "delay_seconds": int(delay),
                "filled": total,
                "net_pnl_excl_fees_usd": summary["total_net_usd"],
                "behaviour_mix_counts": counts,
                "closed": counts["closed"],
                "reduced": counts["reduced"],
                "hedged": counts["hedged"],
                "closed_share": None if total == 0 else counts["closed"] / total,
                "reduced_share": None if total == 0 else counts["reduced"] / total,
                "hedged_share": None if total == 0 else counts["hedged"] / total,
            }
        )
    return out


# ---------------------------------------------------------------------------
# Artifact
# ---------------------------------------------------------------------------


def build_settings(
    spec: Mapping[str, Any], *, delays: Sequence[int] | None = None
) -> dict[str, Any]:
    execution = spec["execution"]
    inventory = spec["inventory"]
    behaviours = spec["behaviours"]
    buckets = spec["reduction_buckets"]
    return {
        "delays_seconds": list(
            spec["delays_seconds"] if delays is None else delays
        ),
        "execution": {
            "profile": execution["profile"],
            "fill_model": execution["fill_model"],
            "sizing": execution["sizing"],
            "position_policy": execution["position_policy"],
            "fees": None if execution["fees"] in (None, "null") else execution["fees"],
            "fees_reason": execution["fees_reason"],
        },
        "inventory": {
            "unit": inventory["unit"],
            "share_source": inventory["share_source"],
            "price": inventory["price"],
            "notional": inventory["notional"],
            "average_cost": inventory["average_cost"],
            "unmatched_sell": inventory["unmatched_sell"],
            "ordering": list(inventory["ordering"]),
            "same_second": inventory["same_second"],
            "complement_policy": inventory["complement_policy"],
            "complement_is_hedge": True,
            "same_second_at_signal_includes": "timestamp <= signal_ts",
            "same_second_behaviour_window": (
                "signal_ts < timestamp <= window_end"
            ),
        },
        "behaviour": {
            "classes": list(behaviours["classes"]),
            "primary_priority": list(behaviours["primary_priority"]),
            "reduction_fraction": behaviours["reduction_fraction"],
            "post_signal_label": "diagnostic only; never an entry filter",
        },
        "reduction_buckets": {
            "edges": [float(value) for value in buckets["edges"]],
            "labels": list(buckets["labels"]),
            "unavailable": buckets["unavailable"],
        },
        "missing_data": {
            "fees": "not available: the tape has no fee column; fees_usd is null",
            "reduction_fraction": (
                "null when the signal side held no shares; bucketed as "
                f"{buckets['unavailable']}"
            ),
            "unmatched_sells": (
                "a sell larger than the held shares is clipped and the excess "
                "counted in unmatched_sell_shares; balances never go negative"
            ),
        },
    }


def assemble_artifact(
    *,
    generated_from: Mapping[str, Any],
    settings: Mapping[str, Any],
    cohorts: Mapping[str, Any],
    diagnostics: Mapping[str, Any],
    method_notes: Sequence[str],
) -> dict[str, Any]:
    return {
        "schema": ARTIFACT_SCHEMA,
        "generated_from": dict(generated_from),
        "settings": dict(settings),
        "cohorts": dict(cohorts),
        "diagnostics": dict(diagnostics),
        "method_notes": list(method_notes),
    }


def _clean(value: Any) -> Any:
    """Make a value canonical-JSON safe: finite, rounded, recursively."""

    if isinstance(value, dict):
        return {str(key): _clean(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(item) for item in value]
    if isinstance(value, bool) or value is None or isinstance(value, str):
        return value
    if hasattr(value, "item") and not isinstance(value, (int, float)):
        return _clean(value.item())
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        rounded = round(value, 6)
        return 0.0 if rounded == 0 else rounded
    return value


def sort_trade_rows(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Frozen row order: cohort, delay, signal timestamp, wallet, token."""

    ordered = sorted(
        rows,
        key=lambda row: (
            str(row["cohort"]),
            int(row["delay_seconds"]),
            int(row["signal_ts"]),
            str(row["wallet"]),
            int(row["token_id"]),
        ),
    )
    return [dict(row) for row in ordered]


def trade_rows_frame(rows: Sequence[Mapping[str, Any]]) -> pl.DataFrame:
    """Typed frame in the frozen column order."""

    if not rows:
        return pl.DataFrame(schema=TRADE_SCHEMA)
    data = {name: [row[name] for row in rows] for name in TRADE_COLUMNS}
    return pl.DataFrame(data, schema=TRADE_SCHEMA)


def _delay_block(
    *,
    delay: int,
    rows: Sequence[Mapping[str, Any]],
    counters: Mapping[str, Any],
    join_mismatches: int,
    inventory_diagnostics: Mapping[str, Any],
    spec: Mapping[str, Any],
) -> dict[str, Any]:
    return {
        "delay_seconds": int(delay),
        "filled": len(rows),
        "counters": dict(counters),
        "join_mismatches": int(join_mismatches),
        "dropped_inventory_rows": dict(inventory_diagnostics),
        "behaviour_mix": behaviour_mix(rows),
        "pnl_by_behaviour": pnl_by_behaviour(rows),
        "reduction_buckets": reduction_bucket_table(
            rows, spec["reduction_buckets"]
        ),
        "inventory_at_signal": inventory_at_signal(rows),
        "hedge_effect": hedge_effect(rows),
        "unmatched_sells": unmatched_sells(rows),
        "feature_availability": feature_availability(rows),
    }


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
        json.dumps(
            _clean(payload),
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        + "\n",
    )


def _atomic_write_parquet(path: Path, frame: pl.DataFrame) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    frame.write_parquet(temporary)
    os.replace(temporary, path)


def _display_path(path: Path) -> str:
    candidate = Path(path)
    try:
        return candidate.relative_to(ROOT).as_posix()
    except ValueError:
        return candidate.name


# ---------------------------------------------------------------------------
# Note
# ---------------------------------------------------------------------------


def _fmt(value: Any) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, str):
        return value
    if isinstance(value, int):
        return str(value)
    number = float(value)
    if not math.isfinite(number):
        return "n/a"
    return f"{number:.6g}"


def _table(headers: Sequence[str], rows: Sequence[Sequence[Any]]) -> list[str]:
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for row in rows:
        lines.append("| " + " | ".join(_fmt(value) for value in row) + " |")
    return lines


def _summary_cells(summary: Mapping[str, Any]) -> list[Any]:
    return [
        summary["n"],
        summary["unresolved_n"],
        summary["win_rate"],
        summary["total_net_usd"],
    ]


def render_note(artifact: Mapping[str, Any]) -> str:
    """Deterministic research note rendered from the artifact only."""

    generated = artifact["generated_from"]
    settings = artifact["settings"]
    hash_token = str(generated["registration_sha256"])
    data_version = str(generated["factor_data_version"]).removeprefix("sha256:")
    lines: list[str] = [
        "# Copy-trade wallet inventory (2026-12-05)",
        "",
        "> Historical simulation output. This is **not evidence of profitability**",
        "> and not a trading recommendation. No order was placed, no venue",
        "> credential was used and no fund moved.",
        "",
        f"- Registration: `{generated['registration_path']}`",
        f"- Registration SHA-256 (canonical identity): `{hash_token}`",
        f"- Data version: `{data_version}` (SHA-256)",
        f"- Data: `{generated['event_frame_path']}`",
        f"- Membership: `{generated['membership_path']}`",
        "",
        "## Method",
        "",
        "- Execution is the frozen Conservative profile with the `wallet_only`",
        "  fill model, fixed-stake sizing and the `permanent` position policy.",
        "- YES and NO inventory is tracked per `(wallet, condition)`; a complement",
        "  purchase is a **hedge and never an exit**. A SELL reduces the running",
        "  average cost on its own side; an oversized sell is clipped and its",
        "  excess is counted as unmatched shares, never a negative balance.",
        "- Signal-time inventory includes every event with `timestamp <= signal_ts`",
        "  (same-second activity included). Post-signal behaviour uses",
        "  `signal_ts < timestamp <= window_end` and is a diagnostic label only,",
        "  never an entry filter.",
        "- Reduction fraction is same-side shares sold divided by same-side shares",
        "  at the signal. With no signal-side holding it is null and bucketed as",
        f"  `{settings['reduction_buckets']['unavailable']}`.",
        "- Fees are unavailable in the tape, so every net figure excludes fees and",
        "  `fees_usd` stays `null`. Unresolved exits are counted and excluded from",
        "  PnL, never zeroed.",
        f"- Cohort B is a **{COHORT_B_LABEL}**.",
        "",
    ]

    for cohort_id in sorted(artifact["cohorts"]):
        cohort = artifact["cohorts"][cohort_id]
        suffix = f" — {COHORT_B_LABEL}" if cohort.get("hindsight") else ""
        lines.extend(
            [
                f"## Cohort {cohort_id}{suffix}",
                "",
                f"- {cohort['label']}",
                f"- Signals: {cohort['signals_total']}",
                f"- Hindsight set: {'yes' if cohort['hindsight'] else 'no'}",
                "",
                "### Delay table",
                "",
            ]
        )
        lines.extend(
            _table(
                [
                    "Delay (s)",
                    "Filled",
                    "Net (USD)",
                    "reversed",
                    "closed",
                    "reduced",
                    "hedged",
                    "added",
                    "no_action",
                ],
                [
                    [
                        row["delay_seconds"],
                        row["filled"],
                        row["net_pnl_excl_fees_usd"],
                        row["behaviour_mix_counts"]["reversed"],
                        row["behaviour_mix_counts"]["closed"],
                        row["behaviour_mix_counts"]["reduced"],
                        row["behaviour_mix_counts"]["hedged"],
                        row["behaviour_mix_counts"]["added"],
                        row["behaviour_mix_counts"]["no_action"],
                    ]
                    for row in cohort["by_delay"]
                ],
            )
        )
        lines.append("")

        for delay_block in cohort["delays"]:
            delay = delay_block["delay_seconds"]
            lines.extend([f"### Delay {delay}s", ""])
            lines.extend(["#### Behaviour", ""])
            lines.extend(
                _table(
                    ["Behaviour", "n", "Share", "Unresolved", "Win rate", "Net (USD)"],
                    [
                        [
                            row["behaviour_primary"],
                            row["n"],
                            next(
                                mix["share"]
                                for mix in delay_block["behaviour_mix"]
                                if mix["behaviour_primary"] == row["behaviour_primary"]
                            ),
                            row["unresolved_n"],
                            row["win_rate"],
                            row["total_net_usd"],
                        ]
                        for row in delay_block["pnl_by_behaviour"]
                    ],
                )
            )
            lines.append("")
            lines.extend(["#### Reduction buckets", ""])
            lines.extend(
                _table(
                    ["Bucket", "n", "Unresolved", "Win rate", "Net (USD)"],
                    [
                        [row["bucket"], *_summary_cells(row)]
                        for row in delay_block["reduction_buckets"]
                    ],
                )
            )
            lines.append("")
            lines.extend(["#### Hedge effect and signal-time inventory", ""])
            lines.extend(
                _table(
                    ["Hedge", "n", "Unresolved", "Win rate", "Net (USD)"],
                    [
                        [row["bucket"], *_summary_cells(row)]
                        for row in delay_block["hedge_effect"]
                    ],
                )
            )
            lines.append("")
            lines.extend(
                _table(
                    ["Net exposure", "n", "Unresolved", "Win rate", "Net (USD)"],
                    [
                        [row["bucket"], *_summary_cells(row)]
                        for row in delay_block["inventory_at_signal"]["net_buckets"]
                    ],
                )
            )
            lines.append("")
            lines.extend(
                _table(
                    ["Hedge coverage", "n", "Unresolved", "Win rate", "Net (USD)"],
                    [
                        [row["bucket"], *_summary_cells(row)]
                        for row in delay_block["inventory_at_signal"]["hedge_buckets"]
                    ],
                )
            )
            lines.append("")

    lines.extend(
        [
            "## Diagnostics",
            "",
            f"- Trades written: {artifact['diagnostics']['rows_written']}",
            f"- Join mismatches: {artifact['diagnostics']['join_mismatches_total']}",
            f"- Fees: {artifact['diagnostics']['fees']}",
            "- Post-signal behaviour is a diagnostic label, not an entry filter.",
            "- Cohort B is a hindsight set, not a tradeable selector.",
            "",
            "## Reproduce",
            "",
            "```bash",
            "uv run python scripts/copy_trade_wallet_inventory.py",
            "uv run pytest tests/data/test_copy_trade_wallet_inventory.py -q",
            "```",
            "",
        ]
    )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


def _memberships(path: Path) -> dict[str, list[str]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    memberships = payload.get("memberships", {}).get("consistency_primary")
    if not isinstance(memberships, dict):
        _fail(f"membership artifact has no memberships.consistency_primary: {path}")
    return {
        str(month): [str(wallet) for wallet in wallets]
        for month, wallets in memberships.items()
    }


def _selected_delays(
    spec: Mapping[str, Any], requested: Sequence[int] | None
) -> list[int]:
    allowed = [int(value) for value in spec["delays_seconds"]]
    if not requested:
        return allowed
    selected = sorted({int(value) for value in requested})
    unknown = [value for value in selected if value not in allowed]
    if unknown:
        _fail(f"delay(s) {unknown} are not in the frozen ladder {allowed}")
    return selected


def _selected_cohorts(requested: Sequence[str] | None) -> list[str]:
    if not requested:
        return ["A", "B"]
    return [cohort for cohort in ("A", "B") if cohort in set(requested)]


def run(
    args: argparse.Namespace, spec: Mapping[str, Any], digest: str
) -> int:
    delays = _selected_delays(spec, args.delay)
    cohort_ids = _selected_cohorts(args.cohort)

    memberships = _memberships(args.membership)
    wallets = sorted(
        {wallet for group in memberships.values() for wallet in group}
        | set(model.COHORT_B_WALLETS)
    )
    cohorts, data_counts = SLTP.load_cohorts(
        event_frame=args.event_frame, membership_path=args.membership
    )

    cohort_blocks: dict[str, Any] = {}
    all_rows: list[dict[str, Any]] = []
    total_mismatches = 0
    inventory_totals = {
        "event_rows": 0,
        "dropped_price_rows": 0,
        "dropped_share_rows": 0,
    }
    for cohort_id in cohort_ids:
        cohort = cohorts[cohort_id]
        events, inventory_diagnostics = load_inventory_events(
            event_frame=args.event_frame,
            signals=cohort.signals,
            wallets=cohort.wallets,
        )
        behaviour = behaviour_by_signal(
            cohort.signals, events, buckets=spec["reduction_buckets"]
        )
        delay_blocks: list[dict[str, Any]] = []
        rows_by_delay: list[tuple[int, Sequence[Mapping[str, Any]]]] = []
        for delay in delays:
            rows, counters, mismatches = run_delay(
                cohort,
                delay,
                spec=spec,
                behaviour=behaviour,
            )
            all_rows.extend(rows)
            rows_by_delay.append((delay, rows))
            total_mismatches += int(mismatches)
            delay_blocks.append(
                _delay_block(
                    delay=delay,
                    rows=rows,
                    counters=counters,
                    join_mismatches=mismatches,
                    inventory_diagnostics=inventory_diagnostics,
                    spec=spec,
                )
            )
            print(
                f"  {cohort_id} {delay}s: {len(rows)} filled, "
                f"{mismatches} join mismatch(es)",
                file=sys.stderr,
                flush=True,
            )
        for key in inventory_totals:
            inventory_totals[key] += int(inventory_diagnostics[key])
        cohort_blocks[cohort_id] = {
            "id": cohort_id,
            "label": cohort.label,
            "hindsight": bool(cohort.hindsight),
            "signals_total": int(cohort.signals.height),
            "by_month": cohort.by_month(),
            "delays": delay_blocks,
            "by_delay": by_delay_table(rows_by_delay),
        }

    generated_from = {
        "code_version": config.code_version(),
        "factor_data_version": factor_data_version(),
        "event_frame_path": _display_path(args.event_frame),
        "membership_path": _display_path(args.membership),
        "registration_path": _display_path(args.registration),
        "registration_sha256": digest,
    }
    diagnostics = {
        **data_counts,
        "wallets": len(wallets),
        "inventory_events": inventory_totals["event_rows"],
        "dropped_price_rows": inventory_totals["dropped_price_rows"],
        "dropped_share_rows": inventory_totals["dropped_share_rows"],
        "rows_written": len(all_rows),
        "join_mismatches_total": int(total_mismatches),
        "fees": "not available: the tape has no fee column; net excludes fees",
        "behaviour_label": "diagnostic only; never an entry filter",
        "warnings": [
            "fees_usd stays null: the tape has no fee column",
            "a complement purchase is a hedge and never an exit",
            "post-signal behaviour is a diagnostic label, not an entry filter",
            "signal-time inventory includes same-second events",
            "oversized sells are clipped and counted as unmatched; balances never go negative",
            "unresolved positions are counted and excluded from net, never zeroed",
            "Cohort B is a hindsight set, not a tradeable selector",
        ],
    }
    method_notes = [
        "Descriptive historical simulation only; no profitability is claimed.",
        "Execution is the frozen Conservative profile with the wallet_only fill "
        "model, fixed-stake sizing and the permanent position policy.",
        "YES and NO are separate token inventories; a complement purchase is a "
        "hedge, never an exit.",
        "Signal-time inventory includes all events with timestamp <= signal_ts; "
        "post-signal behaviour uses signal_ts < timestamp <= window_end.",
        "The post-signal behaviour label is diagnostic only and never an entry "
        "filter in this study.",
        "Reduction fraction is same-side shares sold / same-side shares at the "
        "signal; with no signal-side holding it is null and bucketed as "
        "no_signal_side_holding.",
        "Fees are unavailable; net is gross minus slippage and excludes fees.",
        "Unresolved exits are counted but excluded from PnL and win rate, never "
        "zeroed.",
        "Cohort B is a hindsight set, not a tradeable selector.",
    ]
    artifact = assemble_artifact(
        generated_from=generated_from,
        settings=build_settings(spec, delays=delays),
        cohorts=cohort_blocks,
        diagnostics=diagnostics,
        method_notes=method_notes,
    )
    sorted_rows = sort_trade_rows(all_rows)
    _atomic_write_json(args.output, artifact)
    _atomic_write_parquet(args.trades, trade_rows_frame(sorted_rows))
    _atomic_write_text(args.note, render_note(_clean(artifact)))
    print(
        "copy_trade_wallet_inventory: "
        f"artifact={args.output} trades={args.trades} note={args.note}"
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--cohort",
        action="append",
        choices=("A", "B"),
        default=None,
        help="cohort to run (repeatable; default: both)",
    )
    parser.add_argument(
        "--delay",
        action="append",
        type=int,
        default=None,
        help="delay in seconds (repeatable; default: frozen ladder)",
    )
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--trades", type=Path, default=DEFAULT_TRADES)
    parser.add_argument("--note", type=Path, default=DEFAULT_NOTE)
    parser.add_argument("--note-only", action="store_true")
    parser.add_argument("--registration", type=Path, default=DEFAULT_REGISTRATION)
    parser.add_argument("--event-frame", type=Path, default=DEFAULT_EVENT_FRAME)
    parser.add_argument("--membership", type=Path, default=DEFAULT_MEMBERSHIP)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        spec, digest = load_registration(args.registration)
        if args.note_only:
            artifact = json.loads(args.output.read_text(encoding="utf-8"))
            if artifact.get("schema") != ARTIFACT_SCHEMA:
                _fail(
                    f"artifact schema is {artifact.get('schema')!r}, "
                    f"expected {ARTIFACT_SCHEMA!r}"
                )
            generated = artifact.get("generated_from") or {}
            if generated.get("registration_sha256") != digest:
                _fail(
                    "artifact registration hash mismatch: "
                    f"{generated.get('registration_sha256')!r} != {digest!r}"
                )
            _atomic_write_text(args.note, render_note(artifact))
            print(f"copy_trade_wallet_inventory: note={args.note}")
            return 0
        return run(args, spec, digest)
    except (ValueError, KeyError, OSError, pl.exceptions.PolarsError) as error:
        print(f"copy_trade_wallet_inventory: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
