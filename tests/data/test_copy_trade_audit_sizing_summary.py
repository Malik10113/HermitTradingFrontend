"""Audit regression: sizing-SLTP summary averages are weighted by closed trades.

Synthetic in-memory monthly rows only: no ``var/``, no network.
"""

from __future__ import annotations

import pytest

from tests.data._helpers import load_script as _load_script


@pytest.fixture(scope="module")
def script():
    return _load_script("copy_trade_sizing_sltp")


def _month(trades: int, position: float | None, holding: float | None) -> dict:
    return {
        "trades_closed": trades,
        "gross_pnl_usd": 0.0,
        "slippage_cost_usd": 0.0,
        "net_pnl_excl_fees_usd": 0.0,
        "entry_cost_usd": 0.0,
        "position_usd_avg": position,
        "holding_seconds_avg": holding,
        "exit_kinds": {
            "wallet_sell": 0,
            "stop_loss": 0,
            "take_profit": 0,
            "settlement": 0,
            "unresolved": 0,
        },
    }


def test_position_and_holding_weighted_by_trades_closed(script):
    rows = [_month(1, 100.0, 60.0), _month(9, 0.0, 0.0)]
    summary = script._summarise_months(rows, profile="none")
    assert summary["trades_closed"] == 10
    assert summary["position_usd_avg"] == 10.0
    assert summary["holding_seconds_avg"] == 6.0


def test_months_without_trades_or_average_are_excluded(script):
    rows = [
        _month(0, 999.0, 999.0),
        _month(2, None, 30.0),
        _month(2, 40.0, None),
        _month(4, 20.0, 10.0),
    ]
    summary = script._summarise_months(rows, profile="none")
    # position: only months with 2 and 4 trades and a non-null average count
    assert summary["position_usd_avg"] == pytest.approx((2 * 40.0 + 4 * 20.0) / 6, abs=1e-3)
    # holding: only months with 2 and 4 trades and a non-null average count
    assert summary["holding_seconds_avg"] == pytest.approx((2 * 30.0 + 4 * 10.0) / 6, abs=1e-3)


def test_all_excluded_yields_none(script):
    rows = [_month(0, 50.0, 50.0), _month(3, None, None)]
    summary = script._summarise_months(rows, profile="none")
    assert summary["position_usd_avg"] is None
    assert summary["holding_seconds_avg"] is None


def test_nan_monthly_average_is_left_out_of_weighted_mean(script):
    nan = float("nan")
    rows = [_month(1, 100.0, 60.0), _month(9, nan, nan)]
    summary = script._summarise_months(rows, profile="none")
    assert summary["trades_closed"] == 10
    assert summary["position_usd_avg"] == 100.0
    assert summary["holding_seconds_avg"] == 60.0


def test_nan_position_drops_out_of_position_mean_but_trades_still_count(script):
    # Owner decision 2026-12-11: the NaN position month is left out of the
    # position mean, but its 9 trades still count in trades_closed and the
    # holding mean is computed from both months.
    nan = float("nan")
    rows = [_month(1, 100.0, 60.0), _month(9, nan, 30.0)]
    summary = script._summarise_months(rows, profile="none")
    assert summary["trades_closed"] == 10
    assert summary["position_usd_avg"] == 100.0
    assert summary["holding_seconds_avg"] == pytest.approx((1 * 60.0 + 9 * 30.0) / 10)


def test_all_nan_averages_yield_none(script):
    nan = float("nan")
    rows = [_month(2, nan, nan), _month(5, nan, nan)]
    summary = script._summarise_months(rows, profile="none")
    assert summary["position_usd_avg"] is None
    assert summary["holding_seconds_avg"] is None


def test_monthly_drawdown_is_none_when_any_net_is_non_finite(script):
    nan = float("nan")
    inf = float("inf")
    assert script._monthly_drawdown([1.0, nan, -5.0]) is None
    assert script._monthly_drawdown([1.0, inf]) is None
    assert script._monthly_drawdown([1.0, -inf]) is None


def test_monthly_drawdown_finite_path_is_unchanged(script):
    assert script._monthly_drawdown([1.0, -2.0, 3.0]) == -2.0
    assert script._monthly_drawdown([1.0, 2.0]) == 0.0


def test_nan_month_yields_missing_drawdown_not_zero(script):
    rows = [
        _month(1, 1.0, 1.0),
        {**_month(1, 1.0, 1.0), "net_pnl_excl_fees_usd": float("nan")},
    ]
    summary = script._summarise_months(rows, profile="none")
    assert summary["max_drawdown_usd"] is None
    assert summary["max_drawdown_pct_bankroll"] is None


def test_finite_months_report_a_real_drawdown(script):
    rows = [
        {**_month(1, 1.0, 1.0), "net_pnl_excl_fees_usd": 5.0},
        {**_month(1, 1.0, 1.0), "net_pnl_excl_fees_usd": -8.0},
    ]
    summary = script._summarise_months(rows, profile="none")
    # cumulative 5 (peak 5) then -3: peak-to-trough drop is -8
    assert summary["max_drawdown_usd"] == -8.0
    assert summary["max_drawdown_pct_bankroll"] == pytest.approx(
        -8.0 / script.sltp.BASE_BANKROLL_USD, abs=1e-6
    )
