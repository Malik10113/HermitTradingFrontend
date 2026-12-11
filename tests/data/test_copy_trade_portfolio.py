"""Behaviour tests for the pure copy-trade portfolio metrics library.

Synthetic trade dicts only, offline.  The four-trade fixture is hand-computed:

* A opens 2026-01-01 00:00 UTC for 1_000 USD and exits at 01:00 for +200;
* B opens 00:30 for 2_000 USD and exits on 2026-01-03 for -100;
* C opens 02:00 for 1_500 USD and exits on 2026-01-04 for +50;
* D (unresolved) opens on 2026-01-04 00:30 for 500 USD and exits on
  2026-01-05 for 0.

Equity: 100_000 -> 100_200 -> 100_100 -> 100_150 -> 100_150.  Peak equity is
100_200, so the deepest drawdown is 100 USD (0.1% of base, 100/100_200 of
peak).  A and B never overlap, but B and C do, so peak concurrency is 2.
There is no exit on 2026-01-02, so no daily row is emitted for that date.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence

import pytest

from backend.data.copy_trade import portfolio as portfolio_module
from backend.data.copy_trade.portfolio import (
    REQUIRED_TRADE_KEYS,
    build_report,
    concurrency_series,
    daily_returns,
    drawdown_series,
    equity_curve,
    summarise_portfolio,
    utilisation_series,
)

BASE = 100_000.0

T_JAN1_0000 = 1767225600
T_JAN1_0100 = 1767229200
T_JAN1_0030 = 1767227400
T_JAN1_0200 = 1767232800
T_JAN3_0000 = 1767398400
T_JAN4_0000 = 1767484800
T_JAN4_0030 = 1767486600
T_JAN5_0200 = 1767578400


def trade(
    index: int,
    entry_ts: int,
    exit_ts: int,
    cost: float,
    net: float,
    *,
    kind: str = "wallet_sell",
    wallet: str | None = None,
    token: str | None = None,
) -> dict[str, object]:
    return {
        "trade_index": index,
        "entry_ts": entry_ts,
        "exit_ts": exit_ts,
        "entry_cost_usd": cost,
        "realized_net_usd": net,
        "exit_kind": kind,
        "wallet": wallet or f"w{index}",
        "token_id": token or f"tok_{index}",
    }


def fixture() -> list[dict[str, object]]:
    return [
        trade(0, T_JAN1_0000, T_JAN1_0100, 1000.0, 200.0),
        trade(1, T_JAN1_0030, T_JAN3_0000, 2000.0, -100.0, kind="settlement"),
        trade(2, T_JAN1_0200, T_JAN4_0000, 1500.0, 50.0),
        trade(3, T_JAN4_0030, T_JAN5_0200, 500.0, 0.0, kind="unresolved"),
    ]


def assert_finite_tree(value: object) -> None:
    """Fail on any NaN/inf anywhere in the report."""

    if isinstance(value, dict):
        for item in value.values():
            assert_finite_tree(item)
    elif isinstance(value, list):
        for item in value:
            assert_finite_tree(item)
    elif isinstance(value, float):
        assert math.isfinite(value)
    elif value is not None:
        assert not isinstance(value, float)


# --- equity curve -----------------------------------------------------------


def test_equity_curve_exact_rows() -> None:
    curve = equity_curve(fixture(), base_usd=BASE)

    assert [row["ts"] for row in curve] == [
        T_JAN1_0100,
        T_JAN3_0000,
        T_JAN4_0000,
        T_JAN5_0200,
    ]
    assert curve[0] == {
        "ts": T_JAN1_0100,
        "equity_usd": 100_200.0,
        "realized_net_usd": 200.0,
        "cumulative_net_usd": 200.0,
        "open_cost_usd": 2000.0,
        "open_positions": 1,
    }
    assert curve[1] == {
        "ts": T_JAN3_0000,
        "equity_usd": 100_100.0,
        "realized_net_usd": -100.0,
        "cumulative_net_usd": 100.0,
        "open_cost_usd": 1500.0,
        "open_positions": 1,
    }
    assert curve[2] == {
        "ts": T_JAN4_0000,
        "equity_usd": 100_150.0,
        "realized_net_usd": 50.0,
        "cumulative_net_usd": 150.0,
        "open_cost_usd": 0.0,
        "open_positions": 0,
    }
    # The unresolved exit books zero but still closes D at its exit timestamp.
    assert curve[3] == {
        "ts": T_JAN5_0200,
        "equity_usd": 100_150.0,
        "realized_net_usd": 0.0,
        "cumulative_net_usd": 150.0,
        "open_cost_usd": 0.0,
        "open_positions": 0,
    }


def test_drawdown_exact_values() -> None:
    drawdown = drawdown_series(equity_curve(fixture(), base_usd=BASE))

    assert drawdown[0]["peak_equity_usd"] == 100_200.0
    assert drawdown[0]["drawdown_usd"] == 0.0
    assert drawdown[1]["peak_equity_usd"] == 100_200.0
    assert drawdown[1]["drawdown_usd"] == 100.0
    assert drawdown[1]["drawdown_pct_base"] == pytest.approx(0.1)
    assert drawdown[1]["drawdown_pct_peak"] == pytest.approx(100.0 / 100_200.0 * 100.0)
    assert drawdown[2]["drawdown_usd"] == 50.0
    assert drawdown[2]["drawdown_pct_base"] == pytest.approx(0.05)
    assert drawdown[3]["drawdown_usd"] == 50.0


def test_utilisation_exact_values() -> None:
    util = utilisation_series(fixture(), base_usd=BASE)

    assert [row["ts"] for row in util] == [
        T_JAN1_0000,
        T_JAN1_0030,
        T_JAN1_0100,
        T_JAN1_0200,
        T_JAN3_0000,
        T_JAN4_0000,
        T_JAN4_0030,
        T_JAN5_0200,
    ]
    assert util[0]["utilization"] == pytest.approx(1000.0 / BASE)
    assert util[1]["utilization"] == pytest.approx(3000.0 / BASE)
    assert util[2]["utilization"] == pytest.approx(2000.0 / 100_200.0)
    # An entry-only tick after A's exit: equity is flat at 100_200 but the open
    # cost is 3_500, which is the true peak.
    assert util[3]["utilization"] == pytest.approx(3500.0 / 100_200.0)
    assert util[4]["utilization"] == pytest.approx(1500.0 / 100_100.0)
    assert util[5]["utilization"] == 0.0
    assert util[6]["utilization"] == pytest.approx(500.0 / 100_150.0)
    assert util[7]["utilization"] == 0.0


def test_entry_only_tick_can_be_the_utilisation_peak() -> None:
    summary = summarise_portfolio(fixture(), base_usd=BASE)

    # 3_500 open at 2026-01-01 02:00 beats every exit-point ratio.
    assert summary["peak_utilization"] == pytest.approx(3500.0 / 100_200.0)
    assert summary["peak_utilization"] > 2000.0 / 100_200.0


def test_nonpositive_equity_intervals_are_counted_not_hidden() -> None:
    trades = [
        trade(0, T_JAN1_0000, T_JAN1_0100, 1000.0, -1500.0, kind="settlement"),
        trade(1, T_JAN1_0200, T_JAN3_0000, 1000.0, 100.0, kind="settlement"),
    ]

    summary = summarise_portfolio(trades, base_usd=1000.0)

    # The two intervals that start after the -1500 exit have equity -500/-400.
    assert summary["intervals_skipped_nonpositive_equity"] == 2
    assert summary["peak_utilization"] == pytest.approx(1.0)
    # Only the [entry, exit) interval survives, at 1000/1000.
    assert summary["time_weighted_mean_utilization"] == pytest.approx(1.0)


# --- concurrency ------------------------------------------------------------


def test_concurrency_rows_and_peak_two() -> None:
    rows = concurrency_series(fixture())

    assert [row["ts"] for row in rows] == [
        T_JAN1_0000,
        T_JAN1_0030,
        T_JAN1_0100,
        T_JAN1_0200,
        T_JAN3_0000,
        T_JAN4_0000,
        T_JAN4_0030,
        T_JAN5_0200,
    ]
    assert [row["open_positions"] for row in rows] == [1, 2, 1, 2, 1, 0, 1, 0]
    assert [row["open_cost_usd"] for row in rows] == [
        1000.0,
        3000.0,
        2000.0,
        3500.0,
        1500.0,
        0.0,
        500.0,
        0.0,
    ]
    assert max(row["open_positions"] for row in rows) == 2


def test_exits_are_processed_before_entries_at_equal_timestamp() -> None:
    """P closes at T and a same-token Q opens at T; Q must remain open."""

    trades = [
        trade(0, T_JAN1_0000, T_JAN1_0100, 1000.0, 10.0, wallet="same", token="token"),
        trade(1, T_JAN1_0100, T_JAN3_0000, 700.0, 5.0, wallet="same", token="token"),
    ]

    rows = concurrency_series(trades)
    at_close = next(row for row in rows if row["ts"] == T_JAN1_0100)
    assert at_close == {"ts": T_JAN1_0100, "open_positions": 1, "open_cost_usd": 700.0}

    curve = equity_curve(trades)
    assert curve[0]["open_positions"] == 1
    assert curve[0]["open_cost_usd"] == 700.0


# --- daily returns ----------------------------------------------------------


def test_daily_returns_skip_empty_dates_and_carry_equity() -> None:
    rows = daily_returns(equity_curve(fixture(), base_usd=BASE))

    assert [row["date"] for row in rows] == ["2026-01-01", "2026-01-03", "2026-01-04", "2026-01-05"]
    assert "2026-01-02" not in {row["date"] for row in rows}

    jan1, jan3, jan4, jan5 = rows
    assert jan1 == {
        "date": "2026-01-01",
        "start_equity_usd": 100_000.0,
        "end_equity_usd": 100_200.0,
        "net_pnl_usd": 200.0,
        "return_pct": pytest.approx(0.2),
        "n_exits": 1,
    }
    # Carried across the empty 2026-01-02 from 2026-01-01's close.
    assert jan3["start_equity_usd"] == 100_200.0
    assert jan3["end_equity_usd"] == 100_100.0
    assert jan3["net_pnl_usd"] == -100.0
    assert jan3["return_pct"] == pytest.approx(-100.0 / 100_200.0 * 100.0)
    assert jan4["start_equity_usd"] == 100_100.0
    assert jan5["start_equity_usd"] == 100_150.0
    assert jan5["net_pnl_usd"] == 0.0
    assert jan5["n_exits"] == 1


# --- summary ----------------------------------------------------------------


def test_summary_exact_values() -> None:
    summary = summarise_portfolio(fixture(), base_usd=BASE)

    assert summary["base_usd"] == 100_000.0
    assert summary["n_trades"] == 4
    assert summary["n_unresolved"] == 1
    assert summary["final_equity_usd"] == 100_150.0
    assert summary["total_return_pct"] == pytest.approx(0.15)
    assert summary["max_drawdown_usd"] == 100.0
    assert summary["max_drawdown_pct_base"] == pytest.approx(0.1)
    assert summary["max_drawdown_pct_peak"] == pytest.approx(100.0 / 100_200.0 * 100.0)
    assert summary["peak_open_positions"] == 2
    # Utilisation is sampled at every event tick, so the peak is C's entry-only
    # tick at 3_500 open cost, not an exit row.
    assert summary["peak_utilization"] == pytest.approx(3500.0 / 100_200.0)
    assert summary["intervals_skipped_nonpositive_equity"] == 0
    assert summary["n_daily_rows"] == 4

    expected_twmu = (
        0.01 * 1800
        + 0.03 * 1800
        + (2000.0 / 100_200.0) * 3600
        + (3500.0 / 100_200.0) * 165_600
        + (1500.0 / 100_100.0) * 86_400
        + 0.0 * 1800
        + (500.0 / 100_150.0) * 91_800
    ) / 352_800
    assert summary["time_weighted_mean_utilization"] == pytest.approx(expected_twmu)


def test_report_shape_and_determinism() -> None:
    first = build_report(fixture(), base_usd=BASE)
    second = build_report(fixture(), base_usd=BASE)

    assert first == second
    assert set(first) == {
        "summary",
        "equity_curve",
        "drawdown",
        "utilisation",
        "concurrency",
        "daily_returns",
    }
    assert first["summary"] == summarise_portfolio(fixture(), base_usd=BASE)
    assert first["equity_curve"] == equity_curve(fixture(), base_usd=BASE)
    assert first["concurrency"] == concurrency_series(fixture())
    assert_finite_tree(first)


class SinglePassTrades(Sequence):
    """Trade input that may be traversed once; any second pass fails.

    The report validates its input in one pass and derives every series from
    that pass.  A second traversal would mean a second validation, so this pins
    the same "computed once" property through the public contract: observable
    outputs, and an input that is read exactly once.
    """

    def __init__(self, trades: Sequence[Mapping[str, object]]) -> None:
        self._trades = list(trades)
        self._passes = 0

    def __len__(self) -> int:
        return len(self._trades)

    def __getitem__(self, index: object) -> object:
        raise AssertionError("build_report must not index its input")

    def __iter__(self):
        self._passes += 1
        if self._passes > 1:
            raise AssertionError("build_report traversed its input more than once")
        return iter(self._trades)


def test_build_report_walks_its_input_once() -> None:
    report = build_report(SinglePassTrades(nontrivial_trades()), base_usd=BASE)

    assert report == build_report(nontrivial_trades(), base_usd=BASE)
    # Each series is exactly what the public single-series function returns.
    assert report["equity_curve"] == equity_curve(nontrivial_trades(), base_usd=BASE)
    assert report["concurrency"] == concurrency_series(nontrivial_trades())
    assert report["utilisation"] == utilisation_series(nontrivial_trades(), base_usd=BASE)
    assert report["drawdown"] == drawdown_series(report["equity_curve"])
    assert report["daily_returns"] == daily_returns(report["equity_curve"])
    assert report["summary"] == summarise_portfolio(nontrivial_trades(), base_usd=BASE)


def nontrivial_trades() -> list[dict[str, object]]:
    """The hand-computed fixture plus a same-timestamp exit/entry tie."""

    return [
        *fixture(),
        trade(4, T_JAN4_0000, T_JAN5_0200, 250.0, -25.0, kind="settlement"),
        trade(5, T_JAN5_0200, T_JAN5_0200, 900.0, 0.0, kind="unresolved"),
        trade(6, T_JAN3_0000, T_JAN4_0000, 1200.0, 40.0, kind="settlement"),
    ]


def test_build_report_matches_the_public_series_helpers() -> None:
    trades = nontrivial_trades()
    report = build_report(trades, base_usd=BASE)

    rows = portfolio_module._validated(trades)
    curve = portfolio_module._equity_curve(rows, BASE)

    assert report["equity_curve"] == curve
    assert curve == equity_curve(trades, base_usd=BASE)
    assert report["concurrency"] == concurrency_series(trades)
    assert report["utilisation"] == utilisation_series(trades, base_usd=BASE)
    assert report["daily_returns"] == daily_returns(curve)
    assert report["drawdown"] == drawdown_series(curve)


def test_summarise_portfolio_matches_build_report_summary() -> None:
    trades = nontrivial_trades()

    assert summarise_portfolio(trades, base_usd=BASE) == build_report(
        trades, base_usd=BASE
    )["summary"]


# --- validation and empty input --------------------------------------------


def test_missing_required_key_raises_value_error_naming_it() -> None:
    broken = fixture()[0].copy()
    del broken["token_id"]

    with pytest.raises(ValueError, match="token_id"):
        equity_curve([broken])


def test_every_required_key_is_checked() -> None:
    assert REQUIRED_TRADE_KEYS == (
        "trade_index",
        "entry_ts",
        "exit_ts",
        "entry_cost_usd",
        "realized_net_usd",
        "exit_kind",
        "wallet",
        "token_id",
    )


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_non_finite_net_raises(value: float) -> None:
    broken = fixture()[0].copy()
    broken["realized_net_usd"] = value

    with pytest.raises(ValueError, match="realized_net_usd"):
        summarise_portfolio([broken])


@pytest.mark.parametrize("value", [float("nan"), float("inf")])
def test_non_finite_cost_raises(value: float) -> None:
    broken = fixture()[0].copy()
    broken["entry_cost_usd"] = value

    with pytest.raises(ValueError, match="entry_cost_usd"):
        concurrency_series([broken])


@pytest.mark.parametrize("field", ["entry_ts", "exit_ts"])
def test_non_integral_timestamp_is_rejected_not_truncated(field: str) -> None:
    broken = fixture()[0].copy()
    broken[field] = 1_767_225_600.5

    with pytest.raises(ValueError, match=field):
        summarise_portfolio([broken])


@pytest.mark.parametrize("value", ["1767225600", True])
def test_timestamp_string_or_bool_is_rejected(value: object) -> None:
    broken = fixture()[0].copy()
    broken["entry_ts"] = value

    with pytest.raises(ValueError, match="entry_ts"):
        equity_curve([broken])


def test_integral_float_timestamp_is_accepted() -> None:
    rows = [fixture()[0]]

    assert equity_curve(rows)[0]["ts"] == T_JAN1_0100
    integral = dict(rows[0], entry_ts=float(T_JAN1_0000), exit_ts=float(T_JAN1_0100))
    assert equity_curve([integral])[0]["ts"] == T_JAN1_0100


def test_empty_input_is_zero_and_none_never_nan() -> None:
    report = build_report([])

    assert report["summary"] == {
        "base_usd": 100_000.0,
        "n_trades": 0,
        "n_unresolved": 0,
        "final_equity_usd": 100_000.0,
        "total_return_pct": 0.0,
        "max_drawdown_usd": None,
        "max_drawdown_pct_base": None,
        "max_drawdown_pct_peak": None,
        "peak_open_positions": 0,
        "peak_utilization": None,
        "time_weighted_mean_utilization": None,
        "intervals_skipped_nonpositive_equity": 0,
        "n_daily_rows": 0,
    }
    assert report["equity_curve"] == []
    assert report["drawdown"] == []
    assert report["utilisation"] == []
    assert report["concurrency"] == []
    assert report["daily_returns"] == []
    assert_finite_tree(report)


def test_single_zero_duration_trade_is_never_open() -> None:
    trades = [trade(0, T_JAN1_0000, T_JAN1_0000, 1000.0, 0.0, kind="unresolved")]

    assert concurrency_series(trades) == [
        {"ts": T_JAN1_0000, "open_positions": 0, "open_cost_usd": 0.0}
    ]
    assert equity_curve(trades) == [
        {
            "ts": T_JAN1_0000,
            "equity_usd": 100_000.0,
            "realized_net_usd": 0.0,
            "cumulative_net_usd": 0.0,
            "open_cost_usd": 0.0,
            "open_positions": 0,
        }
    ]
