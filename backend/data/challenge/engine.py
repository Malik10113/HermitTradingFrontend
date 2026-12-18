"""Challenge path simulator (C2). Bodies owned by atom F1-E1; signatures frozen.

Step semantics (one bet): fill = price + half_spread; cost = shares * fill;
fee = fee_rate * fee_multiplier * shares * price * (1 - price), cash at entry.
Under ``continuous`` monitoring the open position is marked (bid/mid/last) and
floor/daily limits checked, then the bet settles ($1 per share with
probability win_prob, else $0) and limits and target are checked again. Under
``eod`` monitoring limits and target are checked only at day end. A breach
ends the path at the equity observed at the breach check. Target: equity >=
start + T, and best-day share <= consistency cap if set (else keep trading).
Trailing EOD floor: hwm = max(hwm, eod equity); floor = hwm - L, capped at
start when drawdown_lock_at_start. Daily limit reference: day-start equity.
Entry outside [entry_floor, cap] is rejected (counted, not placed, but it
still increments bets_today); shares above max_shares_per_event are clipped
(counted). A day ends when the policy returns None or after MAX_BETS_PER_DAY;
the path times out after max_days days (None: no limit; a hard cap of
10_000 days then applies and also yields ``timeout``).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

import numpy as np

from backend.data.challenge.rules import Conventions, FirmRules, Outcome


@dataclass(frozen=True)
class BetSpec:
    price: float
    win_prob: float
    shares: float
    half_spread: float = 0.0


@dataclass(frozen=True)
class AccountState:
    day: int  # 0-based
    bets_today: int
    equity_usd: float
    start_balance_usd: float
    target_equity_usd: float
    floor_usd: float
    day_start_equity_usd: float
    best_day_profit_usd: float
    total_profit_usd: float


class Policy(Protocol):
    def next_bet(self, state: AccountState) -> BetSpec | None:
        """Return the next bet today, or None to end the day."""


@dataclass(frozen=True)
class PathResult:
    outcome: Outcome
    final_equity_usd: float
    days: int
    bets: int
    total_staked_usd: float
    fees_usd: float
    rejected_bets: int
    clipped_bets: int


@dataclass(frozen=True)
class SimSummary:
    n_paths: int
    seed: int
    p_pass: float
    p_pass_se: float
    p_breach_floor: float
    p_breach_daily: float
    p_timeout: float
    mean_final_minus_start_usd: float
    final_minus_start_se_usd: float
    mean_overshoot_floor_usd: float | None  # O: mean (floor - final) on breach_floor; None if none
    mean_overshoot_target_usd: float | None  # U: mean (final - target) on pass; None if none
    mean_total_staked_usd: float  # S
    mean_fees_usd: float
    mean_days: float
    rejected_bets: int
    clipped_bets: int


MAX_BETS_PER_DAY = 1000


def simulate_path(
    rules: FirmRules, conventions: Conventions, policy: Policy, rng: np.random.Generator
) -> PathResult:
    raise NotImplementedError


def simulate(
    rules: FirmRules, conventions: Conventions, policy: Policy, n_paths: int, seed: int
) -> SimSummary:
    """Deterministic: np.random.default_rng(seed), paths run in order."""
    raise NotImplementedError
