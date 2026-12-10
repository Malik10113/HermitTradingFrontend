"""Point-in-time sizing plus stop-loss / take-profit simulation engine.

Pure simulation: no file I/O, no clock, no randomness.  The runner owns the
registration, the data-version gate and the artifact; this module owns the
sequential trade loop.

Design (frozen by
``docs/copy_trade_sizing_sltp_preregistration_2026-12-04.json``):

* Signals are consumed in timestamp order.  A position is opened at most once
  per ``(wallet, token_id)``; there is no pyramiding and no re-entry.
* Sizing happens at the signal, from the signal price, the bankroll from
  **closed** trades only and the current exposure counters.  Open positions are
  never marked, so a later signal cannot see an unrealised winner.
* Exit resolution is computed once per position from the immutable print path
  after the entry fill: stop, then take, then the copied wallet's sell, then
  settlement.  :func:`backend.data.copy_trade.exits.scan_exit` makes the
  trigger/priority decision; this module walks the shared liquidity pool.
* Cash and the exposure caps are released only when an exit's timestamp has
  passed, using a min-heap popped before each signal is sized.
* Profiles are applied afterwards through
  :func:`backend.data.copy_trade.model.apply_profile`, so the entry and exit
  cost arithmetic is the existing v2 arithmetic.  Fees stay ``None``: the tape
  has no fee column.

The engine keeps per-run compact trade records only long enough to aggregate
them; the runner discards each result once it has been folded into the
artifact.  Per-trade rows are returned only when ``collect_trades=True``
(tests), never in the primary run.
"""

from __future__ import annotations

import heapq
import math
import statistics
from dataclasses import dataclass
from typing import Any, Sequence

import numpy as np
import polars as pl

from backend.data.copy_trade import model
from backend.data.copy_trade.exits import scan_exit, select_reduction_trigger
from backend.data.copy_trade.sizing import (
    MARKET_CAP_USD,
    MIN_SIZE_USD,
    TOKEN_CAP_USD,
    TOTAL_OPEN_COST_CAP_USD,
    size_position,
)
from backend.data.copy_trade.sltp_contracts import (
    PROFILES,
    TICK,
    ExitSpec,
    PricePath,
    SizingSpec,
)

__all__ = [
    "BASE_BANKROLL_USD",
    "MAX_CONCURRENT_POSITIONS",
    "AdaptiveSignal",
    "PricePathIndex",
    "SignalFrame",
    "build_signal_frame",
    "simulate",
]

#: Paper bankroll the sizing bankroll is measured from.
BASE_BANKROLL_USD: float = model.PAPER_BANKROLL_USD
#: Hard concurrent-position cap (frozen: 100).
MAX_CONCURRENT_POSITIONS: int = model.MAX_CONCURRENT_POSITIONS

_PROFILE_SOURCE = {
    "frictionless": "Frictionless",
    "conservative": "Conservative",
    "stress": "Stress",
}

_COUNTER_KEYS = (
    "signals",
    "filled",
    "missed",
    "duplicate_position",
    "max_positions",
    "peak_open_positions",
    "invalid_risk",
    "capped",
    "token_cap",
    "market_cap",
    "total_exposure_cap",
    "cash",
    "below_minimum",
    "capacity_capped",
    "partial",
    "invalid_levels",
    "limit_unfilled",
    "sell_missed",
    "partial_exit",
    "no_liquidity",
    "unresolved",
    "stop_loss",
    "take_profit",
    "wallet_sell",
    "settlement",
    "missed_close",
    "closed_trades",
)


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------


class SignalFrame:
    """Column lists for one cohort's signals, built once and reused.

    The engine walks the lists by index, so a run does not rebuild Python
    objects from a Polars frame on every config.  The frame is not mutated.
    """

    __slots__ = (
        "timestamps",
        "wallets",
        "token_ids",
        "condition_codes",
        "signal_prices",
        "signal_costs",
        "window_ends",
        "settlements",
        "settlement_known",
        "resolved_ts",
        "decision_months",
        "height",
    )

    def __init__(self, frame: pl.DataFrame):
        required = {
            "wallet",
            "token_id",
            "condition_code",
            "timestamp",
            "signal_price",
            "signal_cost_usd",
            "window_end",
            "token_settlement",
            "settlement_known",
            "resolved_ts",
            "decision_month",
        }
        missing = sorted(required - set(frame.columns))
        if missing:
            raise ValueError(f"signals are missing columns: {missing}")
        self.timestamps = [int(value) for value in frame["timestamp"].to_list()]
        self.wallets = [str(value) for value in frame["wallet"].to_list()]
        self.token_ids = [int(value) for value in frame["token_id"].to_list()]
        self.condition_codes = [
            int(value) for value in frame["condition_code"].to_list()
        ]
        self.signal_prices = [
            float(value) for value in frame["signal_price"].to_list()
        ]
        self.signal_costs = [
            float(value) for value in frame["signal_cost_usd"].to_list()
        ]
        self.window_ends = [int(value) for value in frame["window_end"].to_list()]
        self.settlements = [
            None if value is None else float(value)
            for value in frame["token_settlement"].to_list()
        ]
        self.settlement_known = [
            bool(value) for value in frame["settlement_known"].to_list()
        ]
        self.resolved_ts = [
            None if value is None else int(value)
            for value in frame["resolved_ts"].to_list()
        ]
        self.decision_months = [
            str(value) for value in frame["decision_month"].to_list()
        ]
        self.height = len(self.timestamps)


def build_signal_frame(frame: pl.DataFrame) -> SignalFrame:
    """Validate and freeze the signal frame used by a cohort run."""

    return SignalFrame(frame)


@dataclass(frozen=True)
class AdaptiveSignal:
    """Signal-time adaptive levels and gates for one signal row.

    Distances are measured at the signal price and re-anchored from the entry
    VWAP by :func:`simulate`.  ``skip_reason`` is a declarative gate name
    (``chase``, ``trend``, ``vol_regime``, ``invalid_levels``,
    ``wallet_sold_before_entry``); a truthy value blocks the entry before any
    print is consumed.
    """

    stop_distance: float | None
    take_distance: float | None
    skip_reason: str | None = None
    sigma_price: float | None = None
    trend_z: float | None = None
    chase_z: float | None = None


class PricePathIndex:
    """Per-token immutable print views for the exit scan.

    Built once per cohort from a :class:`model.PrintIndex`; each call returns a
    ``PricePath`` that aliases the print arrays (no copy) between two
    timestamps.  The shared liquidity pool lives in the ``PrintIndex`` and is
    never touched here.
    """

    def __init__(self, prints: model.PrintIndex):
        spans = getattr(prints, "_slices", None)
        if not isinstance(spans, dict):
            raise TypeError(
                "PrintIndex does not expose token spans; cannot build price paths"
            )
        self._spans = {int(key): (int(a), int(b)) for key, (a, b) in spans.items()}
        self.times = prints.times
        self.prices = prints.prices
        self.notionals = prints.notionals

    def token_ids(self) -> tuple[int, ...]:
        return tuple(self._spans)

    def path(self, token_id: int, *, after_ts: int, end_ts: int) -> PricePath | None:
        span = self._spans.get(int(token_id))
        if span is None:
            return None
        start, end = span
        times = self.times[start:end]
        left = int(np.searchsorted(times, int(after_ts), side="right"))
        right = int(np.searchsorted(times, int(end_ts), side="right"))
        if right <= left:
            return None
        return PricePath(
            times=times[left:right],
            prices=self.prices[start + left : start + right],
            notionals=self.notionals[start + left : start + right],
            start=0,
        )


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def simulate(
    *,
    signals: SignalFrame,
    prints: model.PrintIndex,
    sells: model.SellIndex,
    price_paths: PricePathIndex,
    sizing: SizingSpec,
    exit_spec: ExitSpec,
    delay_s: int | None,
    profiles: Sequence[str] = PROFILES,
    collect_wallet: bool = False,
    collect_trades: bool = False,
    adaptive: Sequence[AdaptiveSignal] | None = None,
    position_policy: str = "permanent",
    wallet_positions: Sequence[float | None] | None = None,
    fraction_overrides: Sequence[float | None] | None = None,
    include_excursion: bool = True,
) -> dict[str, Any]:
    """Run one ``(delay, sizing, exit)`` configuration.

    The caller must call ``prints.reset()`` before the call: the entry and exit
    walks consume the shared print pool and the next configuration starts from
    a full pool.  Returns counters, per-profile totals and monthly aggregates,
    optional per-wallet monthly aggregates, and (tests only) trade rows.

    ``adaptive`` carries per-signal levels and gate reasons; ``None`` keeps the
    fixed-grid engine byte-identical.  ``position_policy`` is ``"permanent"``
    (one position per ``(wallet, token)`` for the whole run) or ``"reentry"``
    (a new position may open after the previous one closed).
    ``include_excursion`` builds the per-trade MFE/MAE path; it is evaluation-
    only output, so a caller that never reads it can skip the second path scan.
    """

    if position_policy not in ("permanent", "reentry"):
        raise ValueError(f"unknown position policy: {position_policy!r}")
    if adaptive is not None and len(adaptive) != signals.height:
        raise ValueError(
            "adaptive signals must match the signal frame height: "
            f"{len(adaptive)} != {signals.height}"
        )
    if wallet_positions is not None and len(wallet_positions) != signals.height:
        raise ValueError(
            "wallet positions must match the signal frame height: "
            f"{len(wallet_positions)} != {signals.height}"
        )
    if fraction_overrides is not None and len(fraction_overrides) != signals.height:
        raise ValueError(
            "fraction overrides must match the signal frame height: "
            f"{len(fraction_overrides)} != {signals.height}"
        )
    if exit_spec.wallet_exit_policy != "first_sell" and wallet_positions is None:
        raise ValueError(
            "reduction and hold policies require wallet_positions: "
            f"{exit_spec.wallet_exit_policy!r}"
        )

    counters = {key: 0 for key in _COUNTER_KEYS}
    gate_counters: dict[str, int] = {}
    bankroll = BASE_BANKROLL_USD
    cash = BASE_BANKROLL_USD
    open_cost = 0.0
    open_positions = 0
    realized_net = 0.0
    market_used: dict[int, float] = {}
    token_used: dict[tuple[str, int], float] = {}
    seen: set[tuple[str, int]] = set()
    # ``seen`` is the duplicate guard and is released on a re-entry policy;
    # ``ever_seen`` is the historical "ever held" set the missed-close counter
    # needs, so a re-entered key stays out of ``missed_close`` either way.
    ever_seen: set[tuple[str, int]] = set()
    open_heap: list[tuple[int, int, int]] = []
    sequence = 0
    signal_keys: set[tuple[str, int]] = set()

    trades: list[dict[str, Any]] = []
    legs: list[dict[str, Any]] = []

    protective = exit_spec.fill_model != "wallet_only"
    stop_bps = exit_spec.stop_bps if protective else None
    take_bps = exit_spec.take_bps if protective else None

    timestamps = signals.timestamps
    wallets = signals.wallets
    token_ids = signals.token_ids
    condition_codes = signals.condition_codes
    signal_prices = signals.signal_prices
    signal_costs = signals.signal_costs
    window_ends = signals.window_ends
    settlements = signals.settlements
    settlements_known = signals.settlement_known
    resolved_ts = signals.resolved_ts
    total = signals.height

    for index in range(total):
        signal_ts = timestamps[index]
        counters["signals"] += 1

        # Realise every exit that happened at or before this signal first.
        while open_heap and open_heap[0][0] <= signal_ts:
            _exit_ts, _seq, trade_index = heapq.heappop(open_heap)
            position = trades[trade_index]
            open_cost -= position["entry_cost_usd"]
            open_cost = 0.0 if open_cost < 1e-9 else open_cost
            open_positions -= 1
            cash += position["_raw_proceeds"]
            realized_net += position["_realized_net"]
            token_key = (position["wallet"], position["token_id"])
            if position_policy == "reentry":
                seen.discard(token_key)
            token_used[token_key] = (
                token_used.get(token_key, 0.0) - position["entry_cost_usd"]
            )
            if token_used[token_key] < 1e-9:
                token_used.pop(token_key, None)
            code = position["condition_code"]
            market_used[code] = (
                market_used.get(code, 0.0) - position["entry_cost_usd"]
            )
            if market_used[code] < 1e-9:
                market_used.pop(code, None)
            bankroll = BASE_BANKROLL_USD + realized_net

        wallet = wallets[index]
        token_id = token_ids[index]
        key = (wallet, token_id)
        signal_keys.add(key)
        adaptive_item: AdaptiveSignal | None = None
        if adaptive is not None:
            adaptive_item = adaptive[index]
            if adaptive_item.skip_reason:
                gate_key = f"skip_{adaptive_item.skip_reason}"
                gate_counters[gate_key] = gate_counters.get(gate_key, 0) + 1
                continue
        if key in seen:
            counters["duplicate_position"] += 1
            continue
        if open_positions >= MAX_CONCURRENT_POSITIONS:
            counters["max_positions"] += 1
            continue

        signal_price = signal_prices[index]
        stop_for_sizing = None
        if (
            adaptive_item is not None
            and sizing.mode == "risk_to_stop"
            and adaptive_item.stop_distance is not None
        ):
            stop_for_sizing = signal_price - adaptive_item.stop_distance
        elif sizing.mode == "risk_to_stop" and stop_bps is not None:
            stop_for_sizing = signal_price * (1.0 - float(stop_bps) / 10_000.0)

        decision = size_position(
            entry_price=signal_price,
            stop_price=stop_for_sizing,
            signal_notional_usd=signal_costs[index],
            bankroll_usd=bankroll,
            open_cost_usd=open_cost,
            token_used_usd=token_used.get(key, 0.0),
            market_used_usd=market_used.get(condition_codes[index], 0.0),
            cash_usd=cash,
            spec=sizing,
            fraction_override=(
                None if fraction_overrides is None else fraction_overrides[index]
            ),
        )
        if decision.size_usd <= 0.0:
            if decision.reason == "invalid_risk":
                counters["invalid_risk"] += 1
            else:
                _count_cap_skip(
                    counters,
                    spec=sizing,
                    bankroll=bankroll,
                    open_cost=open_cost,
                    token_used=token_used.get(key, 0.0),
                    market_used=market_used.get(condition_codes[index], 0.0),
                    cash=cash,
                )
            continue

        deadline = model.delay_deadline(signal_ts, delay_s)
        walked = prints.walk(
            token_id,
            start_ts=deadline,
            target_usd=float(decision.size_usd),
            signal_ts=signal_ts,
            price_band=None,
            reference_price=signal_price,
            window_end_ts=int(window_ends[index]),
            resolved_ts=resolved_ts[index],
        )
        if walked is None:
            counters["missed"] += 1
            continue
        (
            entry_price,
            filled_usd,
            held_shares,
            entry_prints,
            _first_price,
            _first_ts,
            entry_fill_ts,
        ) = walked
        entry_fill_ts = int(entry_fill_ts)
        if filled_usd <= 0.0 or held_shares <= 0.0:
            counters["missed"] += 1
            continue

        entry_cost = float(filled_usd)
        partial_entry = entry_cost < float(decision.size_usd) - 0.01
        if partial_entry:
            counters["partial"] += 1
            counters["capacity_capped"] += 1

        stop_price = None
        take_price = None
        if adaptive_item is not None:
            if adaptive_item.stop_distance is not None:
                stop_price = _clamp(entry_price - adaptive_item.stop_distance)
            if adaptive_item.take_distance is not None:
                take_price = _clamp(entry_price + adaptive_item.take_distance)
        else:
            if stop_bps is not None:
                stop_price = _clamp(entry_price * (1.0 - float(stop_bps) / 10_000.0))
            if take_bps is not None:
                take_price = _clamp(entry_price * (1.0 + float(take_bps) / 10_000.0))
        if (stop_price is not None and stop_price >= entry_price) or (
            take_price is not None and take_price <= entry_price
        ):
            counters["invalid_levels"] += 1
            continue

        window_end = window_ends[index]
        if window_end <= entry_fill_ts:
            window_end = entry_fill_ts + 1
        settlement_price = settlements[index]
        known = (
            bool(settlements_known[index])
            and settlement_price is not None
            and math.isfinite(float(settlement_price))
        )

        resolved = _resolve_exit(
            wallet=wallet,
            token_id=token_id,
            shares=held_shares,
            entry_fill_ts=entry_fill_ts,
            entry_price=entry_price,
            stop_price=stop_price,
            take_price=take_price,
            settlement_price=settlement_price,
            settlement_known=known,
            resolved_ts=resolved_ts[index],
            window_end=window_end,
            delay_s=delay_s,
            exit_spec=exit_spec,
            prints=prints,
            sells=sells,
            price_paths=price_paths,
            counters=counters,
            wallet_position=(
                None if wallet_positions is None else wallet_positions[index]
            ),
        )

        trade_index = len(trades)
        risk_usd = None
        if stop_price is not None and entry_price > stop_price:
            risk_usd = held_shares * (entry_price - stop_price)

        if include_excursion:
            mfe_price, mae_price = _excursion(
                price_paths, token_id, entry_fill_ts, resolved["exit_ts"], entry_price
            )
        else:
            mfe_price, mae_price = None, None

        if resolved["exit_kind"] == "unresolved":
            # The v2 rule: an unresolved position books zero net, so it can
            # never shrink the bankroll by its stake.  Its stake is returned to
            # cash when the slot is released; ``_raw_proceeds`` is that cash.
            position_proceeds = entry_cost
            position_realized_net = 0.0
        else:
            # An unresolved remainder of a partial exit books zero net too, so
            # its pro-rata share of the stake returns to cash with the proceeds.
            position_proceeds = float(resolved["raw_proceeds"]) + (
                entry_cost * float(resolved["shares_unresolved"]) / held_shares
            )
            position_realized_net = position_proceeds - entry_cost

        meta = {
            "trade_index": trade_index,
            "wallet": wallet,
            "token_id": token_id,
            "condition_code": int(condition_codes[index]),
            "exit_token_id": token_id,
            "signal_ts": signal_ts,
            "signal_month": signals.decision_months[index],
            "entry_ts": entry_fill_ts,
            "exit_ts": int(resolved["exit_ts"]),
            "exit_kind": resolved["exit_kind"],
            "remainder_kind": resolved["remainder_kind"],
            "shares": float(held_shares),
            "shares_sold": float(resolved["shares_sold"]),
            "shares_settled": float(resolved["shares_settled"]),
            "shares_unresolved": float(resolved["shares_unresolved"]),
            "shares_target": float(resolved["shares_target"]),
            "fill_shortfall_shares": float(resolved["fill_shortfall_shares"]),
            "liquidity_partial": bool(resolved["liquidity_partial"]),
            "raw_entry": float(entry_price),
            "entry_cost_usd": entry_cost,
            "stop_price": stop_price,
            "take_price": take_price,
            "stop_bps": stop_bps,
            "take_bps": take_bps,
            "fill_model": exit_spec.fill_model,
            "wallet_exit_policy": exit_spec.wallet_exit_policy,
            "wallet_reduction_threshold": (
                None
                if exit_spec.wallet_reduction_threshold is None
                else float(exit_spec.wallet_reduction_threshold)
            ),
            "wallet_reduction_fraction": resolved["wallet_reduction_fraction"],
            "wallet_at_signal_shares": (
                None
                if wallet_positions is None or wallet_positions[index] is None
                else float(wallet_positions[index])
            ),
            "policy_partial": bool(resolved["policy_partial"]),
            "risk_usd": risk_usd,
            "sizing_risk_usd": decision.risk_usd,
            "bankroll_at_entry": float(bankroll),
            "size_reason": decision.reason,
            "limit_unfilled": bool(resolved["limit_unfilled"]),
            "sell_missed": bool(resolved["sell_missed"]),
            "partial_exit": bool(resolved["partial_exit"]),
            "no_liquidity": bool(resolved["no_liquidity"]),
            "mfe_price": mfe_price,
            "mae_price": mae_price,
            "holding_seconds": max(0, int(resolved["exit_ts"]) - entry_fill_ts),
            "walk_prints_entry": int(entry_prints),
            "walk_prints_exit": int(resolved["exit_prints"]),
            "capacity_capped": partial_entry,
            "delay_bps": _delay_bps(entry_price, signal_price),
            "_raw_proceeds": position_proceeds,
            "_realized_net": position_realized_net,
        }
        if adaptive_item is not None:
            meta["level_source"] = "adaptive"
            meta["sigma_price"] = adaptive_item.sigma_price
            meta["trend_z"] = adaptive_item.trend_z
            meta["chase_z"] = adaptive_item.chase_z
        trades.append(meta)

        if resolved["shares_sold"] > 1e-9:
            legs.append(
                _leg(meta, kind="sell", shares=resolved["shares_sold"],
                     price=resolved["sell_price"])
            )
        if resolved["shares_settled"] > 0.0:
            legs.append(
                _leg(
                    meta,
                    kind="settlement",
                    shares=resolved["shares_settled"],
                    price=resolved["settlement_price"],
                )
            )
        if resolved["shares_unresolved"] > 0.0:
            legs.append(
                _leg(meta, kind="unresolved", shares=resolved["shares_unresolved"],
                     price=float("nan"))
            )

        seen.add(key)
        ever_seen.add(key)
        counters["filled"] += 1
        counters[resolved["exit_kind"]] = counters.get(resolved["exit_kind"], 0) + 1
        if resolved["shares_unresolved"] > 1e-9 and resolved["exit_kind"] != "unresolved":
            counters["unresolved"] += 1
        if resolved["limit_unfilled"]:
            counters["limit_unfilled"] += 1
        if resolved["sell_missed"]:
            counters["sell_missed"] += 1
        if resolved["partial_exit"]:
            counters["partial_exit"] += 1
        if resolved["no_liquidity"]:
            counters["no_liquidity"] += 1

        market_used[int(condition_codes[index])] = (
            market_used.get(int(condition_codes[index]), 0.0) + entry_cost
        )
        token_used[key] = token_used.get(key, 0.0) + entry_cost
        open_cost += entry_cost
        open_positions += 1
        cash -= entry_cost
        if open_positions > counters["peak_open_positions"]:
            counters["peak_open_positions"] = open_positions
        sequence += 1
        heapq.heappush(open_heap, (int(resolved["exit_ts"]), sequence, trade_index))

    counters["missed_close"] = _missed_close_count(sells, ever_seen, signal_keys)
    if adaptive is not None:
        counters.update(gate_counters)

    profile_blocks = _aggregate(
        trades=trades,
        legs=legs,
        profiles=profiles,
        collect_wallet=collect_wallet,
        collect_trades=collect_trades,
    )
    counters["closed_trades"] = sum(
        block["totals"]["closed_trades"] for block in profile_blocks.values()
    ) // max(1, len(profiles))

    result: dict[str, Any] = {
        "counters": counters,
        "profiles": profile_blocks,
    }
    if collect_trades:
        result["trades"] = [
            {
                key: value
                for key, value in trade.items()
                if not key.startswith("_")
            }
            for trade in trades
        ]
    return result


# ---------------------------------------------------------------------------
# Exit resolution
# ---------------------------------------------------------------------------


def _resolve_exit(
    *,
    wallet: str,
    token_id: int,
    shares: float,
    entry_fill_ts: int,
    entry_price: float,
    stop_price: float | None,
    take_price: float | None,
    settlement_price: float | None,
    settlement_known: bool,
    resolved_ts: int | None,
    window_end: int,
    delay_s: int | None,
    exit_spec: ExitSpec,
    prints: model.PrintIndex,
    sells: model.SellIndex,
    price_paths: PricePathIndex,
    counters: dict[str, int],
    wallet_position: float | None = None,
) -> dict[str, Any]:
    """Resolve one position's exit and walk the shared pool for the quantity."""

    policy = exit_spec.wallet_exit_policy
    # ``scan_exit`` returns before reading the path unless a protective level is
    # active, so the alias-only path view is built only when it is consumed.
    # Non-finite levels count as absent, matching its ``_level`` helper.
    stop_active = stop_price is not None and math.isfinite(float(stop_price))
    take_active = take_price is not None and math.isfinite(float(take_price))
    protective = exit_spec.fill_model != "wallet_only" and (
        stop_active or take_active
    )
    # A resolved market can no longer be traded: no print, wallet sell or
    # protective trigger at or after the resolution stamp may produce an exit.
    # An unknown resolution leaves the window bound untouched.  The two bounds
    # below carry each consumer's own semantics: ``SellIndex.first_after`` is
    # exclusive (``after_ts < ts < before_ts``) while the path, the sell scans,
    # the reduction trigger, ``scan_exit`` and the post-walk guards are
    # inclusive, so the last readable second is the one strictly before
    # resolution.  Only the exit search is bounded — the settlement stamp keeps
    # the original ``resolved_ts`` / ``window_end`` pair.
    resolved = None if resolved_ts is None else int(resolved_ts)
    inclusive_end = (
        int(window_end) if resolved is None else min(int(window_end), resolved - 1)
    )
    exclusive_end = (
        int(window_end) if resolved is None else min(int(window_end), resolved)
    )
    path = (
        price_paths.path(token_id, after_ts=entry_fill_ts, end_ts=inclusive_end)
        if protective
        else None
    ) or PricePath(times=(), prices=(), notionals=(), start=0)
    reduction_fraction: float | None = None
    if policy == "hold_to_settlement":
        # Wallet sells are ignored entirely; stop/take still apply.
        wallet_sell: tuple[int, float] | None = None
    elif policy in ("reduction_full", "reduction_proportional"):
        eligible = sells.sells_between(
            wallet, token_id, after_ts=entry_fill_ts, before_ts=inclusive_end
        )
        trigger = select_reduction_trigger(
            times=[row[0] for row in eligible],
            prices=[row[1] for row in eligible],
            shares=[row[2] for row in eligible],
            at_signal_shares=wallet_position,
            threshold=float(exit_spec.wallet_reduction_threshold),
            after_ts=entry_fill_ts,
            before_ts=inclusive_end,
        )
        if trigger is None:
            wallet_sell = None
        else:
            wallet_sell = (trigger[0], trigger[1])
            reduction_fraction = float(trigger[2])
    else:
        wallet_sell = sells.first_after(
            wallet, token_id, after_ts=entry_fill_ts, before_ts=exclusive_end
        )
    decision = scan_exit(
        price_path=path,
        entry_fill_ts=entry_fill_ts,
        stop_price=stop_price,
        take_price=take_price,
        wallet_sell=wallet_sell,
        settlement_price=settlement_price if settlement_known else None,
        settlement_known=settlement_known,
        evaluation_end=inclusive_end,
        spec=exit_spec,
    )

    result = {
        "exit_kind": "unresolved",
        "remainder_kind": None,
        "shares_sold": 0.0,
        "shares_settled": 0.0,
        "shares_unresolved": 0.0,
        "shares_target": 0.0,
        "fill_shortfall_shares": 0.0,
        "liquidity_partial": False,
        "sell_price": None,
        "settlement_price": settlement_price if settlement_known else None,
        "raw_proceeds": 0.0,
        "exit_ts": _settlement_ts(resolved_ts, window_end, entry_fill_ts),
        "exit_prints": 0,
        "limit_unfilled": False,
        "sell_missed": False,
        "partial_exit": False,
        "no_liquidity": False,
        "wallet_reduction_fraction": None,
        "policy_partial": False,
    }

    kind = decision.kind
    if kind in ("stop_loss", "take_profit"):
        start_ts = decision.fill_ts if decision.fill_ts is not None else decision.trigger_ts
        target_shares = float(shares)
        result["shares_target"] = target_shares
        consumed: list[tuple[int, float]] = []
        walked = prints.walk_shares(
            token_id,
            start_ts=int(start_ts),
            shares=target_shares,
            signal_ts=entry_fill_ts,
            price_band=None,
            reference_price=None,
            consumed=consumed,
        )
        if walked is None:
            result["no_liquidity"] = True
            _record_exit_target(
                result,
                shares=shares,
                target=target_shares,
                sold=0.0,
                policy=policy,
            )
            return _to_settlement(result, shares, settlement_known, window_end,
                                  entry_fill_ts, resolved_ts, kind=None)
        vwap, sold, used, _first_ts, last_ts = walked
        if int(last_ts) > int(inclusive_end):
            # The walk reached beyond the evaluation window: the exit is not
            # available and no print after the window may price it.
            prints.restore(consumed)
            _record_exit_target(
                result,
                shares=shares,
                target=target_shares,
                sold=0.0,
                policy=policy,
            )
            return _to_settlement(result, shares, settlement_known, window_end,
                                  entry_fill_ts, resolved_ts, kind=None)
        if exit_spec.fill_model == "trigger_limit" and decision.fill_price is not None:
            # A resting limit at the level fills at the level; the walk only
            # determines the quantity.
            price = float(decision.fill_price)
        else:
            price = float(vwap)
        result["exit_kind"] = kind
        result["shares_sold"] = float(sold)
        result["sell_price"] = price
        result["exit_ts"] = int(last_ts)
        result["exit_prints"] = int(used)
        result["raw_proceeds"] += float(sold) * price
        _record_exit_target(
            result,
            shares=shares,
            target=target_shares,
            sold=sold,
            policy=policy,
        )
        _settle_remainder(
            result,
            shares=shares,
            sold=sold,
            settlement_known=settlement_known,
            settlement_price=settlement_price,
            window_end=window_end,
            resolved_ts=resolved_ts,
            entry_fill_ts=entry_fill_ts,
        )
        return result

    if kind == "wallet_sell":
        sell_ts = int(decision.trigger_ts)
        deadline = model.delay_deadline(sell_ts, delay_s)
        target_shares = float(shares)
        if policy == "reduction_proportional":
            fraction = (
                1.0 if reduction_fraction is None else float(reduction_fraction)
            )
            target_shares = float(shares) * min(max(fraction, 0.0), 1.0)
        result["shares_target"] = target_shares
        if policy in ("reduction_full", "reduction_proportional"):
            # Kept even when the exit walk misses the window: the trigger still
            # happened, so the bucket table must see the reduction fraction.
            result["wallet_reduction_fraction"] = (
                None if reduction_fraction is None else float(reduction_fraction)
            )
        consumed = []
        walked = prints.walk_shares(
            token_id,
            start_ts=int(deadline),
            shares=target_shares,
            signal_ts=sell_ts,
            price_band=None,
            reference_price=None,
            consumed=consumed,
        )
        if walked is None:
            result["sell_missed"] = True
            _record_exit_target(
                result,
                shares=shares,
                target=target_shares,
                sold=0.0,
                policy=policy,
            )
            return _to_settlement(result, shares, settlement_known, window_end,
                                  entry_fill_ts, resolved_ts, kind=None)
        vwap, sold, used, _first_ts, last_ts = walked
        if int(last_ts) > int(inclusive_end):
            # A fill that only completes after the window is not an exit.
            prints.restore(consumed)
            result["sell_missed"] = True
            _record_exit_target(
                result,
                shares=shares,
                target=target_shares,
                sold=0.0,
                policy=policy,
            )
            return _to_settlement(result, shares, settlement_known, window_end,
                                  entry_fill_ts, resolved_ts, kind=None)
        result["exit_kind"] = "wallet_sell"
        result["shares_sold"] = float(sold)
        result["sell_price"] = float(vwap)
        result["exit_ts"] = int(last_ts)
        result["exit_prints"] = int(used)
        _record_exit_target(
            result,
            shares=shares,
            target=target_shares,
            sold=sold,
            policy=policy,
        )
        result["raw_proceeds"] += float(sold) * float(vwap)
        _settle_remainder(
            result,
            shares=shares,
            sold=sold,
            settlement_known=settlement_known,
            settlement_price=settlement_price,
            window_end=window_end,
            resolved_ts=resolved_ts,
            entry_fill_ts=entry_fill_ts,
        )
        return result

    if kind == "limit_unfilled":
        result["limit_unfilled"] = True
        return _to_settlement(result, shares, settlement_known, window_end,
                              entry_fill_ts, resolved_ts, kind=None)

    # ``settlement`` or ``unresolved``: no protective or wallet exit.
    return _to_settlement(result, shares, settlement_known, window_end,
                          entry_fill_ts, resolved_ts, kind=kind)


def _record_exit_target(
    result: dict[str, Any],
    *,
    shares: float,
    target: float,
    sold: float,
    policy: str,
) -> None:
    """Split an intended quantity into a designed remainder and a shortfall.

    ``policy_partial`` is a property of the policy: only a proportional exit
    whose intended quantity is strictly below the held position leaves a
    designed remainder.  A walk that sells less than it intended is a
    liquidity shortfall, reported separately and never counted as the policy's
    remainder.
    """

    intended = float(target)
    shortfall = max(0.0, intended - float(sold))
    result["shares_target"] = intended
    result["fill_shortfall_shares"] = shortfall
    result["liquidity_partial"] = bool(shortfall > 1e-9)
    result["policy_partial"] = bool(
        policy == "reduction_proportional"
        and intended < float(shares) - 1e-9
    )


def _to_settlement(
    result: dict[str, Any],
    shares: float,
    settlement_known: bool,
    window_end: int,
    entry_fill_ts: int,
    resolved_ts: int | None,
    *,
    kind: str | None,
) -> dict[str, Any]:
    """Hold every unsold share to settlement, or report them unresolved."""

    stamp = _settlement_ts(resolved_ts, window_end, entry_fill_ts)
    if settlement_known and result["settlement_price"] is not None:
        price = float(result["settlement_price"])
        if math.isfinite(price):
            if result["shares_sold"] > 0.0:
                # A partial exit keeps its trigger kind; the remainder settles.
                result["remainder_kind"] = "settlement"
            else:
                result["exit_kind"] = "settlement" if kind is None else kind
                result["remainder_kind"] = None
            result["shares_settled"] = float(shares) - float(result["shares_sold"])
            result["exit_ts"] = max(stamp, int(result["exit_ts"]))
            result["raw_proceeds"] += result["shares_settled"] * price
            return result
    if result["shares_sold"] > 0.0:
        result["remainder_kind"] = "unresolved"
    else:
        result["exit_kind"] = "unresolved"
    result["shares_unresolved"] = float(shares) - float(result["shares_sold"])
    result["exit_ts"] = max(stamp, int(result["exit_ts"]))
    return result


def _settle_remainder(
    result: dict[str, Any],
    *,
    shares: float,
    sold: float,
    settlement_known: bool,
    settlement_price: float | None,
    window_end: int,
    resolved_ts: int | None,
    entry_fill_ts: int,
) -> None:
    remaining = float(shares) - float(sold)
    if remaining <= 1e-9:
        return
    result["partial_exit"] = True
    if settlement_known and settlement_price is not None and math.isfinite(
        float(settlement_price)
    ):
        result["remainder_kind"] = "settlement"
        result["shares_settled"] = remaining
        result["raw_proceeds"] += remaining * float(settlement_price)
        result["exit_ts"] = max(
            int(result["exit_ts"]),
            _settlement_ts(resolved_ts, window_end, entry_fill_ts),
        )
    else:
        result["remainder_kind"] = "unresolved"
        result["shares_unresolved"] = remaining
        result["exit_ts"] = max(
            int(result["exit_ts"]),
            _settlement_ts(resolved_ts, window_end, entry_fill_ts),
        )


def _settlement_ts(resolved: int | None, window_end: int, entry_fill_ts: int) -> int:
    stamp = int(resolved) if resolved is not None else int(window_end)
    return max(stamp, int(entry_fill_ts))


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _clamp(value: float) -> float:
    return max(TICK, min(1.0 - TICK, float(value)))


def _delay_bps(entry_price: float, signal_price: float) -> float | None:
    if not math.isfinite(signal_price) or signal_price <= 0.0:
        return None
    return 10_000.0 * (entry_price - signal_price) / signal_price


def _excursion(
    price_paths: PricePathIndex,
    token_id: int,
    entry_fill_ts: int,
    exit_ts: int,
    entry_price: float,
) -> tuple[float | None, float | None]:
    """MFE/MAE prices over the holding window; evaluation only, never a decision."""

    end = max(int(exit_ts), int(entry_fill_ts))
    path = price_paths.path(token_id, after_ts=entry_fill_ts, end_ts=end)
    if path is None or len(path.prices) == 0:
        return None, None
    prices = np.asarray(path.prices, dtype=np.float64)
    finite = prices[np.isfinite(prices)]
    if finite.size == 0:
        return None, None
    return float(finite.max()), float(finite.min())


def _leg(meta: dict[str, Any], *, kind: str, shares: float, price: float) -> dict[str, Any]:
    return {
        "trade_index": meta["trade_index"],
        "wallet": meta["wallet"],
        "token_id": meta["token_id"],
        "exit_token_id": meta["exit_token_id"],
        "raw_entry": meta["raw_entry"],
        "shares": float(shares),
        "exit_kind": kind,
        "raw_exit": float(price),
        "exit_ts": meta["exit_ts"],
        "condition_code": meta["condition_code"],
        "signal_month": meta["signal_month"],
    }


def _count_cap_skip(
    counters: dict[str, int],
    *,
    spec: SizingSpec,
    bankroll: float,
    open_cost: float,
    token_used: float,
    market_used: float,
    cash: float,
) -> None:
    """Name the absolute cap that produced a zero size."""

    if TOKEN_CAP_USD - token_used <= MIN_SIZE_USD:
        counters["token_cap"] += 1
    elif MARKET_CAP_USD - market_used <= MIN_SIZE_USD:
        counters["market_cap"] += 1
    elif TOTAL_OPEN_COST_CAP_USD - open_cost <= MIN_SIZE_USD:
        counters["total_exposure_cap"] += 1
    elif cash <= MIN_SIZE_USD:
        counters["cash"] += 1
    elif float(spec.max_position_fraction) * float(bankroll) <= MIN_SIZE_USD:
        counters["below_minimum"] += 1
    else:
        counters["capped"] += 1


def _missed_close_count(
    sells: model.SellIndex,
    ever_seen: set[tuple[str, int]],
    signal_keys: set[tuple[str, int]] | None = None,
) -> int:
    """Count sells in tokens the copy never held, historically."""

    return int(sells.missed_close_count(ever_seen, signal_keys))


# ---------------------------------------------------------------------------
# Aggregation
# ---------------------------------------------------------------------------


def _aggregate(
    *,
    trades: list[dict[str, Any]],
    legs: list[dict[str, Any]],
    profiles: Sequence[str],
    collect_wallet: bool,
    collect_trades: bool = False,
) -> dict[str, Any]:
    """Fold the run's trade and leg records into per-profile aggregates.

    Per-trade rows exist only for callers that ask for them; the grid path
    skips those keys entirely instead of building then discarding them.
    """

    # Everything below is profile-invariant: derive it once per trade, not once
    # per profile.  ``row_inputs[i]`` mirrors the ``i``-th trade.
    flag_names = (
        "limit_unfilled",
        "sell_missed",
        "partial_exit",
        "no_liquidity",
        "capacity_capped",
    )
    flag_totals = dict.fromkeys(flag_names, 0)
    cap_reason_totals: dict[str, int] = {}
    row_inputs: list[
        tuple[str, float, float | None, float | None, float | None, float | None]
    ] = []
    for trade in trades:
        entry_cost = float(trade["entry_cost_usd"])
        bankroll_at_entry = float(trade["bankroll_at_entry"])
        fraction = (
            entry_cost / bankroll_at_entry if bankroll_at_entry > 0.0 else None
        )
        risk = None if trade["risk_usd"] is None else float(trade["risk_usd"])
        raw_entry = trade["raw_entry"]
        mfe_ratio: float | None = None
        mae_ratio: float | None = None
        if raw_entry > 0.0:
            if trade["mfe_price"] is not None:
                mfe_ratio = (float(trade["mfe_price"]) - raw_entry) / raw_entry
            if trade["mae_price"] is not None:
                mae_ratio = (float(trade["mae_price"]) - raw_entry) / raw_entry
        for flag in flag_names:
            if trade.get(flag):
                flag_totals[flag] += 1
        reason = str(trade["size_reason"])
        cap_reason_totals[reason] = cap_reason_totals.get(reason, 0) + 1
        row_inputs.append(
            (
                model.month_label(int(trade["exit_ts"])),
                entry_cost,
                fraction,
                risk,
                mfe_ratio,
                mae_ratio,
            )
        )
    blocks: dict[str, Any] = {}
    for profile in profiles:
        source = _PROFILE_SOURCE[profile]
        by_trade: dict[int, dict[str, float]] | None = None
        values_by_trade: list[model.ProfileValues | None] | None = None
        if collect_trades:
            profiled, _slip, _entry = model.apply_profile(legs, source)
            by_trade = {}
            for row in profiled:
                index = int(row["trade_index"])
                bucket = by_trade.setdefault(
                    index,
                    {"net": 0.0, "gross": 0.0, "slip": 0.0, "entry": 0.0, "closed": 0},
                )
                if row.get("net_pnl_excl_fees_usd") is None:
                    continue
                bucket["net"] += float(row["net_pnl_excl_fees_usd"])
                bucket["gross"] += float(row["gross_pnl_usd"])
                bucket["slip"] += float(row["slippage_cost_usd"])
                bucket["entry"] += float(row["entry_cost_usd_profiled"])
                bucket["closed"] = 1
        else:
            # The grid path needs the same five numbers, so it folds the legs
            # into one small tuple per trade without building a row dict.
            values_by_trade = [None] * len(trades)
            for leg in legs:
                values = model.profile_values(leg, source)
                if values is None:
                    continue
                index = int(leg["trade_index"])
                current = values_by_trade[index]
                if not values.closed:
                    if current is None:
                        values_by_trade[index] = values
                    continue
                if current is None or not current.closed:
                    values_by_trade[index] = values
                    continue
                # A partial exit books a sell leg and a settlement leg on the
                # same trade: add them in leg order, exactly like the buckets.
                values_by_trade[index] = current._replace(
                    entry_cost_usd=current.entry_cost_usd + values.entry_cost_usd,
                    gross_pnl_usd=current.gross_pnl_usd + values.gross_pnl_usd,
                    slippage_cost_usd=current.slippage_cost_usd
                    + values.slippage_cost_usd,
                    net_pnl_excl_fees_usd=current.net_pnl_excl_fees_usd
                    + values.net_pnl_excl_fees_usd,
                    fill_exit=values.fill_exit,
                    proceeds_usd=values.proceeds_usd,
                )

        monthly: dict[str, dict[str, Any]] = {}
        wallet_month: dict[str, dict[str, dict[str, float]]] | None = (
            {} if collect_wallet else None
        )
        closed_nets: list[tuple[int, str, int, float, str]] = []
        total_abs_wallet: dict[str, float] = {}
        total_abs_month: dict[str, float] = {}
        stop_hits = 0
        take_hits = 0
        holding_seconds: list[float] = []
        position_usd: list[float] = []
        position_fraction: list[float] = []
        risk_usd: list[float] = []
        mfe: list[float] = []
        mae: list[float] = []
        exit_kinds = {
            "wallet_sell": 0,
            "stop_loss": 0,
            "take_profit": 0,
            "settlement": 0,
            "unresolved": 0,
        }
        flags = dict(flag_totals)
        cap_reasons = dict(cap_reason_totals)
        gross_sum = 0.0
        slip_sum = 0.0
        entry_sum = 0.0
        net_sum = 0.0
        closed_count = 0

        for position, trade in enumerate(trades):
            month, entry_cost, fraction, risk, mfe_ratio, mae_ratio = row_inputs[
                position
            ]
            position_usd.append(entry_cost)
            if fraction is not None:
                position_fraction.append(fraction)
            if risk is not None:
                risk_usd.append(risk)
            if mfe_ratio is not None:
                mfe.append(mfe_ratio)
            if mae_ratio is not None:
                mae.append(mae_ratio)

            net: float | None = None
            gross = 0.0
            slip = 0.0
            used_entry = 0.0
            if values_by_trade is not None:
                values = values_by_trade[position]
                if values is not None and values.closed:
                    net = values.net_pnl_excl_fees_usd
                    gross = values.gross_pnl_usd or 0.0
                    slip = values.slippage_cost_usd or 0.0
                    used_entry = values.entry_cost_usd
            else:
                bucket = (
                    by_trade.get(trade["trade_index"])
                    if by_trade is not None
                    else None
                )
                if bucket is not None and bucket["closed"]:
                    net = bucket["net"]
                    gross = bucket["gross"]
                    slip = bucket["slip"]
                    used_entry = bucket["entry"]
            if net is None:
                exit_kinds["unresolved"] = exit_kinds.get("unresolved", 0) + 1
                continue

            net = float(net)
            gross = float(gross)
            slip = float(slip)
            used_entry = float(used_entry)
            kind = str(trade["exit_kind"])
            exit_kinds[kind] = exit_kinds.get(kind, 0) + 1
            if kind == "stop_loss":
                stop_hits += 1
            elif kind == "take_profit":
                take_hits += 1
            holding_seconds.append(float(trade["holding_seconds"]))

            closed_count += 1
            net_sum += net
            gross_sum += gross
            slip_sum += slip
            entry_sum += used_entry
            closed_nets.append(
                (
                    int(trade["exit_ts"]),
                    str(trade["wallet"]),
                    int(trade["token_id"]),
                    net,
                    month,
                )
            )
            month_bucket = monthly.setdefault(
                month,
                {
                    "month": month,
                    "trades_closed": 0,
                    "gross_pnl_usd": 0.0,
                    "slippage_cost_usd": 0.0,
                    "net_pnl_excl_fees_usd": 0.0,
                    "entry_cost_usd": 0.0,
                    "holding_seconds": 0.0,
                    "position_usd": 0.0,
                    "exit_kinds": {
                        "wallet_sell": 0,
                        "stop_loss": 0,
                        "take_profit": 0,
                        "settlement": 0,
                        "unresolved": 0,
                    },
                },
            )
            month_bucket["trades_closed"] += 1
            month_bucket["gross_pnl_usd"] += gross
            month_bucket["slippage_cost_usd"] += slip
            month_bucket["net_pnl_excl_fees_usd"] += net
            month_bucket["entry_cost_usd"] += used_entry
            month_bucket["holding_seconds"] += float(trade["holding_seconds"])
            month_bucket["position_usd"] += entry_cost
            month_bucket["exit_kinds"][kind] = (
                month_bucket["exit_kinds"].get(kind, 0) + 1
            )
            abs_net = abs(net)
            total_abs_wallet[str(trade["wallet"])] = (
                total_abs_wallet.get(str(trade["wallet"]), 0.0) + abs_net
            )
            total_abs_month[month] = total_abs_month.get(month, 0.0) + abs_net
            if wallet_month is not None:
                wallet_bucket = wallet_month.setdefault(str(trade["wallet"]), {})
                cell = wallet_bucket.setdefault(
                    month, {"net_usd": 0.0, "trades": 0}
                )
                cell["net_usd"] += net
                cell["trades"] += 1

        monthly_rows = []
        for month in sorted(monthly):
            bucket = monthly[month]
            count = bucket["trades_closed"]
            net = bucket["net_pnl_excl_fees_usd"]
            monthly_rows.append(
                {
                    "month": month,
                    "trades_closed": count,
                    "gross_pnl_usd": _round(bucket["gross_pnl_usd"]),
                    "slippage_cost_usd": _round(bucket["slippage_cost_usd"]),
                    "fees_usd": None,
                    "net_pnl_excl_fees_usd": _round(net),
                    "net_roi_on_bankroll": _round(net / BASE_BANKROLL_USD),
                    "entry_cost_usd": _round(bucket["entry_cost_usd"]),
                    "cost_bps": _bps(bucket["slippage_cost_usd"], bucket["entry_cost_usd"]),
                    "turnover_x": _round(bucket["entry_cost_usd"] / BASE_BANKROLL_USD),
                    "position_usd_avg": _round(bucket["position_usd"] / count),
                    "holding_seconds_avg": _round(
                        bucket["holding_seconds"] / count
                    ),
                    "exit_kinds": dict(bucket["exit_kinds"]),
                }
            )

        drawdown = _drawdown(closed_nets)
        wallet_total = math.fsum(total_abs_wallet.values())
        month_total = math.fsum(total_abs_month.values())
        totals = {
            "profile": profile,
            "trades_closed": closed_count,
            "filled_positions": len(trades),
            "gross_pnl_usd": _round(gross_sum),
            "slippage_cost_usd": _round(slip_sum),
            "fees_usd": None,
            "net_pnl_excl_fees_usd": _round(net_sum),
            "net_roi_on_bankroll": _round(net_sum / BASE_BANKROLL_USD),
            "entry_cost_usd": _round(entry_sum),
            "cost_bps": _bps(slip_sum, entry_sum),
            "turnover_x": _round(entry_sum / BASE_BANKROLL_USD),
            "avg_trade_net_usd": None if closed_count == 0 else _round(net_sum / closed_count),
            "avg_holding_seconds": None
            if not holding_seconds
            else _round(statistics.fmean(holding_seconds)),
            "median_holding_seconds": None
            if not holding_seconds
            else _round(statistics.median(holding_seconds)),
            "position_usd_avg": None
            if not position_usd
            else _round(statistics.fmean(position_usd)),
            "position_usd_median": None
            if not position_usd
            else _round(statistics.median(position_usd)),
            "position_fraction_avg": None
            if not position_fraction
            else _round(statistics.fmean(position_fraction)),
            "risk_usd_total": None
            if not risk_usd
            else _round(math.fsum(risk_usd)),
            "risk_usd_avg": None
            if not risk_usd
            else _round(statistics.fmean(risk_usd)),
            "stop_hit_count": stop_hits,
            "take_hit_count": take_hits,
            "stop_hit_rate": None
            if closed_count == 0
            else _round(stop_hits / closed_count),
            "take_hit_rate": None
            if closed_count == 0
            else _round(take_hits / closed_count),
            "exit_kinds": dict(exit_kinds),
            "flags": dict(flags),
            "cap_reasons": dict(sorted(cap_reasons.items())),
            "mfe_avg": None if not mfe else _round(statistics.fmean(mfe)),
            "mae_avg": None if not mae else _round(statistics.fmean(mae)),
            "max_drawdown_usd": drawdown["max_drawdown_usd"],
            "max_drawdown_pct_bankroll": drawdown["max_drawdown_pct_bankroll"],
            "top_wallet_abs_share": None
            if wallet_total <= 0.0
            else _round(max(total_abs_wallet.values()) / wallet_total),
            "top_month_abs_share": None
            if month_total <= 0.0
            else _round(max(total_abs_month.values()) / month_total),
            "wallet_count": len(total_abs_wallet),
            "closed_trades": closed_count,
        }
        block: dict[str, Any] = {
            "totals": totals,
            "monthly": monthly_rows,
            "wallet_month": wallet_month,
        }
        if collect_trades:
            block["_trade_rows"] = by_trade
        blocks[profile] = block
    return blocks


def _bps(numerator: float, denominator: float) -> float | None:
    if denominator <= 0.0:
        return None
    return _round(10_000.0 * numerator / denominator)


def _drawdown(
    closed: list[tuple[int, str, int, float, str]]
) -> dict[str, float | None]:
    if not closed:
        return {"max_drawdown_usd": None, "max_drawdown_pct_bankroll": None}
    ordered = sorted(closed, key=lambda row: (row[0], row[1], row[2]))
    cumulative = 0.0
    peak = 0.0
    worst = 0.0
    for row in ordered:
        cumulative += float(row[3])
        peak = max(peak, cumulative)
        worst = min(worst, cumulative - peak)
    return {
        "max_drawdown_usd": _round(worst),
        "max_drawdown_pct_bankroll": _round(worst / BASE_BANKROLL_USD),
    }


def _round(value: float | None) -> float | None:
    if value is None:
        return None
    number = float(value)
    if not math.isfinite(number):
        return None
    rounded = round(number, 6)
    return 0.0 if rounded == 0 else rounded
