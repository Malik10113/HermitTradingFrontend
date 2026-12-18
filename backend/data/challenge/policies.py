"""Reference policies (C2).

``max_risk_usd`` (optional, both policies) caps the cash put at risk on one bet:
shares <= max_risk_usd / fill, with fill = price + half_spread (fee excluded).
FP prohibits "all-in trading: concentrating a substantial portion of allowable
risk into a single market or event" without a number, so the cap is a scenario
parameter chosen by the caller, not a firm rule.
"""

from __future__ import annotations

from dataclasses import dataclass

from backend.data.challenge.engine import AccountState, BetSpec


def _risk_capped(shares: float, fill: float, max_risk_usd: float | None) -> float:
    if max_risk_usd is None:
        return shares
    return min(shares, max_risk_usd / fill)


@dataclass(frozen=True)
class FixedSharesPolicy:
    """Same bet every time, ``bets_per_day`` bets per day."""

    price: float
    win_prob: float
    shares: float
    bets_per_day: int = 1
    half_spread: float = 0.0
    max_risk_usd: float | None = None

    def next_bet(self, state: AccountState) -> BetSpec | None:
        if state.bets_today >= self.bets_per_day:
            return None
        return BetSpec(
            price=self.price,
            win_prob=self.win_prob,
            shares=_risk_capped(self.shares, self.price + self.half_spread, self.max_risk_usd),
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
    max_risk_usd: float | None = None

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
        shares = _risk_capped(shares, fill, self.max_risk_usd)
        return BetSpec(
            price=self.price,
            win_prob=self.win_prob,
            shares=shares,
            half_spread=self.half_spread,
        )
