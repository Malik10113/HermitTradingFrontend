"""Pin ``estimate_volatility`` outputs with >= 2 observations.

The literals below were produced by the pre-change code (commit d15b96b). The
None-for-insufficient-history change must leave every field bit-identical for
these inputs, so these values are compared with exact equality.
"""

from __future__ import annotations

from backend.data.copy_trade.volatility import VolatilitySpec, estimate_volatility

_SPEC = VolatilitySpec(
    horizon_seconds=3600,
    window_seconds=3600,
    ewma_lambda=0.9,
    order_flow_k=None,
    use_spread=False,
)


def test_pin_three_prints_with_tau_no_spread() -> None:
    result = estimate_volatility(
        times=[1000, 1060, 1180],
        prices=[0.40, 0.45, 0.42],
        signal_ts=1300,
        price=0.42,
        tau_seconds=600,
        spread=None,
        volume_usd=None,
        spec=_SPEC,
    )

    assert result.sigma_price == 0.5701669086429835
    assert result.sigma_logit == 0.15128645938970317
    assert result.realized_component == 0.2854650656586481
    assert result.deadline_component == 0.4935585071701226
    assert result.order_flow_component is None
    assert result.observations == 3
    assert result.reason is None


def test_pin_same_second_collapse_missing_tau() -> None:
    result = estimate_volatility(
        times=[1000, 1000, 1090, 1200],
        prices=[0.30, 0.35, 0.50, 0.55],
        signal_ts=1300,
        price=0.55,
        tau_seconds=None,
        spread=None,
        volume_usd=None,
        spec=_SPEC,
    )

    assert result.sigma_price == 0.6844911880262582
    assert result.sigma_logit == 0.35704013088908115
    assert result.realized_component == 0.6844911880262582
    assert result.deadline_component == 0.0
    assert result.order_flow_component is None
    assert result.observations == 3
    assert result.reason == "missing_tau"


def test_pin_order_flow_component_with_spread() -> None:
    spec = VolatilitySpec(
        horizon_seconds=3600,
        window_seconds=3600,
        ewma_lambda=0.9,
        order_flow_k=0.5,
        use_spread=True,
    )
    result = estimate_volatility(
        times=[100, 400, 700, 2000],
        prices=[0.80, 0.70, 0.75, 0.60],
        signal_ts=2100,
        price=0.60,
        tau_seconds=1800,
        spread=0.02,
        volume_usd=5000.0,
        spec=spec,
    )

    assert result.sigma_price == 0.5662173610896158
    assert result.sigma_logit == 0.1523126413781445
    assert result.realized_component == 0.28315407526771985
    assert result.deadline_component == 0.4898979485566356
    assert result.order_flow_component == 0.02063660966755308
    assert result.observations == 4
    assert result.reason is None
