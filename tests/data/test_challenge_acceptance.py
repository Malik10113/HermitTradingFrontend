"""Frozen acceptance harness for the challenge engine (C2).

Executors and reviewers must not edit this file. Oracles: gambler's-ruin
closed forms on a dollar lattice and the optional-stopping identity
E[final - start] = sum of per-bet expected value (zero for fair, fee-free bets).
"""

from __future__ import annotations

import math

import pytest

from backend.data.challenge.closed_forms import gamblers_ruin_pass, taker_fee_usd, zero_edge_ceiling
from backend.data.challenge.engine import simulate
from backend.data.challenge.policies import FixedSharesPolicy
from backend.data.challenge.rules import Conventions, FirmRules

N = 20_000
SEED = 20261218


def _rules(**kw) -> FirmRules:
    base = dict(
        firm="synthetic",
        plan="lattice",
        start_balance_usd=10_000.0,
        target_usd=600.0,
        max_drawdown_usd=400.0,
        drawdown_kind="static",
        drawdown_lock_at_start=False,
        fee_rate=0.0,
    )
    base.update(kw)
    return FirmRules(**base)


def _within(observed: float, expected: float, se: float, k: float = 4.0) -> bool:
    return abs(observed - expected) <= k * max(se, 1e-12)


def test_closed_forms():
    assert zero_edge_ceiling(600.0, 400.0) == pytest.approx(0.4)
    assert gamblers_ruin_pass(4, 10, 0.5) == pytest.approx(0.4)
    q = 0.45 / 0.55
    assert gamblers_ruin_pass(4, 10, 0.55) == pytest.approx((1 - q**4) / (1 - q**10))
    assert taker_fee_usd(100.0, 0.5, 0.05) == pytest.approx(1.25)
    assert taker_fee_usd(100.0, 0.5, 0.05, 2.0) == pytest.approx(2.5)


def test_fair_lattice_inclusive_matches_ceiling():
    s = simulate(_rules(), Conventions(breach="inclusive"), FixedSharesPolicy(0.5, 0.5, 200.0), N, SEED)
    assert _within(s.p_pass, 0.4, s.p_pass_se)
    assert s.p_pass <= zero_edge_ceiling(600.0, 400.0) + 4 * s.p_pass_se
    assert s.mean_overshoot_target_usd in (None, pytest.approx(0.0))


def test_fair_lattice_strict_breach_shifts_floor_one_step():
    s = simulate(_rules(), Conventions(breach="strict"), FixedSharesPolicy(0.5, 0.5, 200.0), N, SEED)
    assert _within(s.p_pass, gamblers_ruin_pass(5, 11, 0.5), s.p_pass_se)


def test_biased_lattice_matches_gamblers_ruin():
    s = simulate(_rules(), Conventions(breach="inclusive"), FixedSharesPolicy(0.5, 0.55, 200.0), N, SEED)
    assert _within(s.p_pass, gamblers_ruin_pass(4, 10, 0.55), s.p_pass_se)


@pytest.mark.parametrize("monitoring", ["continuous", "eod"])
def test_optional_stopping_identity_zero_edge(monitoring):
    rules = _rules(
        plan="fp_like",
        drawdown_kind="trailing_eod",
        drawdown_lock_at_start=True,
        daily_loss_usd=200.0,
        max_days=45,
    )
    pol = FixedSharesPolicy(0.3, 0.3, 300.0, bets_per_day=2)
    s = simulate(rules, Conventions(monitoring=monitoring), pol, N, SEED)
    assert _within(s.mean_final_minus_start_usd, 0.0, s.final_minus_start_se_usd)
    total = s.p_pass + s.p_breach_floor + s.p_breach_daily + s.p_timeout
    assert total == pytest.approx(1.0)


def test_fees_are_the_only_drift_for_fair_bets():
    rules = _rules(fee_rate=0.05)
    s = simulate(rules, Conventions(fee_multiplier=2.0), FixedSharesPolicy(0.5, 0.5, 200.0), N, SEED)
    assert s.mean_fees_usd > 0
    assert _within(s.mean_final_minus_start_usd, -s.mean_fees_usd, s.final_minus_start_se_usd)
    assert s.p_pass < 0.4


def test_entry_cap_rejects_and_determinism():
    rules = _rules(entry_cap=0.85, max_days=5)
    pol = FixedSharesPolicy(0.9, 0.9, 100.0)
    s = simulate(rules, Conventions(), pol, 200, SEED)
    assert s.rejected_bets > 0 and s.p_timeout == pytest.approx(1.0)
    a = simulate(_rules(), Conventions(), FixedSharesPolicy(0.5, 0.5, 200.0), 500, 1)
    b = simulate(_rules(), Conventions(), FixedSharesPolicy(0.5, 0.5, 200.0), 500, 1)
    assert a == b and math.isfinite(a.p_pass)
