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


def test_target_capped_policy_sizing_and_base_bet_at_target():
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
    # At target the cap is <= 0: the uncapped base bet is returned, not None.
    at_target = pol.next_bet(replace(st, equity_usd=10_600.0))
    assert at_target is not None and at_target.shares == 10_000.0
    assert pol.next_bet(replace(st, equity_usd=10_600.0, bets_today=1)) is None


def test_target_capped_stops_for_the_day_once_target_reached_intraday():
    pol = TargetCappedPolicy(0.5, 1.0, 10_000.0, bets_per_day=3)
    st = AccountState(
        day=2,
        bets_today=1,
        equity_usd=10_600.0,
        start_balance_usd=10_000.0,
        target_equity_usd=10_600.0,
        floor_usd=9_600.0,
        day_start_equity_usd=10_000.0,
        best_day_profit_usd=600.0,
        total_profit_usd=600.0,
    )
    assert pol.next_bet(st) is None  # reached today: the day-end check decides
    resumed = pol.next_bet(replace(st, bets_today=0))
    assert resumed is not None and resumed.shares == 10_000.0
    # Under eod monitoring a mid-day hit must not be undone by further bets.
    res = _path(_rules(max_days=3), TargetCappedPolicy(0.5, 1.0, 10_000.0, bets_per_day=3), Conventions(monitoring="eod"))
    assert res.outcome == "pass" and res.final_equity_usd == 10_600.0 and res.bets == 1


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


@dataclass(frozen=True)
class _Sequence:
    """Day 0 only: places ``bets`` in order, one per decision, then ends the day."""

    bets: tuple[BetSpec, ...]

    def next_bet(self, state: AccountState) -> BetSpec | None:
        if state.day > 0 or state.bets_today >= len(self.bets):
            return None
        return self.bets[state.bets_today]


@pytest.mark.parametrize(
    "kind, lock, breach, outcome",
    [
        ("trailing_intraday", False, "inclusive", "breach_floor"),
        ("trailing_intraday", False, "strict", "breach_floor"),
        ("trailing_intraday", True, "strict", "timeout"),
        ("trailing_eod", False, "inclusive", "timeout"),
        ("trailing_eod", True, "inclusive", "timeout"),
    ],
)
def test_trailing_intraday_vs_eod_on_same_path(kind, lock, breach, outcome):
    # Day 0, same forced path: +500 (win_prob 1.0) then -500 (win_prob 0.0). Start 10000, L 400.
    # Intraday: hwm moves at each settlement to 10500 -> floor 10100 -> equity 10000 breaches.
    #   Lock at start caps the floor at 10000, so strict (10000 < 10000) does not breach.
    # EOD: hwm moves only at day end, so the floor stays 9600 during the day -> timeout.
    rules = _rules(drawdown_kind=kind, drawdown_lock_at_start=lock, max_days=1)
    pol = _Sequence((BetSpec(0.5, 1.0, 1000.0), BetSpec(0.5, 0.0, 1000.0)))
    res = _path(rules, pol, Conventions(breach=breach))
    assert res.outcome == outcome
    assert res.final_equity_usd == 10_000.0


def test_target_capped_consistency_keeps_betting_and_passes():
    # Day 0: target 10600 reached, but best-day share 1.0 > 0.5 blocks the pass.
    # Days 1+: at target the base bet (10000 shares at 0.5, win) nets +5000 per day.
    # Day index 2: best day 5000 / total 10600 = 0.47 <= 0.5 -> pass, not a timeout.
    rules = _rules(consistency_best_day_share=0.5, max_days=20)
    res = _path(rules, TargetCappedPolicy(0.5, 1.0, 10_000.0))
    assert res.outcome == "pass"
    assert res.days == 3
    assert res.final_equity_usd == pytest.approx(20_600.0)


@pytest.mark.parametrize("bad_shares", [float("inf"), float("-inf"), float("nan"), 0.0, -1.0])
def test_inf_shares_rejected(bad_shares):
    with pytest.raises(ValueError, match="shares"):
        _path(_rules(max_days=1), FixedSharesPolicy(0.5, 0.5, bad_shares))


@pytest.mark.parametrize("price", [0.0, 1.0])
def test_price_zero_or_one_rejected(price):
    # Price 0 would give free shares on a win (engine-009).
    with pytest.raises(ValueError, match="price"):
        _path(_rules(max_days=1), FixedSharesPolicy(price, 1.0, 100.0))


@pytest.mark.parametrize("price, half_spread", [(0.5, 0.5), (0.9, 0.2)])
def test_fill_at_or_above_one_rejected(price, half_spread):
    with pytest.raises(ValueError, match="fill"):
        _path(_rules(max_days=1), FixedSharesPolicy(price, 0.5, 100.0, half_spread=half_spread))


@pytest.mark.parametrize(
    "field, value",
    [
        ("price", float("nan")),
        ("win_prob", float("nan")),
        ("win_prob", 1.5),
        ("half_spread", -0.01),
        ("half_spread", float("inf")),
    ],
)
def test_nonfinite_or_out_of_range_bet_field_names_the_field(field, value):
    base = dict(price=0.5, win_prob=0.5, shares=100.0, half_spread=0.0)
    base[field] = value
    with pytest.raises(ValueError, match=field):
        _path(_rules(max_days=1), _Sequence((BetSpec(**base),)))


def test_valid_fill_just_below_one_is_placed():
    # Boundary: fill 0.99 < 1 is legal; the bet is placed, not rejected.
    res = _path(_rules(max_days=1), FixedSharesPolicy(0.98, 1.0, 100.0, half_spread=0.01))
    assert res.bets == 1 and res.rejected_bets == 0


# --- time-limit extension (FP FAQ [13][14]) and per-bet risk cap ----------------


@dataclass(frozen=True)
class _LoseOnceThenWait:
    """One losing bet on day 0 (win_prob 0), then no bets: equity ends below start."""

    def next_bet(self, state: AccountState) -> BetSpec | None:
        if state.day == 0 and state.bets_today == 0:
            return BetSpec(price=0.5, win_prob=0.0, shares=100.0)
        return None


_EXT = dict(max_days=30, extension_days=15, extension_window_days=7)


def test_extension_taken_at_breakeven_extends_to_45_days():
    silent = FixedSharesPolicy(0.5, 0.5, 200.0, bets_per_day=0)
    res = _path(_rules(**_EXT), silent)
    assert res.outcome == "timeout" and res.days == 45


def test_extension_refused_below_breakeven():
    res = _path(_rules(**_EXT), _LoseOnceThenWait())
    assert res.final_equity_usd == 9_950.0
    assert res.outcome == "timeout" and res.days == 30


def test_extension_without_breakeven_requirement_and_disabled_without_max_days():
    res = _path(_rules(**_EXT, extension_requires_breakeven=False), _LoseOnceThenWait())
    assert res.outcome == "timeout" and res.days == 45
    silent = FixedSharesPolicy(0.5, 0.5, 200.0, bets_per_day=0)
    res = _path(_rules(max_days=None, extension_days=15, extension_window_days=7), silent)
    assert res.days == 10_000  # hard cap unchanged; no extension without a time limit


def test_max_risk_caps_shares_by_fill_for_both_policies():
    st = AccountState(
        day=0,
        bets_today=0,
        equity_usd=10_000.0,
        start_balance_usd=10_000.0,
        target_equity_usd=10_600.0,
        floor_usd=9_600.0,
        day_start_equity_usd=10_000.0,
        best_day_profit_usd=0.0,
        total_profit_usd=0.0,
    )
    fixed = FixedSharesPolicy(0.84, 0.84, 715.0, half_spread=0.01, max_risk_usd=100.0)
    assert fixed.next_bet(st).shares == pytest.approx(100.0 / 0.85)
    capped = TargetCappedPolicy(0.84, 0.84, 715.0, half_spread=0.01, max_risk_usd=100.0)
    assert capped.next_bet(st).shares == pytest.approx(100.0 / 0.85)
    # without a cap the target cap (600 / 0.15 = 4000) is above 715, so 715 stands
    assert TargetCappedPolicy(0.84, 0.84, 715.0, half_spread=0.01).next_bet(st).shares == 715.0
