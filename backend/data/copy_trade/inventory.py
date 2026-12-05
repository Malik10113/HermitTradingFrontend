"""Wallet inventory accounting for the copy-trade study.

One book per ``(wallet, condition_id)``.  A BUY adds shares on that token side; a
SELL reduces the side at its running average cost.  YES and NO are tracked
separately, so a complement purchase is a hedge, never an automatic exit.

The book is a deterministic state machine: no I/O, no clock, no randomness.
Same-second ordering is the caller's responsibility: events must be applied in
``(timestamp, log_index, tx_fingerprint)`` order, and ``behaviour_after`` only
considers events with ``signal_ts < timestamp <= window_end``.

Research only: no orders, no venue credentials, no profitability claim.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

__all__ = [
    "ACTIONS",
    "BEHAVIOURS",
    "SHARE_EPSILON",
    "TOKEN_SIDES",
    "InventoryBook",
    "InventoryChange",
    "InventoryEvent",
    "InventorySpec",
    "InventoryState",
    "WalletBehaviour",
    "behaviour_after",
    "event_from_row",
    "signal_side_holdings",
]

SHARE_EPSILON = 1e-9
TOKEN_SIDES: tuple[str, ...] = ("YES", "NO")
ACTIONS: tuple[str, ...] = (
    "open_long",
    "add_long",
    "reduce_long",
    "close_long",
    "unwind_hedge",
    "hedge_long",
    "add_short",
    "reduce_short",
    "close_short",
    "open_short",
    "unmatched_sell",
)
BEHAVIOURS: tuple[str, ...] = (
    "reversed",
    "closed",
    "reduced",
    "hedged",
    "added",
    "no_action",
)

_ROW_FIELDS: tuple[str, ...] = (
    "wallet",
    "condition_id",
    "token_symbol",
    "side",
    "timestamp",
    "log_index",
    "tx_fingerprint",
    "shares",
    "price",
    "cost_usd",
)


@dataclass(frozen=True)
class InventorySpec:
    """Frozen accounting parameters."""

    share_epsilon: float = SHARE_EPSILON


@dataclass(frozen=True)
class InventoryEvent:
    """One wallet fill, normalised for inventory accounting."""

    wallet: str
    condition_id: str
    token_symbol: str
    side: str
    timestamp: int
    log_index: int
    tx_fingerprint: str
    shares: float
    price: float
    cost_usd: float


@dataclass(frozen=True)
class InventoryState:
    """Immutable snapshot of one wallet's position in one condition."""

    wallet: str
    condition_id: str
    yes_shares: float
    no_shares: float
    yes_avg_cost: float | None
    no_avg_cost: float | None
    net_shares: float
    gross_shares: float
    hedge_ratio: float | None
    realized_pnl_usd: float
    trade_count: int
    last_ts: int | None
    unmatched_sell_shares: float


@dataclass(frozen=True)
class InventoryChange:
    """The state transition caused by one event."""

    event: InventoryEvent
    action: str
    yes_shares: float
    no_shares: float
    net_shares: float
    realized_pnl_usd: float
    unmatched_sell_shares: float


def _row_field(row: Mapping[str, Any], name: str) -> Any:
    """Return ``row[name]`` or raise when the field is absent."""

    if name not in row:
        raise ValueError(f"inventory row is missing {name!r}")
    return row[name]


def _text(value: Any, name: str) -> str:
    """Return a non-empty stripped string, or raise."""

    if value is None:
        raise ValueError(f"inventory row has empty {name!r}")
    text = str(value).strip()
    if not text:
        raise ValueError(f"inventory row has empty {name!r}")
    return text


def _integer(value: Any, name: str) -> int:
    """Return an exact integer (not a bool or a fractional float), or raise."""

    if isinstance(value, bool) or value is None:
        raise ValueError(f"inventory row has invalid {name!r}: {value!r}")
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value) or value != int(value):
            raise ValueError(f"inventory row has invalid {name!r}: {value!r}")
        return int(value)
    if isinstance(value, str):
        text = value.strip()
        try:
            return int(text)
        except ValueError:
            raise ValueError(
                f"inventory row has invalid {name!r}: {value!r}"
            ) from None
    raise ValueError(f"inventory row has invalid {name!r}: {value!r}")


def _number(value: Any, name: str) -> float:
    """Return a finite float, or raise.  Booleans are not numbers here."""

    if isinstance(value, bool) or value is None:
        raise ValueError(f"inventory row has invalid {name!r}: {value!r}")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(
            f"inventory row has non-numeric {name!r}: {value!r}"
        ) from None
    if not math.isfinite(number):
        raise ValueError(f"inventory row has non-finite {name!r}: {value!r}")
    return number


@dataclass
class InventoryBook:
    """Mutable running book for one ``(wallet, condition_id)``."""

    wallet: str
    condition_id: str
    yes_shares: float = 0.0
    no_shares: float = 0.0
    yes_avg_cost: float | None = None
    no_avg_cost: float | None = None
    realized_pnl_usd: float = 0.0
    trade_count: int = 0
    last_ts: int | None = None
    unmatched_sell_shares: float = 0.0

    def apply(
        self, event: InventoryEvent, *, spec: InventorySpec = InventorySpec()
    ) -> InventoryChange:
        """Apply one event and return its action and post-state.

        Actions are decided from the pre-event balance.  A SELL larger than the
        balance is clipped to what was held; the excess is counted in
        ``unmatched_sell_shares`` rather than driving the balance negative.
        """

        epsilon = spec.share_epsilon
        side = event.token_symbol
        if side not in TOKEN_SIDES:
            raise ValueError(f"unknown token side: {side!r}")
        if event.side not in ("BUY", "SELL"):
            raise ValueError(f"unknown fill side: {event.side!r}")

        if side == "YES":
            held = self.yes_shares
            other_held = self.no_shares
            avg = self.yes_avg_cost
        else:
            held = self.no_shares
            other_held = self.yes_shares
            avg = self.no_avg_cost

        long_side = side == "YES"

        if event.side == "BUY":
            if long_side:
                if held > epsilon:
                    action = "add_long"
                elif other_held > epsilon:
                    # Buying YES against a held NO unwinds the hedge.
                    action = "unwind_hedge"
                else:
                    action = "open_long"
            else:
                if other_held > epsilon:
                    # Buying NO against a held YES is a hedge, even when a
                    # short leg is already open.
                    action = "hedge_long"
                elif held > epsilon:
                    action = "add_short"
                else:
                    action = "open_short"

            old_avg = avg if avg is not None else event.price
            new_avg = (
                event.price
                if held <= epsilon
                else (old_avg * held + event.price * event.shares)
                / (held + event.shares)
            )
            if long_side:
                self.yes_shares = held + event.shares
                self.yes_avg_cost = new_avg
            else:
                self.no_shares = held + event.shares
                self.no_avg_cost = new_avg
        else:
            if held <= epsilon:
                action = "unmatched_sell"
                self.unmatched_sell_shares += event.shares
            else:
                sold = min(event.shares, held)
                excess = event.shares - sold
                old_avg = avg if avg is not None else event.price
                self.realized_pnl_usd += sold * (event.price - old_avg)
                remaining = held - sold
                if remaining <= epsilon:
                    remaining = 0.0
                    new_avg: float | None = None
                    action = "close_long" if long_side else "close_short"
                else:
                    new_avg = old_avg
                    action = "reduce_long" if long_side else "reduce_short"
                if long_side:
                    self.yes_shares = remaining
                    self.yes_avg_cost = new_avg
                else:
                    self.no_shares = remaining
                    self.no_avg_cost = new_avg
                if excess > epsilon:
                    self.unmatched_sell_shares += excess

        self.trade_count += 1
        self.last_ts = event.timestamp
        return InventoryChange(
            event=event,
            action=action,
            yes_shares=self.yes_shares,
            no_shares=self.no_shares,
            net_shares=self.yes_shares - self.no_shares,
            realized_pnl_usd=self.realized_pnl_usd,
            unmatched_sell_shares=self.unmatched_sell_shares,
        )

    def snapshot(self) -> InventoryState:
        """Current immutable state, with derived net/gross/hedge fields."""

        epsilon = SHARE_EPSILON
        hedge_ratio = (
            min(self.yes_shares, self.no_shares) / max(self.yes_shares, self.no_shares)
            if self.yes_shares > epsilon and self.no_shares > epsilon
            else None
        )
        return InventoryState(
            wallet=self.wallet,
            condition_id=self.condition_id,
            yes_shares=self.yes_shares,
            no_shares=self.no_shares,
            yes_avg_cost=self.yes_avg_cost,
            no_avg_cost=self.no_avg_cost,
            net_shares=self.yes_shares - self.no_shares,
            gross_shares=self.yes_shares + self.no_shares,
            hedge_ratio=hedge_ratio,
            realized_pnl_usd=self.realized_pnl_usd,
            trade_count=self.trade_count,
            last_ts=self.last_ts,
            unmatched_sell_shares=self.unmatched_sell_shares,
        )


@dataclass(frozen=True)
class WalletBehaviour:
    """What the followed wallet did in the same condition after the signal."""

    signal_ts: int
    window_end: int
    side: str
    same_side_at_signal: float
    same_side_added: float
    same_side_sold: float
    complement_bought: float
    complement_sold: float
    reduction_fraction: float | None
    first_reduction_ts: int | None
    first_reduction_fraction: float | None
    closed: bool
    reduced: bool
    added: bool
    hedged: bool
    reversed: bool
    primary: str
    event_count: int


def event_from_row(row: Mapping[str, Any]) -> InventoryEvent:
    """Build an :class:`InventoryEvent` from a normalised tape row.

    Every field is validated; a missing, non-numeric or out-of-domain value
    raises ``ValueError`` rather than being guessed at.
    """

    for name in _ROW_FIELDS:
        _row_field(row, name)

    wallet = _text(row["wallet"], "wallet")
    condition_id = _text(row["condition_id"], "condition_id")
    tx_fingerprint = _text(row["tx_fingerprint"], "tx_fingerprint")

    token_symbol = _text(row["token_symbol"], "token_symbol")
    if token_symbol not in TOKEN_SIDES:
        raise ValueError(f"inventory row has invalid token_symbol: {token_symbol!r}")

    side = _text(row["side"], "side")
    if side not in ("BUY", "SELL"):
        raise ValueError(f"inventory row has invalid side: {side!r}")

    timestamp = _integer(row["timestamp"], "timestamp")
    log_index = _integer(row["log_index"], "log_index")

    shares = _number(row["shares"], "shares")
    if shares <= 0:
        raise ValueError(f"inventory row has non-positive shares: {shares!r}")

    price = _number(row["price"], "price")
    if not (0.0 < price < 1.0):
        raise ValueError(f"inventory row has out-of-range price: {price!r}")

    cost_usd = _number(row["cost_usd"], "cost_usd")

    return InventoryEvent(
        wallet=wallet,
        condition_id=condition_id,
        token_symbol=token_symbol,
        side=side,
        timestamp=timestamp,
        log_index=log_index,
        tx_fingerprint=tx_fingerprint,
        shares=shares,
        price=price,
        cost_usd=cost_usd,
    )


def _reduction_fraction(
    sold: float, at_signal: float, epsilon: float
) -> float | None:
    """Share of the original signal-time position that was sold, capped at 1.

    Shares bought after the signal are not part of the original position, so a
    sale larger than ``at_signal`` still counts as a 100% reduction.  The raw
    sold quantity stays in ``same_side_sold`` and the unmatched-sell counter
    exposes any sell the book could not cover.
    """

    if at_signal <= epsilon:
        return None
    return min(max(sold, 0.0), at_signal) / at_signal


def behaviour_after(
    *,
    signal_side: str,
    at_signal: InventoryState,
    signal_ts: int,
    events: Sequence[InventoryEvent],
    window_end: int,
    spec: InventorySpec = InventorySpec(),
) -> WalletBehaviour:
    """Classify the wallet's post-signal inventory behaviour.

    ``events`` are strictly after the signal timestamp and at or before
    ``window_end``.  A complement purchase is reported as a hedge, never as an
    exit; only a reduction of ``signal_side`` counts as one.
    """

    if signal_side not in TOKEN_SIDES:
        raise ValueError(f"unknown signal side: {signal_side!r}")

    epsilon = spec.share_epsilon
    same_side_at_signal = (
        at_signal.yes_shares if signal_side == "YES" else at_signal.no_shares
    )

    same_side_added = 0.0
    same_side_sold = 0.0
    complement_bought = 0.0
    complement_sold = 0.0
    first_reduction_ts: int | None = None
    first_reduction_fraction: float | None = None
    event_count = 0

    for event in events:
        if not (signal_ts < event.timestamp <= window_end):
            continue
        if event.token_symbol not in TOKEN_SIDES:
            raise ValueError(f"unknown token side: {event.token_symbol!r}")
        if event.side not in ("BUY", "SELL"):
            raise ValueError(f"unknown fill side: {event.side!r}")
        event_count += 1

        if event.token_symbol == signal_side:
            if event.side == "BUY":
                same_side_added += event.shares
            else:
                same_side_sold += event.shares
                if first_reduction_ts is None:
                    first_reduction_ts = event.timestamp
                    first_reduction_fraction = _reduction_fraction(
                        same_side_sold, same_side_at_signal, epsilon
                    )
        else:
            if event.side == "BUY":
                complement_bought += event.shares
            else:
                complement_sold += event.shares

    # Post-window balances follow the book's clipping rule: a sell larger than
    # the side it reduces can only flatten that side, never drive it negative.
    # The raw ``same_side_sold`` stays in the result for diagnostics; the
    # unmatched excess is the book's counter.
    yes_at = at_signal.yes_shares
    no_at = at_signal.no_shares
    if signal_side == "YES":
        yes_after = max(0.0, yes_at + same_side_added - same_side_sold)
        no_after = max(0.0, no_at + complement_bought - complement_sold)
    else:
        no_after = max(0.0, no_at + same_side_added - same_side_sold)
        yes_after = max(0.0, yes_at + complement_bought - complement_sold)
    same_side_after = yes_after if signal_side == "YES" else no_after
    net_after = yes_after - no_after

    reduction_fraction = _reduction_fraction(
        same_side_sold, same_side_at_signal, epsilon
    )

    closed = same_side_at_signal > epsilon and same_side_after <= epsilon
    reduced = (
        same_side_at_signal > epsilon
        and same_side_sold > epsilon
        and not closed
    )
    hedged = complement_bought > epsilon and same_side_sold <= epsilon
    added = (
        same_side_added > epsilon
        and same_side_sold <= epsilon
        and complement_bought <= epsilon
    )

    # A reversal flips the sign of the net exposure, so it compares the clipped
    # post-window net with the signal-time net.
    net_at = at_signal.net_shares
    reversed_ = (net_at > epsilon and net_after < -epsilon) or (
        net_at < -epsilon and net_after > epsilon
    )

    if reversed_:
        primary = "reversed"
    elif closed:
        primary = "closed"
    elif reduced:
        primary = "reduced"
    elif hedged:
        primary = "hedged"
    elif added:
        primary = "added"
    else:
        primary = "no_action"

    return WalletBehaviour(
        signal_ts=signal_ts,
        window_end=window_end,
        side=signal_side,
        same_side_at_signal=same_side_at_signal,
        same_side_added=same_side_added,
        same_side_sold=same_side_sold,
        complement_bought=complement_bought,
        complement_sold=complement_sold,
        reduction_fraction=reduction_fraction,
        first_reduction_ts=first_reduction_ts,
        first_reduction_fraction=first_reduction_fraction,
        closed=closed,
        reduced=reduced,
        added=added,
        hedged=hedged,
        reversed=reversed_,
        primary=primary,
        event_count=event_count,
    )


def signal_side_holdings(
    signals: Sequence[Mapping[str, Any]],
    events: Mapping[tuple[str, str], Sequence[InventoryEvent]],
) -> dict[int, float]:
    """Same-side wallet holding at each signal, from one monotonic book per key.

    ``signals`` are mappings carrying ``wallet``, ``condition_id``,
    ``token_symbol`` and ``timestamp``; the returned mapping is the signal's
    position in that sequence to the shares the wallet held on that token side
    at the signal, ``yes_shares`` for ``YES`` and ``no_shares`` otherwise.

    Signals are grouped by ``(wallet, condition_id)`` and consumed in
    ``(timestamp, index)`` order, so a group's book only ever moves forward.
    ``events[key]`` is already ordered by ``(timestamp, log_index,
    tx_fingerprint)``; every event with ``timestamp <= signal_ts`` is applied,
    which includes an event in the same second as the signal.  ``0.0`` is a
    real answer (no holding); the mapping never carries ``None``.
    """

    grouped: dict[tuple[str, str], list[tuple[int, int]]] = {}
    for index, signal in enumerate(signals):
        key = (str(signal["wallet"]), str(signal["condition_id"]))
        grouped.setdefault(key, []).append((int(signal["timestamp"]), index))

    holdings: dict[int, float] = {}
    for key in sorted(grouped):
        wallet, condition_id = key
        book = InventoryBook(wallet=wallet, condition_id=condition_id)
        stream = tuple(events.get(key, ()))
        cursor = 0
        for signal_ts, index in sorted(grouped[key]):
            while cursor < len(stream) and int(stream[cursor].timestamp) <= signal_ts:
                book.apply(stream[cursor])
                cursor += 1
            token_symbol = str(signals[index]["token_symbol"])
            holdings[index] = (
                book.yes_shares if token_symbol == "YES" else book.no_shares
            )
    return holdings
