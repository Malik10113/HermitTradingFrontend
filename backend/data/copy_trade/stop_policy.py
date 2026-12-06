"""Stop-only exit policies and their realised-equity portfolio report.

The engine already resolves a protective stop ahead of the mirrored wallet
sell. This module wires that path for the registered stop study: eight
policies (two wallet anchors x four stop widths), a per-trade row that keeps
the entry cost, and the common-entry intersection the portfolio comparison
uses.

It never re-derives a stop level by hand: the engine clamps the level from
``stop_bps`` at the realised entry VWAP, and a clamped stop at or above entry
is counted by the engine as ``invalid_levels`` rather than forced.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

from backend.data.copy_trade import portfolio, sltp
from backend.data.copy_trade.sltp_contracts import ExitSpec, SizingSpec

__all__ = [
    "WALLET_EXITS",
    "common_entry",
    "portfolio_trades",
    "row_from_trade",
    "run_policy",
    "summarise_policy",
    "validate_policy",
]

WALLET_EXITS: tuple[str, ...] = ("first_sell", "hold_to_settlement")


class StopPolicyError(ValueError):
    """A policy or row broke the frozen shape."""


def validate_policy(policy: Mapping[str, Any]) -> None:
    wallet_exit = policy.get("wallet_exit_policy")
    if wallet_exit not in WALLET_EXITS:
        raise StopPolicyError(
            f"unknown wallet exit {wallet_exit!r}; expected one of {WALLET_EXITS}"
        )
    stop_bps = policy.get("stop_bps")
    if stop_bps is not None:
        if isinstance(stop_bps, bool) or not isinstance(stop_bps, int):
            raise StopPolicyError(f"stop_bps must be an int or null: {stop_bps!r}")
        if stop_bps <= 0:
            raise StopPolicyError(f"stop_bps must be positive: {stop_bps!r}")
    policy_id = policy.get("id")
    if not isinstance(policy_id, str) or not policy_id:
        raise StopPolicyError("policy has no id")


def run_policy(
    cohort: Any,
    delay_s: int,
    policy: Mapping[str, Any],
    positions: Sequence[float | None],
    *,
    fixed_stake_usd: float,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Run one frozen policy on one cohort at one delay."""

    validate_policy(policy)
    cohort.prints.reset()
    result = sltp.simulate(
        signals=cohort.signal_frame,
        prints=cohort.prints,
        sells=cohort.sells,
        price_paths=cohort.paths,
        sizing=SizingSpec(mode="fixed_stake", fixed_stake_usd=fixed_stake_usd),
        exit_spec=ExitSpec(
            stop_bps=policy.get("stop_bps"),
            take_bps=None,
            fill_model="first_fill_past",
            wallet_exit_policy=str(policy["wallet_exit_policy"]),
            wallet_reduction_threshold=None,
        ),
        delay_s=int(delay_s),
        profiles=("conservative",),
        collect_trades=True,
        position_policy="permanent",
        wallet_positions=list(positions),
    )
    rows = [
        row_from_trade(
            cohort_id=str(cohort.cohort_id),
            delay_seconds=int(delay_s),
            policy=policy,
            trade=trade,
            pnl_row=result["profiles"]["conservative"]["_trade_rows"].get(index),
        )
        for index, trade in enumerate(result["trades"])
    ]
    return rows, result["counters"]


def row_from_trade(
    *,
    cohort_id: str,
    delay_seconds: int,
    policy: Mapping[str, Any],
    trade: Mapping[str, Any],
    pnl_row: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """One per-trade row, keeping the entry cost and the exit kind."""

    closed = bool(pnl_row and pnl_row.get("closed"))
    net = float(pnl_row["net"]) if closed else 0.0
    check = float(trade["entry_cost_usd"])
    if not math.isfinite(net) or not math.isfinite(check) or check < 0.0:
        raise StopPolicyError(
            f"non-finite or negative entry/net on policy {policy['id']!r}: "
            f"entry={check!r} net={net!r}"
        )
    return {
        "cohort": cohort_id,
        "delay_seconds": int(delay_seconds),
        "policy": str(policy["id"]),
        "wallet": str(trade["wallet"]),
        "token_id": int(trade["token_id"]),
        "signal_ts": int(trade["signal_ts"]),
        "entry_ts": int(trade["entry_ts"]),
        "exit_ts": int(trade["exit_ts"]),
        "exit_kind": str(trade["exit_kind"]),
        "stop_price": (
            None if trade["stop_price"] is None else float(trade["stop_price"])
        ),
        "entry_cost_usd": check,
        "shares": float(trade["shares"]),
        "realized_net_usd": net,
        "net_pnl_excl_fees_usd": None if trade["exit_kind"] == "unresolved" else net,
        "fees_usd": None,
    }


def _entry_key(row: Mapping[str, Any]) -> tuple[str, int, int]:
    return (str(row["wallet"]), int(row["token_id"]), int(row["signal_ts"]))


def common_entry(
    rows_by_policy: Mapping[str, Sequence[Mapping[str, Any]]]
) -> dict[str, Any]:
    """The signals entered by every policy, and each policy's common subset."""

    if not rows_by_policy:
        raise StopPolicyError("no policies supplied")
    keys_by_policy: dict[str, set[tuple[str, int, int]]] = {}
    rows_by_key: dict[str, dict[tuple[str, int, int], Mapping[str, Any]]] = {}
    for policy_id, rows in rows_by_policy.items():
        keys: set[tuple[str, int, int]] = set()
        by_key: dict[tuple[str, int, int], Mapping[str, Any]] = {}
        for row in rows:
            key = _entry_key(row)
            if key in keys:
                raise StopPolicyError(
                    f"duplicate entry {key} under policy {policy_id!r}"
                )
            keys.add(key)
            by_key[key] = row
        keys_by_policy[policy_id] = keys
        rows_by_key[policy_id] = by_key
    common = set.intersection(*keys_by_policy.values())
    return {
        "common_keys": sorted(common),
        "common_n": len(common),
        "rows": {
            policy_id: [rows_by_key[policy_id][key] for key in sorted(common)]
            for policy_id in rows_by_policy
        },
    }


def portfolio_trades(
    rows: Sequence[Mapping[str, Any]], *, start_index: int = 0
) -> list[dict[str, Any]]:
    """Map study rows to the portfolio module's required trade shape."""

    trades: list[dict[str, Any]] = []
    for offset, row in enumerate(rows):
        net = row.get("realized_net_usd")
        if net is None or not math.isfinite(float(net)):
            raise StopPolicyError(f"row has no finite realised net: {row}")
        check = float(row["entry_cost_usd"])
        if not math.isfinite(check) or check < 0.0:
            raise StopPolicyError(f"row has no finite entry cost: {row}")
        trades.append(
            {
                "trade_index": start_index + offset,
                "entry_ts": int(row["entry_ts"]),
                "exit_ts": int(row["exit_ts"]),
                "entry_cost_usd": check,
                "realized_net_usd": float(net),
                "exit_kind": str(row["exit_kind"]),
                "wallet": str(row["wallet"]),
                "token_id": int(row["token_id"]),
            }
        )
    return trades


def summarise_policy(
    rows: Sequence[Mapping[str, Any]],
    policy: Mapping[str, Any],
    *,
    base_usd: float,
) -> dict[str, Any]:
    """Trade summary plus realised-equity portfolio metrics."""

    closed = [row for row in rows if row["exit_kind"] != "unresolved"]
    nets = [float(row["realized_net_usd"]) for row in closed]
    wins = sum(1 for net in nets if net > 0.0)
    exit_mix: dict[str, int] = {}
    for row in rows:
        kind = str(row["exit_kind"])
        exit_mix[kind] = exit_mix.get(kind, 0) + 1
    summary = portfolio.summarise_portfolio(
        portfolio_trades(rows), base_usd=base_usd
    )
    return {
        "policy": str(policy["id"]),
        "wallet_exit_policy": str(policy["wallet_exit_policy"]),
        "stop_bps": policy.get("stop_bps"),
        "n": len(rows),
        "n_closed": len(closed),
        "unresolved": len(rows) - len(closed),
        "net_pnl_excl_fees_usd": math.fsum(nets),
        "mean_pnl_usd": (math.fsum(nets) / len(nets)) if nets else None,
        "win_rate": (wins / len(nets)) if nets else None,
        "exit_mix": dict(sorted(exit_mix.items())),
        "fees_usd": None,
        **summary,
    }
