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
the path times out after max_days days (None: a hard cap of 10_000 days
applies instead and also yields ``timeout``). With an extension rule, the limit
grows once by extension_days at the first day end where at most
extension_window_days remain and (if required) equity >= start. A day truncated at
MAX_BETS_PER_DAY ends silently: the truncation is not counted in PathResult or
SimSummary, and rejected bets consume that budget.

Not modelled (declared; each is a simplification or an open item):
- Entry band is checked on the quoted price, not the fill (price + half_spread).
  A quote inside the band whose fill is outside it is admitted. Intentional.
- max_days None (ND) is not unlimited: a hard cap of 10_000 days applies and is
  reported as ``timeout``. Intentional.
- Daily reset is the simulation day boundary; there is no firm timezone.
- No settlement delay, no LFMP, no void rules.
- No live-sports hold.
- Fills are taker at price + half_spread: no book walk, no partial fills, no
  queue position.
- The fee is charged in cash at entry. FP collects it in shares on buys: same
  expected cost, different variance.
- Each bet is opened and settled within one step, so a position is marked
  (bid/mid/last) only once, at entry, under ``continuous``; there are no
  overnight or multi-step open positions and no concurrency.
- The entry band applies to entries only; there is no whole-position band.
- ``continuous`` checks run at bet steps only, not on a wallclock or a price
  path between steps.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Protocol

import numpy as np

from backend.data.challenge.closed_forms import taker_fee_usd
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
HARD_CAP_DAYS = 10_000


@dataclass(frozen=True)
class _Run:
    """Internal path record: the public result plus the floor in force at the last check."""

    result: PathResult
    floor_usd: float


def _check_conventions(conv: Conventions) -> None:
    if conv.breach not in ("strict", "inclusive"):
        raise ValueError(f"unknown breach convention: {conv.breach!r}")
    if conv.monitoring not in ("continuous", "eod"):
        raise ValueError(f"unknown monitoring convention: {conv.monitoring!r}")
    if conv.mark not in ("bid", "mid", "last"):
        raise ValueError(f"unknown mark convention: {conv.mark!r}")


def _check_bet(bet: BetSpec) -> None:
    """Reject a bet before it is placed; each error names the offending field."""
    for name in ("price", "win_prob", "shares", "half_spread"):
        value = getattr(bet, name)
        if not math.isfinite(value):
            raise ValueError(f"bet {name} must be finite: {value!r}")
    if not 0.0 < bet.price < 1.0:
        raise ValueError(f"bet price must be in (0, 1): {bet.price!r}")
    if not 0.0 <= bet.win_prob <= 1.0:
        raise ValueError(f"bet win_prob must be in [0, 1]: {bet.win_prob!r}")
    if not bet.shares > 0.0:
        raise ValueError(f"bet shares must be > 0: {bet.shares!r}")
    if not bet.half_spread >= 0.0:
        raise ValueError(f"bet half_spread must be >= 0: {bet.half_spread!r}")
    fill = bet.price + bet.half_spread
    if not fill < 1.0:
        raise ValueError(f"bet fill (price + half_spread) must be < 1: {fill!r}")


def _floor_usd(rules: FirmRules, hwm: float) -> float:
    """Current drawdown floor. Static: start - L. Trailing: hwm - L, capped at start if locked."""
    if rules.drawdown_kind == "static":
        return rules.start_balance_usd - rules.max_drawdown_usd
    if rules.drawdown_kind not in ("trailing_eod", "trailing_intraday"):
        raise ValueError(f"unknown drawdown kind: {rules.drawdown_kind!r}")
    floor = hwm - rules.max_drawdown_usd
    if rules.drawdown_lock_at_start:
        floor = min(floor, rules.start_balance_usd)
    return floor


def _breached(strict: bool, equity: float, limit: float) -> bool:
    return equity < limit if strict else equity <= limit


def _breach_at(
    rules: FirmRules, strict: bool, equity: float, hwm: float, day_start: float
) -> tuple[Outcome | None, float]:
    """Floor first, then daily. Returns (breach outcome or None, floor in force)."""
    floor = _floor_usd(rules, hwm)
    if _breached(strict, equity, floor):
        return "breach_floor", floor
    if rules.daily_loss_usd is not None and _breached(
        strict, equity, day_start - rules.daily_loss_usd
    ):
        return "breach_daily", floor
    return None, floor


def _consistent(cap: float | None, best_day_usd: float, total_usd: float) -> bool:
    """Best-day share of total profit <= cap. Undefined ratio (total <= 0) does not pass."""
    if cap is None:
        return True
    if total_usd <= 0.0:
        return False
    return best_day_usd / total_usd <= cap


def _mark_px(mark: str, bet: BetSpec, fill: float) -> float:
    if mark == "bid":
        return bet.price - bet.half_spread
    if mark == "mid":
        return bet.price
    return fill  # "last"


def _run(
    rules: FirmRules, conv: Conventions, policy: Policy, rng: np.random.Generator
) -> _Run:
    _check_conventions(conv)
    strict = conv.breach == "strict"
    continuous = conv.monitoring == "continuous"
    intraday_hwm = rules.drawdown_kind == "trailing_intraday"
    eod_hwm = rules.drawdown_kind == "trailing_eod"
    start = rules.start_balance_usd
    target_equity = start + rules.target_usd
    cap = conv.entry_cap_override if conv.entry_cap_override is not None else rules.entry_cap
    entry_floor = rules.entry_floor
    max_shares = rules.max_shares_per_event
    cons = rules.consistency_best_day_share
    n_days = HARD_CAP_DAYS if rules.max_days is None else rules.max_days
    can_extend = (
        rules.max_days is not None
        and rules.extension_days is not None
        and rules.extension_window_days is not None
    )

    cash = start
    hwm = start
    best_done = -math.inf  # best completed-day profit so far
    day_start = start
    bets = 0
    staked = 0.0
    fees = 0.0
    rejected = 0
    clipped = 0

    def done(outcome: Outcome, final: float, days: int, floor: float = math.nan) -> _Run:
        return _Run(
            PathResult(outcome, final, days, bets, staked, fees, rejected, clipped), floor
        )

    day = -1
    while day + 1 < n_days:
        day += 1
        day_start = cash
        bets_today = 0
        while bets_today < MAX_BETS_PER_DAY:
            state = AccountState(
                day=day,
                bets_today=bets_today,
                equity_usd=cash,
                start_balance_usd=start,
                target_equity_usd=target_equity,
                floor_usd=_floor_usd(rules, hwm),
                day_start_equity_usd=day_start,
                best_day_profit_usd=max(best_done, cash - day_start),
                total_profit_usd=cash - start,
            )
            bet = policy.next_bet(state)
            if bet is None:
                break
            _check_bet(bet)
            bets_today += 1
            if (entry_floor is not None and bet.price < entry_floor) or (
                cap is not None and bet.price > cap
            ):
                rejected += 1
                continue

            shares = bet.shares
            if max_shares is not None and shares > max_shares:
                shares = max_shares
                clipped += 1
            fill = bet.price + bet.half_spread
            cost = shares * fill
            fee = taker_fee_usd(shares, bet.price, rules.fee_rate, conv.fee_multiplier)
            cash -= cost + fee
            staked += cost
            fees += fee
            bets += 1

            if continuous:
                marked = cash + shares * _mark_px(conv.mark, bet, fill)
                outcome, floor = _breach_at(rules, strict, marked, hwm, day_start)
                if outcome is not None:
                    return done(outcome, marked, day + 1, floor)

            if rng.random() < bet.win_prob:
                cash += shares
            if intraday_hwm and cash > hwm:
                hwm = cash

            if continuous:
                outcome, floor = _breach_at(rules, strict, cash, hwm, day_start)
                if outcome is not None:
                    return done(outcome, cash, day + 1, floor)
                if cash >= target_equity and _consistent(
                    cons, max(best_done, cash - day_start), cash - start
                ):
                    return done("pass", cash, day + 1)

        # day end
        if eod_hwm and cash > hwm:
            hwm = cash
        if not continuous:
            outcome, floor = _breach_at(rules, strict, cash, hwm, day_start)
            if outcome is not None:
                return done(outcome, cash, day + 1, floor)
            if cash >= target_equity and _consistent(
                cons, max(best_done, cash - day_start), cash - start
            ):
                return done("pass", cash, day + 1)
        best_done = max(best_done, cash - day_start)
        if (
            can_extend
            and n_days - (day + 1) <= rules.extension_window_days
            and (not rules.extension_requires_breakeven or cash >= start)
        ):
            n_days += rules.extension_days
            can_extend = False

    return done("timeout", cash, n_days)


def simulate_path(
    rules: FirmRules, conventions: Conventions, policy: Policy, rng: np.random.Generator
) -> PathResult:
    return _run(rules, conventions, policy, rng).result


def simulate(
    rules: FirmRules, conventions: Conventions, policy: Policy, n_paths: int, seed: int
) -> SimSummary:
    """Deterministic: np.random.default_rng(seed), paths run in order."""
    if n_paths < 1:
        raise ValueError(f"n_paths must be >= 1: {n_paths!r}")
    rng = np.random.default_rng(seed)
    runs = [_run(rules, conventions, policy, rng) for _ in range(n_paths)]

    n = n_paths
    start = rules.start_balance_usd
    target = start + rules.target_usd
    counts: dict[str, int] = {"pass": 0, "breach_floor": 0, "breach_daily": 0, "timeout": 0}
    diffs: list[float] = []
    over_floor: list[float] = []
    over_target: list[float] = []
    staked: list[float] = []
    fees: list[float] = []
    days: list[int] = []
    rejected = 0
    clipped = 0
    for run in runs:
        r = run.result
        counts[r.outcome] += 1
        diffs.append(r.final_equity_usd - start)
        if r.outcome == "breach_floor":
            over_floor.append(run.floor_usd - r.final_equity_usd)
        elif r.outcome == "pass":
            over_target.append(r.final_equity_usd - target)
        staked.append(r.total_staked_usd)
        fees.append(r.fees_usd)
        days.append(r.days)
        rejected += r.rejected_bets
        clipped += r.clipped_bets

    p_pass = counts["pass"] / n
    mean_diff = math.fsum(diffs) / n
    if n > 1:
        var = math.fsum((d - mean_diff) ** 2 for d in diffs) / (n - 1)
        diff_se = math.sqrt(var / n)
    else:
        diff_se = math.nan  # sample SD undefined for one path

    return SimSummary(
        n_paths=n,
        seed=seed,
        p_pass=p_pass,
        p_pass_se=math.sqrt(p_pass * (1.0 - p_pass) / n),
        p_breach_floor=counts["breach_floor"] / n,
        p_breach_daily=counts["breach_daily"] / n,
        p_timeout=counts["timeout"] / n,
        mean_final_minus_start_usd=mean_diff,
        final_minus_start_se_usd=diff_se,
        mean_overshoot_floor_usd=(math.fsum(over_floor) / len(over_floor)) if over_floor else None,
        mean_overshoot_target_usd=(
            (math.fsum(over_target) / len(over_target)) if over_target else None
        ),
        mean_total_staked_usd=math.fsum(staked) / n,
        mean_fees_usd=math.fsum(fees) / n,
        mean_days=math.fsum(days) / n,
        rejected_bets=rejected,
        clipped_bets=clipped,
    )
