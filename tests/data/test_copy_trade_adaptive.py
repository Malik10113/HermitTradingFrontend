"""Unit tests for the adaptive stop/take level geometry.

Pure in-memory estimates only: no ``var/``, no network, no clock.  The contract
under test is :func:`backend.data.copy_trade.adaptive.compute_levels`.
"""

from __future__ import annotations

import math

import pytest

from backend.data.copy_trade.adaptive import (
    TICK,
    AdaptiveLevels,
    AdaptiveSpec,
    compute_levels,
)
from backend.data.copy_trade.volatility import VolatilityEstimate


def spec(**overrides) -> AdaptiveSpec:
    fields = {
        "stop_multiple": 2.0,
        "reward_risk": 2.0,
        "max_stop_fraction": 0.5,
        "chase_threshold": 3.0,
        "trend_threshold": -2.0,
        "vol_percentile": None,
    }
    fields.update(overrides)
    return AdaptiveSpec(**fields)


def estimate(sigma_price: float, reason: str | None = None) -> VolatilityEstimate:
    return VolatilityEstimate(
        sigma_price=sigma_price,
        sigma_logit=0.1 if sigma_price > 0 else 0.0,
        realized_component=sigma_price,
        deadline_component=0.0,
        order_flow_component=None,
        observations=10,
        reason=reason,
    )


def levels(
    *,
    entry_price: float = 0.5,
    sigma_price: float = 0.05,
    trend_z: float = 0.0,
    chase_z: float = 0.0,
    spec_: AdaptiveSpec | None = None,
) -> AdaptiveLevels:
    return compute_levels(
        entry_price=entry_price,
        estimate=estimate(sigma_price),
        trend_z=trend_z,
        chase_z=chase_z,
        spec=spec_ if spec_ is not None else spec(),
    )


@pytest.mark.parametrize("entry", [0.50, 0.90, 0.98])
def test_bracket_geometry_sits_around_the_entry(entry: float) -> None:
    result = levels(entry_price=entry)

    assert result.stop_price < entry < result.take_price
    assert TICK <= result.stop_price <= 1.0 - TICK
    assert TICK <= result.take_price <= 1.0 - TICK
    assert result.stop_distance > 0.0
    assert result.take_distance > 0.0
    assert result.skip_reason is None


@pytest.mark.parametrize("entry", [0.05, 0.50, 0.90, 0.98])
def test_stop_width_respects_the_probability_budget(entry: float) -> None:
    budget = entry * (1.0 - entry)
    tight = levels(entry_price=entry, sigma_price=1e-9)
    wide = levels(entry_price=entry, sigma_price=10.0)

    assert tight.stop_distance == pytest.approx(TICK)
    assert wide.stop_distance <= budget + 1e-12
    assert wide.stop_distance >= TICK
    for result in (tight, wide):
        assert math.isfinite(result.stop_price)
        assert math.isfinite(result.take_price)


def test_stop_distance_tracks_the_stop_multiple_within_the_cap() -> None:
    small = levels(entry_price=0.5, sigma_price=0.02)
    # 2 * 0.02 = 0.04, inside max_stop_fraction * 0.25 = 0.125
    assert small.stop_distance == pytest.approx(0.04)
    assert small.take_distance == pytest.approx(0.08)


def test_chase_gate_rejects_a_late_entry() -> None:
    result = levels(chase_z=3.5)

    assert result.skip_reason == "chase"
    # The gate is reported, it never widens the bracket.
    assert result.stop_distance == pytest.approx(0.1)


def test_trend_gate_rejects_a_falling_market() -> None:
    assert levels(trend_z=-2.5).skip_reason == "trend"


def test_chase_gate_wins_over_trend_and_vol_regime() -> None:
    result = levels(
        chase_z=4.0,
        trend_z=-3.0,
        spec_=spec(vol_percentile=0.01),
    )

    assert result.skip_reason == "chase"


def test_vol_regime_gate_rejects_rich_volatility() -> None:
    result = levels(sigma_price=0.05, spec_=spec(vol_percentile=0.01))

    assert result.skip_reason == "vol_regime"


def test_vol_regime_gate_is_off_when_no_percentile_is_configured() -> None:
    result = levels(sigma_price=0.05, spec_=spec(vol_percentile=None))

    assert result.skip_reason is None


def test_clean_signal_has_no_skip_reason() -> None:
    result = levels(trend_z=0.5, chase_z=-0.5)

    assert result.skip_reason is None
    assert result.sigma_price == pytest.approx(0.05)
    assert result.trend_z == pytest.approx(0.5)
    assert result.chase_z == pytest.approx(-0.5)


def test_zero_sigma_is_invalid_but_levels_stay_finite() -> None:
    result = levels(sigma_price=0.0)

    assert result.skip_reason == "invalid_levels"
    for value in (
        result.stop_price,
        result.take_price,
        result.stop_distance,
        result.take_distance,
    ):
        assert math.isfinite(value)
    assert result.stop_distance > 0.0
    assert result.take_distance > 0.0
    assert TICK <= result.stop_price < result.take_price <= 1.0 - TICK


def test_negative_sigma_is_invalid_but_levels_stay_finite() -> None:
    result = levels(sigma_price=-0.01)

    assert result.skip_reason == "invalid_levels"
    assert result.stop_distance > 0.0
    assert result.take_distance > 0.0
    assert math.isfinite(result.stop_price)
    assert math.isfinite(result.take_price)


@pytest.mark.parametrize("entry", [0.0, 1.0])
def test_degenerate_entry_price_is_invalid_but_levels_stay_finite(entry: float) -> None:
    result = levels(entry_price=entry)

    assert result.skip_reason == "invalid_levels"
    assert math.isfinite(result.stop_price)
    assert math.isfinite(result.take_price)
    assert result.stop_distance > 0.0
    assert result.take_distance > 0.0
    assert TICK <= result.stop_price
    assert result.take_price <= 1.0 - TICK


def test_reward_risk_sets_the_take_distance_before_clamping() -> None:
    result = compute_levels(
        entry_price=0.5,
        estimate=estimate(0.05),
        trend_z=0.0,
        chase_z=0.0,
        spec=spec(reward_risk=2.0),
    )

    assert result.take_distance == pytest.approx(2.0 * result.stop_distance)


def test_take_is_clamped_at_the_ceiling_near_one() -> None:
    result = levels(entry_price=0.98, sigma_price=0.05)

    assert result.take_price == pytest.approx(1.0 - TICK)
    assert result.take_distance > 0.0
