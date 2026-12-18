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
        if state.bets_today >= self.bets_per_day:
            return None
        return BetSpec(
            price=self.price,
            win_prob=self.win_prob,
            shares=self.shares,
            half_spread=self.half_spread,
        )


@dataclass(frozen=True)
class TargetCappedPolicy:
    """Lever 1: like FixedSharesPolicy, but shares are cut so a win lands
    exactly on the target equity (ignoring fees), except when the pass is
    withheld by the consistency cap, as below.

    Once equity is at or above the target, the pass can still be delayed by the
    consistency cap (best-day share). If the target is reached during the
    current day, the policy stops for the day (None) so an end-of-day check is
    not undone by further bets. If a new day starts at or above the target (the
    pass was withheld), it returns the uncapped base bet (``shares``) so the path
    keeps trading and ends in pass or breach instead of stalling into a timeout.
    Also returns None when no winning bet can add profit at this fill, or when
    ``bets_per_day`` is used up.
    """

    price: float
    win_prob: float
    shares: float
    bets_per_day: int = 1
    half_spread: float = 0.0

    def next_bet(self, state: AccountState) -> BetSpec | None:
        if state.bets_today >= self.bets_per_day:
            return None
        fill = self.price + self.half_spread
        denom = 1.0 - fill  # profit per share on a win, ignoring fees
        if denom <= 0.0:
            return None  # no winning bet can add profit at this fill
        remaining = state.target_equity_usd - state.equity_usd
        if remaining <= 0.0:
            if state.bets_today > 0:
                return None  # reached today: stop and let the day-end check decide
            shares = self.shares  # at target from a prior day: pass awaits the consistency cap
        else:
            shares = min(self.shares, remaining / denom)
        return BetSpec(
            price=self.price,
            win_prob=self.win_prob,
            shares=shares,
            half_spread=self.half_spread,
        )
