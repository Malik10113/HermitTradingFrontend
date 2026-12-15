"""Tests for the fair-value Poisson/Skellam model (roadmap §4.1, DESIGN_V2 §2).

Synthetic inputs only.  No network, no data files, no var/.
"""

from __future__ import annotations

import math

import pytest

from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge import fair_value as FV


def _i0(x: float) -> float:
    """Modified Bessel I0 by its power series (independent of the module under test)."""

    total, term, k = 0.0, 1.0, 0
    while True:
        total += term
        k += 1
        term *= (x / 2.0) ** 2 / (k * k)
        if term < 1e-18 * total:
            return total


@pytest.mark.parametrize(
    ("lam_h", "lam_a", "goal_diff"),
    [(0.0, 0.0, 0), (1.5, 1.1, 0), (0.2, 3.0, 1), (8.0, 8.0, -2), (1e-4, 8.0, 3), (4.0, 0.5, -5)],
)
def test_probs_sum_to_one(lam_h: float, lam_a: float, goal_diff: int) -> None:
    probs = FV.outcome_probs(lam_h, lam_a, goal_diff)
    assert len(probs) == 3
    assert all(0.0 <= p <= 1.0 for p in probs)
    assert sum(probs) == pytest.approx(1.0, abs=1e-12)


def test_equal_rates_draw_matches_closed_form_skellam() -> None:
    # Skellam with equal means λ: P(D = 0) = exp(−2λ)·I0(2λ).  Independent check of the pmf sum.
    lam = 1.0
    _, draw, _ = FV.outcome_probs(lam, lam, 0)
    assert draw == pytest.approx(math.exp(-2.0 * lam) * _i0(2.0 * lam), abs=1e-12)


def test_equal_rates_are_symmetric_at_level_score() -> None:
    home, _, away = FV.outcome_probs(1.3, 1.3, 0)
    assert home == pytest.approx(away, abs=1e-12)


def test_zero_rates_are_degenerate_on_current_score() -> None:
    assert FV.outcome_probs(0.0, 0.0, 0) == pytest.approx((0.0, 1.0, 0.0), abs=1e-15)
    assert FV.outcome_probs(0.0, 0.0, 2) == pytest.approx((1.0, 0.0, 0.0), abs=1e-15)
    assert FV.outcome_probs(0.0, 0.0, -1) == pytest.approx((0.0, 0.0, 1.0), abs=1e-15)


def test_goal_diff_shifts_probabilities_the_right_way() -> None:
    base = FV.outcome_probs(1.2, 1.0, 0)
    up = FV.outcome_probs(1.2, 1.0, 1)
    down = FV.outcome_probs(1.2, 1.0, -1)
    assert up[0] > base[0] > down[0]  # home win rises with a home lead
    assert down[2] > base[2] > up[2]  # away win rises with an away lead
    # A level score with a home lead of one: home wins now iff the draw or home win at 0-0 happens.
    assert up[0] == pytest.approx(base[0] + base[1], abs=1e-12)


def test_fit_rates_round_trip() -> None:
    lam_h, lam_a = 1.5, 1.1
    for goal_diff in (0, 1, -2):
        target = FV.outcome_probs(lam_h, lam_a, goal_diff)
        got_h, got_a = FV.fit_rates(*target, goal_diff)
        assert got_h == pytest.approx(lam_h, abs=1e-3)
        assert got_a == pytest.approx(lam_a, abs=1e-3)


def test_fit_rates_removes_overround_by_proportional_scaling() -> None:
    raw = (0.50, 0.30, 0.30)  # sum 1.10
    scaled = tuple(p / sum(raw) for p in raw)
    assert FV.fit_rates(*raw, 0) == pytest.approx(FV.fit_rates(*scaled, 0), abs=1e-9)


def test_fit_rates_reproduces_normalised_prices() -> None:
    raw = (0.46, 0.27, 0.33)  # sum 1.06
    lam_h, lam_a = FV.fit_rates(*raw, 0)
    probs = FV.outcome_probs(lam_h, lam_a, 0)
    for got, price in zip(probs, raw):
        assert got == pytest.approx(price / sum(raw), abs=1e-6)


def test_fit_rates_stays_inside_bounds() -> None:
    lam_h, lam_a = FV.fit_rates(0.97, 0.02, 0.01, 0)
    assert 1e-4 <= lam_h <= 8.0
    assert 1e-4 <= lam_a <= 8.0


def test_goal_diff_affects_fitted_rates() -> None:
    # Same prices, different score: the rates must differ (the score is part of the state).
    h0, a0 = FV.fit_rates(0.40, 0.30, 0.30, 0)
    h1, a1 = FV.fit_rates(0.40, 0.30, 0.30, 1)
    assert (h0, a0) != pytest.approx((h1, a1), abs=1e-6)


def test_roll_forward_no_goals_drifts_leader_up() -> None:
    lam_h, lam_a, remaining = 1.2, 1.0, 5400
    previous = FV.roll_forward(lam_h, lam_a, 1, remaining, 0)[0]
    for dt in (600, 1800, 3600, 5000):
        home = FV.roll_forward(lam_h, lam_a, 1, remaining, dt)[0]
        assert home > previous
        previous = home


def test_roll_forward_at_zero_remaining_is_degenerate_on_score() -> None:
    assert FV.roll_forward(1.2, 1.0, 0, 0, 0) == pytest.approx((0.0, 1.0, 0.0), abs=1e-15)
    assert FV.roll_forward(1.2, 1.0, 2, 0, 0) == pytest.approx((1.0, 0.0, 0.0), abs=1e-15)
    assert FV.roll_forward(1.2, 1.0, -1, 0, 0) == pytest.approx((0.0, 0.0, 1.0), abs=1e-15)


def test_roll_forward_past_remaining_is_degenerate() -> None:
    # dt beyond the remaining play time: no rate left, outcome fixed by the score.
    assert FV.roll_forward(1.2, 1.0, 0, 1000, 2000) == pytest.approx((0.0, 1.0, 0.0), abs=1e-15)


def test_roll_forward_rates_scale_with_remaining_play_time() -> None:
    lam_h, lam_a, g = 1.4, 0.9, 0
    remaining, dt = 3000, 1200
    r = (remaining - dt) / remaining
    assert FV.roll_forward(lam_h, lam_a, g, remaining, dt) == pytest.approx(
        FV.outcome_probs(lam_h * r, lam_a * r, g), abs=1e-15
    )


def test_home_goal_raises_home_price() -> None:
    before = FV.roll_forward(1.2, 1.0, 0, 3000, 600)
    after = FV.roll_forward(1.2, 1.0, 0, 3000, 600, goals=[(300, "home")])
    assert FV.fair_token_price(after, "home") > FV.fair_token_price(before, "home")
    assert FV.fair_token_price(after, "away") < FV.fair_token_price(before, "away")


def test_away_goal_lowers_home_price() -> None:
    before = FV.roll_forward(1.2, 1.0, 0, 3000, 600)
    after = FV.roll_forward(1.2, 1.0, 0, 3000, 600, goals=[(300, "away")])
    assert FV.fair_token_price(after, "home") < FV.fair_token_price(before, "home")


def test_goal_in_window_equals_score_update() -> None:
    remaining, dt = 3000, 600
    r = (remaining - dt) / remaining
    got = FV.roll_forward(1.2, 1.0, 0, remaining, dt, goals=[(10, "home"), (500, "home")])
    assert got == pytest.approx(FV.outcome_probs(1.2 * r, 1.0 * r, 2), abs=1e-15)


def test_fair_token_price_legs() -> None:
    probs = (0.5, 0.3, 0.2)
    assert FV.fair_token_price(probs, "home") == 0.5
    assert FV.fair_token_price(probs, "draw") == 0.3
    assert FV.fair_token_price(probs, "away") == 0.2


@pytest.mark.parametrize("leg", ["Home", "x", "", "yes"])
def test_fair_token_price_rejects_unknown_leg(leg: str) -> None:
    with pytest.raises(ValueError):
        FV.fair_token_price((0.5, 0.3, 0.2), leg)


def test_play_remaining_none_without_kickoff() -> None:
    assert FV.play_remaining_s(1_700_000_000, None) is None


def test_play_remaining_cases() -> None:
    ko = 1_700_000_000
    half = C.PLAY_SECONDS_REGULAR // 2
    brk = C.HALF_TIME_BREAK_S
    assert FV.play_remaining_s(ko - 3600, ko) == C.PLAY_SECONDS_REGULAR  # pre-match
    assert FV.play_remaining_s(ko, ko) == C.PLAY_SECONDS_REGULAR  # kickoff, elapsed 0
    assert FV.play_remaining_s(ko + 2000, ko) == C.PLAY_SECONDS_REGULAR - 2000  # first half
    assert FV.play_remaining_s(ko + half, ko) == half  # end of first half
    assert FV.play_remaining_s(ko + half + 300, ko) == half  # half-time break
    assert FV.play_remaining_s(ko + half + brk, ko) == half  # end of break
    # elapsed = 2700 + 900 + 1000 = 4600; play = 4600 - 900 = 3700 of 5400 used -> 1700 left.
    assert FV.play_remaining_s(ko + half + brk + 1000, ko) == 1700  # second half
    assert FV.play_remaining_s(ko + C.PLAY_SECONDS_REGULAR + brk + 500, ko) == 0  # after regular time


def test_play_remaining_is_non_increasing_in_play() -> None:
    ko = 1_700_000_000
    values = [FV.play_remaining_s(ko + s, ko) for s in range(0, 7200, 137)]
    assert all(a >= b for a, b in zip(values, values[1:]))


@pytest.mark.parametrize(
    ("lam_h", "lam_a"),
    [(-0.1, 1.0), (1.0, -0.1), (math.nan, 1.0), (1.0, math.inf)],
)
def test_outcome_probs_rejects_bad_rates(lam_h: float, lam_a: float) -> None:
    with pytest.raises(ValueError):
        FV.outcome_probs(lam_h, lam_a, 0)


@pytest.mark.parametrize("price", [None, math.nan, 0.0, 1.0, -0.2, 1.4])
def test_fit_rates_rejects_bad_price(price) -> None:
    with pytest.raises(ValueError):
        FV.fit_rates(price, 0.3, 0.3, 0)
    with pytest.raises(ValueError):
        FV.fit_rates(0.4, 0.3, price, 0)


def test_roll_forward_rejects_bad_inputs() -> None:
    with pytest.raises(ValueError):
        FV.roll_forward(1.0, 1.0, 0, -1, 10)
    with pytest.raises(ValueError):
        FV.roll_forward(1.0, 1.0, 0, 100, -10)
    with pytest.raises(ValueError):
        FV.roll_forward(1.0, 1.0, 0, 100, 10, goals=[(0, "home")])  # offset must be > 0
    with pytest.raises(ValueError):
        FV.roll_forward(1.0, 1.0, 0, 100, 10, goals=[(11, "home")])  # offset must be <= dt
    with pytest.raises(ValueError):
        FV.roll_forward(1.0, 1.0, 0, 100, 10, goals=[(5, "draw")])  # unknown leg
