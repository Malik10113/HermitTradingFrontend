"""Reference policies (C2). Bodies owned by atom F1-E1; signatures frozen."""

from __future__ import annotations

from dataclasses import dataclass

from backend.data.challenge.engine import AccountState, BetSpec


@dataclass(frozen=True)
class FixedSharesPolicy:
    """Same bet every time, ``bets_per_day`` bets per day."""

    price: float
    win_prob: float
    shares: float
    bets_per_day: int = 1
    half_spread: float = 0.0

    def next_bet(self, state: AccountState) -> BetSpec | None:
        raise NotImplementedError


@dataclass(frozen=True)
class TargetCappedPolicy:
    """Lever 1: like FixedSharesPolicy, but shares are cut so a win lands
    exactly on the target equity (never overshoots T, ignoring fees)."""

    price: float
    win_prob: float
    shares: float
    bets_per_day: int = 1
    half_spread: float = 0.0

    def next_bet(self, state: AccountState) -> BetSpec | None:
        raise NotImplementedError
