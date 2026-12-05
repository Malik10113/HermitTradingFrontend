"""Wallet inventory accounting for the copy-trade study (skeleton).

One book per ``(wallet, condition_id)``.  A BUY adds shares on that token side; a
SELL reduces the side at its running average cost.  YES and NO are tracked
separately, so a complement purchase is a hedge, never an automatic exit.

The book is a deterministic state machine: no I/O, no clock, no randomness.
Same-second ordering is the caller's responsibility and must be documented.

Research only: no orders, no venue credentials, no profitability claim.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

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
        """Apply one event and return its action and post-state."""

        raise NotImplementedError("inventory.InventoryBook.apply")

    def snapshot(self) -> InventoryState:
        """Current immutable state, with derived net/gross/hedge fields."""

        raise NotImplementedError("inventory.InventoryBook.snapshot")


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
    """Build an :class:`InventoryEvent` from a normalised tape row."""

    raise NotImplementedError("inventory.event_from_row")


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

    raise NotImplementedError("inventory.behaviour_after")
