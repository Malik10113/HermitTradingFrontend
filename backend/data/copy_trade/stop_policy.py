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
import statistics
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
    sizing_mode = policy.get("sizing_mode", "fixed_stake")
    if sizing_mode not in ("fixed_stake", "risk_to_stop"):
        raise StopPolicyError(
            f"unknown sizing mode {sizing_mode!r}; expected fixed_stake or risk_to_stop"
        )
    if sizing_mode == "risk_to_stop" and stop_bps is None:
        raise StopPolicyError("risk_to_stop requires a stop_bps")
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
    risk_fraction: float = 0.005,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Run one frozen policy on one cohort at one delay."""

    validate_policy(policy)
    cohort.prints.reset()
    result = sltp.simulate(
        signals=cohort.signal_frame,
        prints=cohort.prints,
        sells=cohort.sells,
        price_paths=cohort.paths,
        sizing=SizingSpec(
            mode=str(policy.get("sizing_mode", "fixed_stake")),
            fixed_stake_usd=fixed_stake_usd,
            risk_fraction=risk_fraction,
        ),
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
    gross = float(pnl_row["gross"]) if closed else None
    slippage = float(pnl_row["slip"]) if closed else None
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
        "entry_price": float(trade["raw_entry"]),
        "shares": float(trade["shares"]),
        "realized_net_usd": net,
        "net_pnl_excl_fees_usd": None if trade["exit_kind"] == "unresolved" else net,
        "gross_pnl_usd": gross,
        "slippage_usd": slippage,
        "fees_usd": None,
        "holding_seconds": int(trade["holding_seconds"]),
        "bankroll_at_entry": float(trade["bankroll_at_entry"]),
        "risk_usd": (
            None if trade.get("risk_usd") is None else float(trade["risk_usd"])
        ),
        "size_reason": trade.get("size_reason"),
        "capacity_capped": bool(trade.get("capacity_capped")),
        "mfe_price": None if trade.get("mfe_price") is None else float(trade["mfe_price"]),
        "mae_price": None if trade.get("mae_price") is None else float(trade["mae_price"]),
        "signal_month": str(trade.get("signal_month")),
        "market_code": int(trade.get("condition_code")),
        "sizing_mode": str(policy.get("sizing_mode", "fixed_stake")),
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
    counters: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Trade summary plus realised-equity portfolio metrics."""

    closed = [row for row in rows if row["exit_kind"] != "unresolved"]
    nets = [float(row["realized_net_usd"]) for row in closed]
    wins = sum(1 for net in nets if net > 0.0)
    exit_mix: dict[str, int] = {}
    for row in rows:
        kind = str(row["exit_kind"])
        exit_mix[kind] = exit_mix.get(kind, 0) + 1
    entry_cost = math.fsum(float(row["entry_cost_usd"]) for row in rows)
    gross = math.fsum(
        float(row["gross_pnl_usd"])
        for row in rows
        if row.get("gross_pnl_usd") is not None
    )
    slippage = math.fsum(
        float(row["slippage_usd"])
        for row in rows
        if row.get("slippage_usd") is not None
    )
    holding = [int(row.get("holding_seconds", 0)) for row in rows]
    mfe = [
        (float(row["mfe_price"]) - float(row.get("entry_price") or 0.0))
        * float(row.get("shares") or 0.0)
        for row in rows
        if row.get("mfe_price") is not None and row.get("entry_price") is not None
    ]
    mae = [
        (float(row.get("entry_price") or 0.0) - float(row["mae_price"]))
        * float(row.get("shares") or 0.0)
        for row in rows
        if row.get("mae_price") is not None and row.get("entry_price") is not None
    ]
    positions = [float(row["entry_cost_usd"]) for row in rows]
    pct_bankroll = [
        float(row["entry_cost_usd"]) / float(row["bankroll_at_entry"])
        for row in rows
        if row.get("bankroll_at_entry")
    ]
    risks = [
        float(row["risk_usd"])
        for row in rows
        if row.get("risk_usd") is not None
    ]
    net_by_wallet: dict[str, float] = {}
    net_by_month: dict[str, float] = {}
    monthly_path: dict[str, float] = {}
    for row in closed:
        net = float(row["realized_net_usd"])
        wallet = str(row["wallet"])
        month = str(row.get("signal_month") or "unknown")
        net_by_wallet[wallet] = net_by_wallet.get(wallet, 0.0) + net
        net_by_month[month] = net_by_month.get(month, 0.0) + net
        monthly_path[month] = monthly_path.get(month, 0.0) + net

    def abs_share(values: Mapping[str, float]) -> float | None:
        total = math.fsum(abs(value) for value in values.values())
        if total <= 0.0:
            return None
        return max(abs(value) for value in values.values()) / total

    cap_keys = (
        "max_positions",
        "capped",
        "invalid_risk",
        "invalid_levels",
        "capacity_capped",
        "partial",
        "duplicate_position",
        "no_liquidity",
    )
    cap_reasons = {
        key: int(counters[key])
        for key in cap_keys
        if counters is not None and key in counters and int(counters[key]) > 0
    }
    summary = portfolio.summarise_portfolio(
        portfolio_trades(rows), base_usd=base_usd
    )
    return {
        "policy": str(policy["id"]),
        "wallet_exit_policy": str(policy["wallet_exit_policy"]),
        "sizing_mode": str(policy.get("sizing_mode", "fixed_stake")),
        "stop_bps": policy.get("stop_bps"),
        "n": len(rows),
        "n_closed": len(closed),
        "unresolved": len(rows) - len(closed),
        "gross_pnl_usd": gross,
        "slippage_usd": slippage,
        "fees_usd": None,
        "net_pnl_excl_fees_usd": math.fsum(nets),
        "mean_pnl_usd": (math.fsum(nets) / len(nets)) if nets else None,
        "roi": (math.fsum(nets) / entry_cost) if entry_cost > 0.0 else None,
        "cost_bps": (
            (slippage / entry_cost) * 10_000.0 if entry_cost > 0.0 else None
        ),
        "turnover": (entry_cost / base_usd) if base_usd > 0.0 else None,
        "win_rate": (wins / len(nets)) if nets else None,
        "exit_mix": dict(sorted(exit_mix.items())),
        "stop_hit_rate": (
            exit_mix.get("stop_loss", 0) / len(rows) if rows else None
        ),
        "take_hit_rate": (
            exit_mix.get("take_profit", 0) / len(rows) if rows else None
        ),
        "average_holding_seconds": (
            math.fsum(holding) / len(holding) if holding else None
        ),
        "median_holding_seconds": statistics.median(holding) if holding else None,
        "mfe_usd_mean": (math.fsum(mfe) / len(mfe)) if mfe else None,
        "mae_usd_mean": (math.fsum(mae) / len(mae)) if mae else None,
        "average_position_usd": (
            math.fsum(positions) / len(positions) if positions else None
        ),
        "median_position_usd": statistics.median(positions) if positions else None,
        "average_position_pct_bankroll": (
            math.fsum(pct_bankroll) / len(pct_bankroll) if pct_bankroll else None
        ),
        "average_risk_usd": (math.fsum(risks) / len(risks)) if risks else None,
        "cap_reasons": cap_reasons,
        "top_wallet_abs_share": abs_share(net_by_wallet),
        "top_month_abs_share": abs_share(net_by_month),
        "monthly_path": dict(sorted(monthly_path.items())),
        **summary,
    }
