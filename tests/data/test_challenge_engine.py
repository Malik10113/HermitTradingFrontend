"""Focused unit tests for the challenge path simulator and reference policies (C2).

Tiny deterministic setups: win_prob 0.0 or 1.0 forces outcomes, so each expected
value below is exact arithmetic on the dollar figures in the comments.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Callable

import numpy as np
import pytest

from backend.data.challenge.closed_forms import gamblers_ruin_pass
from backend.data.challenge.engine import AccountState, BetSpec, simulate, simulate_path
from backend.data.challenge.policies import FixedSharesPolicy, TargetCappedPolicy
from backend.data.challenge.rules import Conventions, FirmRules


def _rules(**kw) -> FirmRules:
    base = dict(
        firm="synthetic",
        plan="unit",
        start_balance_usd=10_000.0,
        target_usd=600.0,
        max_drawdown_usd=400.0,
        drawdown_kind="static",
        drawdown_lock_at_start=False,
        fee_rate=0.0,
    )
    base.update(kw)
    return FirmRules(**base)


def _path(rules: FirmRules, policy, conv: Conventions | None = None, seed: int = 0):
    return simulate_path(rules, conv or Conventions(), policy, np.random.default_rng(seed))


@dataclass
class _Scripted:
    """Places ``bet_for(day)`` on the first decision of each day; records every state seen."""

    bet_for: Callable[[int], BetSpec | None]
    seen: list[AccountState] = field(default_factory=list)

    def next_bet(self, state: AccountState) -> BetSpec | None:
        self.seen.append(state)
        if state.bets_today > 0:
            return None
        return self.bet_for(state.day)


@dataclass
class _WinsOnDayZeroThenSmall:
    """Day 0: 1200 shares at 0.5 win (+600). Later days: 200 shares win (+100)."""

    def next_bet(self, state: AccountState) -> BetSpec | None:
        if state.bets_today > 0:
            return None
        return BetSpec(price=0.5, win_prob=1.0, shares=1200.0 if state.day == 0 else 200.0)


@pytest.mark.parametrize(
    "lock, expected_floor_after_day0",
    [(True, 10_000.0), (False, 10_100.0)],
)
def test_trailing_eod_floor_rises_and_locks_at_start(lock, expected_floor_after_day0):
    # Day 0: 1000 shares at 0.5 win -> equity 10500. hwm 10500 -> floor 10100, or
    # min(10100, start=10000) when locked at start.
    rules = _rules(drawdown_kind="trailing_eod", drawdown_lock_at_start=lock, max_days=3)
    pol = _Scripted(lambda day: BetSpec(0.5, 1.0, 1000.0) if day == 0 else None)
    res = _path(rules, pol)
    first_calls = [s.floor_usd for s in pol.seen if s.bets_today == 0]
    assert first_calls == [9_600.0, expected_floor_after_day0, expected_floor_after_day0]
    assert res.outcome == "timeout"
    assert res.final_equity_usd == 10_500.0
    assert res.days == 3


def test_daily_loss_breach_when_floor_holds():
    # One bet loses 250 -> 9750. Daily limit 9800 trips; static floor 9600 does not.
    rules = _rules(daily_loss_usd=200.0, max_days=5)
    res = _path(rules, FixedSharesPolicy(0.5, 0.0, 500.0))
    assert res.outcome == "breach_daily"
    assert res.final_equity_usd == 9_750.0
    assert res.days == 1 and res.bets == 1


@pytest.mark.parametrize(
    "breach, outcome",
    [("inclusive", "breach_floor"), ("strict", "breach_daily")],
)
def test_floor_breach_takes_precedence_over_daily(breach, outcome):
    # Equity 9750 equals the floor (9750) and is below the daily limit (9800).
    # Inclusive: floor trips and wins. Strict: 9750 < 9750 is false, so only daily trips.
    rules = _rules(max_drawdown_usd=250.0, daily_loss_usd=200.0, max_days=5)
    res = _path(rules, FixedSharesPolicy(0.5, 0.0, 500.0), Conventions(breach=breach))
    assert res.outcome == outcome
    assert res.final_equity_usd == 9_750.0


def test_bid_mark_breaches_under_continuous_but_not_under_eod():
    # half_spread 0.25 -> fill 0.75, cost 1500 for 2000 shares -> cash 8500.
    # Bid mark = 0.25 per share -> marked equity 9000 < floor 9600 (continuous).
    # Under eod the bet wins (+2000) -> 10500 at day end, no breach, timeout.
    rules = _rules(max_days=1)
    pol = FixedSharesPolicy(0.5, 1.0, 2000.0, half_spread=0.25)
    cont = _path(rules, pol, Conventions(mark="bid", monitoring="continuous"))
    eod = _path(rules, pol, Conventions(mark="bid", monitoring="eod"))
    assert cont.outcome == "breach_floor" and cont.final_equity_usd == 9_000.0
    assert eod.outcome == "timeout" and eod.final_equity_usd == 10_500.0


def test_overshoot_floor_is_floor_minus_final_on_breach_paths():
    rules = _rules(max_days=1)
    pol = FixedSharesPolicy(0.5, 1.0, 2000.0, half_spread=0.25)
    s = simulate(rules, Conventions(mark="bid"), pol, 4, 7)
    assert s.p_breach_floor == 1.0
    assert s.mean_overshoot_floor_usd == pytest.approx(600.0)  # 9600 - 9000
    assert s.mean_overshoot_target_usd is None


def test_entry_cap_rejects_then_override_admits():
    rules = _rules(entry_cap=0.85, max_days=1)
    pol = FixedSharesPolicy(0.9, 1.0, 100.0)
    rej = _path(rules, pol)
    assert rej.outcome == "timeout"
    assert rej.rejected_bets == 1 and rej.bets == 0
    assert rej.final_equity_usd == 10_000.0
    acc = _path(rules, pol, Conventions(entry_cap_override=0.95))
    assert acc.rejected_bets == 0 and acc.bets == 1
    assert acc.final_equity_usd == pytest.approx(10_010.0)  # cost 90, win +100


def test_entry_floor_rejects_low_price():
    rules = _rules(entry_floor=0.2, max_days=1)
    res = _path(rules, FixedSharesPolicy(0.1, 1.0, 100.0))
    assert res.rejected_bets == 1 and res.bets == 0


def test_share_clipping_counts_and_caps_stake():
    # Each 200-share bet is clipped to 100: cost 50, win +100 -> net +50 per bet.
    rules = _rules(max_shares_per_event=100.0, max_days=1)
    res = _path(rules, FixedSharesPolicy(0.5, 1.0, 200.0, bets_per_day=2))
    assert res.clipped_bets == 2 and res.bets == 2
    assert res.total_staked_usd == pytest.approx(100.0)
    assert res.final_equity_usd == pytest.approx(10_100.0)


def test_consistency_cap_delays_pass_until_best_day_share_allows_it():
    # Day 0 profit 600 = total -> share 1.0 > 0.5, no pass although target is met.
    # Day k profit 600 + 100k: share 600/(600+100k) <= 0.5 first at k = 6.
    rules = _rules(consistency_best_day_share=0.5, max_days=20)
    res = _path(rules, _WinsOnDayZeroThenSmall())
    assert res.outcome == "pass"
    assert res.days == 7
    assert res.final_equity_usd == pytest.approx(11_200.0)


def test_target_capped_policy_lands_exactly_on_target():
    # Remaining 600 / (1 - 0.5) = 1200 shares; cost 600, win +1200 -> equity 10600.
    res = _path(_rules(max_days=3), TargetCappedPolicy(0.5, 1.0, 10_000.0))
    assert res.outcome == "pass"
    assert res.final_equity_usd == 10_600.0
    assert res.days == 1 and res.bets == 1
    assert res.total_staked_usd == pytest.approx(600.0)


def test_target_capped_policy_sizing_and_none_at_target():
    st = AccountState(
        day=0,
        bets_today=0,
        equity_usd=10_300.0,
        start_balance_usd=10_000.0,
        target_equity_usd=10_600.0,
        floor_usd=9_600.0,
        day_start_equity_usd=10_300.0,
        best_day_profit_usd=0.0,
        total_profit_usd=300.0,
    )
    pol = TargetCappedPolicy(0.5, 1.0, 10_000.0, half_spread=0.1)  # fill 0.6, denom 0.4
    bet = pol.next_bet(st)
    assert bet is not None and bet.shares == pytest.approx(300.0 / 0.4)
    assert pol.next_bet(replace(st, equity_usd=10_600.0)) is None


def test_timeout_after_max_days_and_hard_cap_when_unlimited():
    silent = FixedSharesPolicy(0.5, 0.5, 200.0, bets_per_day=0)
    res = _path(_rules(max_days=7), silent)
    assert res.outcome == "timeout" and res.days == 7
    assert res.bets == 0 and res.final_equity_usd == 10_000.0

    res_unlimited = _path(_rules(max_days=None), silent)
    assert res_unlimited.outcome == "timeout" and res_unlimited.days == 10_000

    s = simulate(_rules(max_days=7), Conventions(), silent, 10, 3)
    assert s.p_timeout == 1.0
    assert s.mean_days == 7.0
    assert s.mean_overshoot_floor_usd is None and s.mean_overshoot_target_usd is None
    assert s.final_minus_start_se_usd == 0.0


def test_invalid_bet_is_rejected():
    with pytest.raises(ValueError):
        _path(_rules(max_days=1), FixedSharesPolicy(1.2, 0.5, 10.0))


def test_simulate_rejects_zero_paths():
    with pytest.raises(ValueError):
        simulate(_rules(), Conventions(), FixedSharesPolicy(0.5, 0.5, 200.0), 0, 1)


def test_gamblers_ruin_downward_branch_matches_direct_formula():
    def direct(i: int, n: int, p: float) -> float:
        q = 1.0 - p
        return (1 - (q / p) ** i) / (1 - (q / p) ** n)

    assert gamblers_ruin_pass(3, 10, 0.4) == pytest.approx(direct(3, 10, 0.4))
    assert gamblers_ruin_pass(5, 11, 0.5) == pytest.approx(5 / 11)


def test_gamblers_ruin_edges_and_large_n_are_finite():
    assert gamblers_ruin_pass(0, 10, 0.6) == 0.0
    assert gamblers_ruin_pass(10, 10, 0.4) == 1.0
    assert gamblers_ruin_pass(4, 10, 0.0) == 0.0
    assert gamblers_ruin_pass(4, 10, 1.0) == 1.0
    for p in (0.3, 0.45, 0.55, 0.7):
        v = gamblers_ruin_pass(500, 1000, p)
        assert 0.0 <= v <= 1.0 and np.isfinite(v)
    assert gamblers_ruin_pass(500, 1000, 0.45) < 0.5 < gamblers_ruin_pass(500, 1000, 0.55)
