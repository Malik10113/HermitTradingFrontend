"""volatility_trend: a ``None`` sigma (insufficient history) keeps the frozen outputs.

The literal below is the ``sigma_price`` the pre-``None`` code produced for this
single-print history (commit d15b96b); the levels must keep using it, unchanged.
"""

from __future__ import annotations

import pytest

from backend.data.copy_trade.volatility import VolatilitySpec, estimate_volatility
from tests.data._helpers import load_script as _load_script

_SPEC = VolatilitySpec(
    horizon_seconds=3600,
    window_seconds=3600,
    ewma_lambda=0.9,
    order_flow_k=None,
    use_spread=False,
)
_OLD_SIGMA_PRICE_ONE_PRINT = 0.4898979485566356


@pytest.fixture(scope="module")
def trend():
    return _load_script("copy_trade_volatility_trend")


def _one_print_estimate():
    return estimate_volatility(
        times=[1000],
        prices=[0.4],
        signal_ts=1300,
        price=0.4,
        tau_seconds=600,
        spread=None,
        volume_usd=None,
        spec=_SPEC,
    )


def test_none_sigma_logit_takes_the_same_neutral_trend_branch_as_zero(trend):
    times = [1000, 1060, 1120, 1180]
    prices = [0.40, 0.45, 0.42, 0.50]

    assert trend._trend_z(times, prices, None) == 0.0
    assert trend._trend_z(times, prices, None) == trend._trend_z(times, prices, 0.0)


def test_insufficient_history_levels_sigma_is_the_pre_none_value(trend):
    estimate = _one_print_estimate()

    assert estimate.sigma_price is None
    assert trend._levels_sigma(estimate) == _OLD_SIGMA_PRICE_ONE_PRINT


def test_levels_sigma_is_the_estimate_value_when_history_exists(trend):
    estimate = estimate_volatility(
        times=[1000, 1060, 1180],
        prices=[0.40, 0.45, 0.42],
        signal_ts=1300,
        price=0.42,
        tau_seconds=600,
        spread=None,
        volume_usd=None,
        spec=_SPEC,
    )

    assert trend._levels_sigma(estimate) == estimate.sigma_price == 0.5701669086429835


def test_levels_estimate_only_replaces_sigma_price(trend):
    estimate = _one_print_estimate()
    sigma = trend._levels_sigma(estimate)
    levels = trend._levels_estimate(estimate, sigma)

    assert levels.sigma_price == sigma
    assert levels.deadline_component == estimate.deadline_component
    assert levels.sigma_logit is None
    assert levels.reason == "insufficient_history"
