"""Unit tests for the probability-variance volatility estimate.

Synthetic in-memory prints only: no ``var/``, no network, no clock.  The
contract under test is :func:`backend.data.copy_trade.volatility.estimate_volatility`.
"""

from __future__ import annotations

import math
import random

import pytest

from backend.data.copy_trade.volatility import (
    VolatilityEstimate,
    VolatilitySpec,
    estimate_volatility,
)

SIGNAL_TS = 1_700_000_000


def spec(**overrides) -> VolatilitySpec:
    fields = {
        "horizon_seconds": 900,
        "window_seconds": 3600,
        "ewma_lambda": 0.94,
        "order_flow_k": None,
        "use_spread": False,
    }
    fields.update(overrides)
    return VolatilitySpec(**fields)


def estimate(
    *,
    times=(),
    prices=(),
    price=0.5,
    tau_seconds=3600,
    spread=None,
    volume_usd=None,
    spec_=None,
) -> VolatilityEstimate:
    return estimate_volatility(
        times=list(times),
        prices=list(prices),
        signal_ts=SIGNAL_TS,
        price=price,
        tau_seconds=tau_seconds,
        spread=spread,
        volume_usd=volume_usd,
        spec=spec_ if spec_ is not None else spec(),
    )


def history(
    count: int = 30, start_price: float = 0.45
) -> tuple[list[int], list[float]]:
    """A deterministic 30-second print history strictly before the signal."""

    rng = random.Random(7)
    times: list[int] = []
    prices: list[float] = []
    price = start_price
    for index in range(count):
        times.append(SIGNAL_TS - (count - index) * 30)
        price = min(max(price + rng.uniform(-0.01, 0.01), 0.01), 0.99)
        prices.append(round(price, 4))
    return times, prices


def test_deadline_component_peaks_at_half() -> None:
    at_half = estimate(price=0.5).deadline_component
    below = estimate(price=0.3).deadline_component
    above = estimate(price=0.7).deadline_component

    assert at_half > below
    assert at_half > above
    # sqrt(0.25 * min(900, 3600) / 3600) = 0.25
    assert at_half == pytest.approx(0.25)


def test_deadline_component_is_larger_near_expiry() -> None:
    same_price = 0.5
    near = estimate(price=same_price, tau_seconds=60).deadline_component
    far = estimate(price=same_price, tau_seconds=3600).deadline_component

    assert near > far
    assert near == pytest.approx(math.sqrt(0.25 * 60 / 60))
    assert far == pytest.approx(math.sqrt(0.25 * 900 / 3600))


@pytest.mark.parametrize("price", [0.01, 0.5, 0.98])
def test_sigma_is_finite_at_extreme_prices(price: float) -> None:
    times, prices = history()
    result = estimate(times=times, prices=prices, price=price)

    assert math.isfinite(result.sigma_price)
    assert result.sigma_price >= 0.0
    assert math.isfinite(result.realized_component)
    assert math.isfinite(result.deadline_component)
    assert result.reason is None


def test_prints_at_or_after_signal_never_change_the_estimate() -> None:
    times, prices = history()
    base = estimate(times=times, prices=prices)

    # A print exactly at the signal and one after it are both unusable.
    extended_times = [*times, SIGNAL_TS, SIGNAL_TS + 1]
    extended_prices = [*prices, 0.99, 0.01]
    shifted = estimate(times=extended_times, prices=extended_prices)

    assert shifted == base
    assert shifted.observations == len(times)


def test_print_outside_the_window_is_ignored() -> None:
    times, prices = history()
    older = [times[0] - 3600]
    result = estimate(times=[*older, *times], prices=[0.02, *prices])

    assert result.observations == len(times)


def test_missing_tau_disables_the_deadline_term_explicitly() -> None:
    times, prices = history()
    result = estimate(times=times, prices=prices, tau_seconds=None)

    assert result.deadline_component == 0.0
    assert result.reason == "missing_tau"


def test_non_positive_tau_is_missing_tau() -> None:
    times, prices = history()
    for tau in (0, -30):
        result = estimate(times=times, prices=prices, tau_seconds=tau)
        assert result.deadline_component == 0.0
        assert result.reason == "missing_tau"


def test_spread_term_is_never_requested_when_use_spread_is_false() -> None:
    times, prices = history()
    result = estimate(
        times=times,
        prices=prices,
        spread=None,
        volume_usd=None,
        spec_=spec(use_spread=False),
    )

    assert result.order_flow_component is None
    assert result.reason is None


def test_requested_spread_that_is_missing_is_reported() -> None:
    times, prices = history()
    result = estimate(
        times=times,
        prices=prices,
        spread=None,
        volume_usd=10_000.0,
        spec_=spec(use_spread=True, order_flow_k=1.0),
    )

    assert result.order_flow_component is None
    assert result.reason == "missing_spread"


def test_order_flow_term_uses_the_documented_formula() -> None:
    times, prices = history()
    spread = 0.02
    volume = 50_000.0
    result = estimate(
        times=times,
        prices=prices,
        spread=spread,
        volume_usd=volume,
        spec_=spec(use_spread=True, order_flow_k=0.5),
    )

    expected = math.sqrt(
        0.5 * math.log1p(volume) * spread**2 / 4.0 * 900 / 3600.0
    )
    assert result.order_flow_component == pytest.approx(expected)
    assert result.reason is None


@pytest.mark.parametrize("count", [0, 1])
def test_short_history_is_insufficient_but_keeps_the_deadline_term(count: int) -> None:
    times, prices = history()
    result = estimate(
        times=times[:count],
        prices=prices[:count],
        tau_seconds=120,
    )

    assert result.observations == count
    assert result.reason == "insufficient_history"
    # No realised variance was measured: None, never a 0.0 standing in for it.
    assert result.realized_component is None
    assert result.sigma_logit is None
    assert result.sigma_price is None
    # The deadline term is computed from tau alone, so it is still reported.
    assert result.deadline_component > 0.0


def test_insufficient_history_takes_precedence_over_missing_tau() -> None:
    result = estimate(times=[], prices=[], tau_seconds=None)

    assert result.observations == 0
    assert result.reason == "insufficient_history"
    assert result.deadline_component == 0.0
    assert result.sigma_price is None
    assert result.sigma_logit is None
    assert result.realized_component is None


def test_identical_inputs_produce_identical_results() -> None:
    times, prices = history()
    first = estimate(times=times, prices=prices)
    second = estimate(times=list(times), prices=list(prices))

    assert first == second


def test_same_second_prints_do_not_explode() -> None:
    t0 = SIGNAL_TS - 120
    # Two prints in the same second: only the last one is used, so the step from
    # the previous second is one minute long, never a 1e-9-minute epsilon.
    collapsed = estimate(
        times=[t0, t0 + 60], prices=[0.50, 0.90]
    )
    result = estimate(
        times=[t0, t0 + 60, t0 + 60],
        prices=[0.50, 0.50, 0.90],
    )

    assert math.isfinite(result.sigma_logit)
    assert result.sigma_logit < 10.0
    assert result.observations == 2
    # The earlier same-second print is dropped in favour of the last one.
    assert result == collapsed
    assert result.sigma_logit == pytest.approx(abs(math.log(0.9 / 0.1)))

    # A burst of same-second prints still yields one observation for that second.
    burst_times = [t0, *([t0 + 60] * 50)]
    burst_prices = [0.50, *[0.50] * 49, 0.90]
    burst = estimate(times=burst_times, prices=burst_prices)
    assert burst.observations == 2
    assert burst.sigma_logit == pytest.approx(result.sigma_logit)
    assert burst.sigma_logit < 10.0


def test_unsorted_print_times_are_rejected() -> None:
    times = [SIGNAL_TS - 120, SIGNAL_TS - 60, SIGNAL_TS - 90]
    prices = [0.4, 0.5, 0.45]

    with pytest.raises(ValueError, match="nondecreasing"):
        estimate(times=times, prices=prices)


def test_realised_component_is_zero_for_flat_prints() -> None:
    times = [SIGNAL_TS - 120, SIGNAL_TS - 60, SIGNAL_TS - 30]
    prices = [0.4, 0.4, 0.4]
    result = estimate(times=times, prices=prices)

    assert result.observations == 3
    assert result.realized_component == 0.0
    assert result.sigma_logit == 0.0
