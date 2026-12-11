"""Fee re-score of the frozen copy-trade trades and panel.

Synthetic frames only: no ``var/`` read, no network, no clock.  Fees are
checked against the published formula ``C * rate * p * (1 - p)`` and the
historical schedule is checked on its published boundary dates.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import math
import random
from datetime import datetime, timezone
from pathlib import Path

import polars as pl
import pytest

from backend import config
from backend.data.copy_trade import fee_rescore

UTC = timezone.utc

TRADE_SCHEMA: dict[str, pl.DataType] = {
    "cohort": pl.String,
    "delay_seconds": pl.Int64,
    "decision_month": pl.String,
    "league": pl.String,
    "signal_ts": pl.Datetime("us", "UTC"),
    "entry_ts": pl.Datetime("us", "UTC"),
    "exit_kind": pl.String,
    "copy_entry_vwap": pl.Float64,
    "entry_cost_usd": pl.Float64,
    "shares": pl.Float64,
    "shares_sold": pl.Float64,
    "shares_settled": pl.Float64,
    "wallet_leg_gross_usd": pl.Float64,
    "gross_pnl_usd": pl.Float64,
    "slippage_cost_usd": pl.Float64,
    "net_pnl_excl_fees_usd": pl.Float64,
}

PANEL_SCHEMA: dict[str, pl.DataType] = {
    "wallet": pl.String,
    "condition_id": pl.String,
    "token_symbol": pl.String,
    "timestamp": pl.Datetime("us", "UTC"),
    "role": pl.String,
    "exec_price": pl.Float64,
    "shares": pl.Float64,
    "cost_usd": pl.Float64,
    "league": pl.String,
    "markout_bp_5s": pl.Float64,
    "markout_bp_15s": pl.Float64,
    "markout_bp_30s": pl.Float64,
    "markout_bp_300s": pl.Float64,
}


def _frame(rows: list[dict], schema: dict[str, pl.DataType]) -> pl.DataFrame:
    columns = {name: [row.get(name) for row in rows] for name in schema}
    return pl.DataFrame(columns, schema=schema)


def _trade(**overrides) -> dict:
    row: dict = {
        "cohort": "delay_30s",
        "delay_seconds": 30,
        "decision_month": "2026-05",
        "league": "EPL",
        "signal_ts": datetime(2026, 5, 1, 12, 0, tzinfo=UTC),
        "entry_ts": datetime(2026, 5, 1, 12, 1, tzinfo=UTC),
        "exit_kind": "settlement",
        "copy_entry_vwap": 0.50,
        "entry_cost_usd": 50.0,
        "shares": 100.0,
        "shares_sold": 0.0,
        "shares_settled": 100.0,
        "wallet_leg_gross_usd": 0.0,
        "gross_pnl_usd": 10.0,
        "net_pnl_excl_fees_usd": 10.0,
    }
    row.update(overrides)
    return row


def _panel_row(**overrides) -> dict:
    row: dict = {
        "wallet": "0xabc",
        "condition_id": "0xcond",
        "token_symbol": "YES",
        "timestamp": datetime(2026, 5, 1, 12, 0, tzinfo=UTC),
        "role": "taker",
        "exec_price": 0.50,
        "shares": 100.0,
        "cost_usd": 50.0,
        "league": "EPL",
        "markout_bp_5s": 10.0,
        "markout_bp_15s": 20.0,
        "markout_bp_30s": 0.0,
        "markout_bp_300s": 40.0,
    }
    row.update(overrides)
    return row


def _load_script():
    path = Path(config.ROOT) / "scripts" / "copy_trade_fee_rescore.py"
    spec = importlib.util.spec_from_file_location("htf_copy_trade_fee_rescore", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def script():
    return _load_script()


# --- trade legs -------------------------------------------------------------


def test_settlement_entry_fee_and_net() -> None:
    trades = _frame([_trade()], TRADE_SCHEMA)
    scored = fee_rescore.rescore_trades(trades, "cost_5pct")
    row = scored.row(0, named=True)
    assert row["fee_entry_usd"] == pytest.approx(1.25)
    assert row["fee_exit_usd"] == pytest.approx(0.0)
    assert row["fees_usd"] == pytest.approx(1.25)
    assert row["net_pnl_after_fees_usd"] == pytest.approx(8.75)
    assert row["fee_bps_entry"] == pytest.approx(250.0)
    assert row["fee_status"] == "priced"


def test_wallet_sell_charges_both_legs() -> None:
    trades = _frame(
        [
            _trade(
                exit_kind="wallet_sell",
                shares_sold=100.0,
                shares_settled=0.0,
                wallet_leg_gross_usd=10.0,
            )
        ],
        TRADE_SCHEMA,
    )
    scored = fee_rescore.rescore_trades(trades, "cost_5pct")
    row = scored.row(0, named=True)
    # Exit price 0.50 + 10 / 100 = 0.60; fee 100 * 0.05 * 0.6 * 0.4 = 1.20.
    assert row["fee_entry_usd"] == pytest.approx(1.25)
    assert row["fee_exit_usd"] == pytest.approx(1.20)
    assert row["fees_usd"] == pytest.approx(2.45)
    assert row["net_pnl_after_fees_usd"] == pytest.approx(7.55)
    assert row["fee_bps_exit"] == pytest.approx(10_000.0 * 1.20 / 60.0)


def test_gross_regime_is_zero_fee() -> None:
    trades = _frame(
        [
            _trade(),
            _trade(
                exit_kind="wallet_sell",
                shares_sold=100.0,
                shares_settled=0.0,
                wallet_leg_gross_usd=10.0,
            ),
        ],
        TRADE_SCHEMA,
    )
    scored = fee_rescore.rescore_trades(trades, "gross")
    assert scored["fee_entry_usd"].to_list() == [0.0, 0.0]
    assert scored["fee_exit_usd"].to_list() == [0.0, 0.0]
    assert scored["fees_usd"].to_list() == [0.0, 0.0]
    assert scored["net_pnl_after_fees_usd"].to_list() == [10.0, 10.0]
    assert scored["regime"].to_list() == ["gross", "gross"]


def test_partial_exit_fees_only_sold_shares() -> None:
    trades = _frame(
        [
            _trade(
                exit_kind="wallet_sell",
                shares_sold=40.0,
                shares_settled=60.0,
                wallet_leg_gross_usd=4.0,
            )
        ],
        TRADE_SCHEMA,
    )
    scored = fee_rescore.rescore_trades(trades, "cost_5pct")
    row = scored.row(0, named=True)
    assert row["fee_entry_usd"] == pytest.approx(1.25)
    assert row["fee_exit_usd"] == pytest.approx(0.48)
    assert row["fees_usd"] == pytest.approx(1.73)


def test_null_entry_price_is_null_not_zero() -> None:
    trades = _frame(
        [_trade(copy_entry_vwap=None, entry_cost_usd=None)],
        TRADE_SCHEMA,
    )
    scored = fee_rescore.rescore_trades(trades, "cost_5pct")
    row = scored.row(0, named=True)
    assert row["fee_entry_usd"] is None
    assert row["fees_usd"] is None
    assert row["net_pnl_after_fees_usd"] is None
    assert row["fee_status"] == "entry_unpriced"


def test_null_shares_is_null_not_zero() -> None:
    trades = _frame([_trade(shares=None)], TRADE_SCHEMA)
    scored = fee_rescore.rescore_trades(trades, "cost_5pct")
    row = scored.row(0, named=True)
    assert row["fee_entry_usd"] is None
    assert row["fee_entry_usd"] != 0.0
    assert row["fee_status"] == "entry_unpriced"


def test_invalid_exit_price_is_null_and_flagged() -> None:
    trades = _frame(
        [
            _trade(
                exit_kind="wallet_sell",
                shares_sold=100.0,
                shares_settled=0.0,
                wallet_leg_gross_usd=90.0,
            )
        ],
        TRADE_SCHEMA,
    )
    scored = fee_rescore.rescore_trades(trades, "cost_5pct")
    row = scored.row(0, named=True)
    assert row["fee_exit_usd"] is None
    assert row["fees_usd"] is None
    assert row["fee_status"] == "exit_unpriced"


def test_gross_regime_keeps_a_stored_net_when_exit_price_is_out_of_range() -> None:
    # 0.50 + 50.02 / 100 = 1.0002, outside the probability range.  A zero-rate
    # regime is fee-free by definition, so it must not null the row.
    trades = _frame(
        [
            _trade(
                exit_kind="wallet_sell",
                shares_sold=100.0,
                shares_settled=0.0,
                wallet_leg_gross_usd=50.02,
            )
        ],
        TRADE_SCHEMA,
    )
    scored = fee_rescore.rescore_trades(trades, "gross")
    row = scored.row(0, named=True)
    assert row["fees_usd"] == 0.0
    # The fee is zero by definition, but the row is still not price-valid: the
    # same row must stay out of the common priced sums under every regime.
    assert row["fee_status"] == "exit_unpriced"
    assert row["price_valid"] is False
    assert row["net_pnl_after_fees_usd"] == pytest.approx(10.0)

    costed = fee_rescore.rescore_trades(trades, "cost_5pct").row(0, named=True)
    assert costed["fees_usd"] is None
    assert costed["fee_status"] == "exit_unpriced"


def test_row_level_net_identity() -> None:
    trades = _frame([_trade(gross_pnl_usd=10.5, net_pnl_excl_fees_usd=9.25)], TRADE_SCHEMA)
    row = fee_rescore.rescore_trades(trades, "cost_5pct").row(0, named=True)
    assert row["slippage_cost_usd"] == pytest.approx(1.25)
    assert row["slippage_source"] == "derived"
    assert row["slippage_mismatch"] is False
    assert row["gross_pnl_usd"] - row["slippage_cost_usd"] == pytest.approx(
        row["net_pnl_excl_fees_usd"]
    )
    assert row["net_pnl_after_fees_usd"] == row["net_pnl_excl_fees_usd"] - row["fees_usd"]


def test_stored_slippage_wins_and_flags_a_mismatch() -> None:
    # The artifact stores 0.50 even though gross - net_excl is 1.25.  The stored
    # value is authoritative and the disagreement is reported, not overwritten.
    trades = _frame(
        [
            _trade(
                gross_pnl_usd=10.0,
                net_pnl_excl_fees_usd=9.25,
                slippage_cost_usd=0.50,
            )
        ],
        TRADE_SCHEMA,
    )
    row = fee_rescore.rescore_trades(trades, "cost_5pct").row(0, named=True)
    assert row["slippage_cost_usd"] == pytest.approx(0.50)
    assert row["slippage_source"] == "stored"
    assert row["slippage_mismatch"] is True
    assert row["net_pnl_excl_fees_usd"] == pytest.approx(9.25)
    assert row["net_pnl_after_fees_usd"] == pytest.approx(9.25 - 1.25)


def test_stored_slippage_is_published_without_derivation() -> None:
    trades = _frame(
        [_trade(gross_pnl_usd=10.0, net_pnl_excl_fees_usd=10.0, slippage_cost_usd=0.25)],
        TRADE_SCHEMA,
    )
    row = fee_rescore.rescore_trades(trades, "gross").row(0, named=True)
    assert row["slippage_cost_usd"] == pytest.approx(0.25)
    assert row["slippage_source"] == "stored"
    assert row["slippage_mismatch"] is True
    assert row["net_pnl_after_fees_usd"] == pytest.approx(10.0)


def test_derived_slippage_when_the_input_column_is_absent() -> None:
    trades = _frame(
        [_trade(gross_pnl_usd=10.5, net_pnl_excl_fees_usd=9.25)], TRADE_SCHEMA
    ).drop("slippage_cost_usd")
    row = fee_rescore.rescore_trades(trades, "cost_5pct").row(0, named=True)
    assert row["slippage_cost_usd"] == pytest.approx(1.25)
    assert row["slippage_source"] == "derived"


def test_non_finite_money_column_fails_loudly() -> None:
    trades = _frame(
        [_trade(net_pnl_excl_fees_usd=float("nan"))], TRADE_SCHEMA
    )
    with pytest.raises(ValueError, match="non-finite"):
        fee_rescore.rescore_trades(trades, "cost_5pct")


def test_missing_gross_column_fails_loudly() -> None:
    trades = _frame([_trade()], TRADE_SCHEMA).drop("gross_pnl_usd")
    with pytest.raises(KeyError, match="gross_pnl_usd"):
        fee_rescore.rescore_trades(trades, "cost_5pct")


def test_maker_rebate_is_refused_by_the_rescore() -> None:
    trades = _frame([_trade()], TRADE_SCHEMA)
    panel = _frame([_panel_row()], PANEL_SCHEMA)
    with pytest.raises(ValueError, match="maker_rebate"):
        fee_rescore.rescore_trades(trades, "maker_rebate")
    with pytest.raises(ValueError, match="maker_rebate"):
        fee_rescore.rescore_panel(panel, "maker_rebate")


def test_unresolved_exit_charges_entry_only() -> None:
    trades = _frame(
        [
            _trade(
                exit_kind="unresolved",
                shares_sold=0.0,
                shares_settled=0.0,
                wallet_leg_gross_usd=0.0,
            )
        ],
        TRADE_SCHEMA,
    )
    scored = fee_rescore.rescore_trades(trades, "cost_5pct")
    row = scored.row(0, named=True)
    assert row["fee_entry_usd"] == pytest.approx(1.25)
    assert row["fee_exit_usd"] == pytest.approx(0.0)
    assert row["fees_usd"] == pytest.approx(1.25)
    assert row["fee_status"] == "unresolved"


# --- historical schedule ----------------------------------------------------


@pytest.mark.parametrize(
    ("entry_ts", "league", "expected_rate"),
    [
        (datetime(2026, 2, 17, 12, 0, tzinfo=UTC), "EPL", 0.0),
        (datetime(2026, 3, 30, 0, 0, tzinfo=UTC), "EPL", 0.03),
        (datetime(2026, 7, 10, 12, 0, tzinfo=UTC), "EPL", 0.05),
        (datetime(2026, 2, 18, 12, 0, tzinfo=UTC), "Serie A", 0.03),
    ],
)
def test_historical_regime_uses_row_date(
    entry_ts: datetime, league: str, expected_rate: float
) -> None:
    trades = _frame(
        [_trade(entry_ts=entry_ts, league=league)],
        TRADE_SCHEMA,
    )
    scored = fee_rescore.rescore_trades(trades, "historical")
    row = scored.row(0, named=True)
    assert row["regime"] == "historical"
    assert row["fee_rate"] == pytest.approx(expected_rate)
    expected_fee = 100.0 * expected_rate * 0.5 * 0.5
    assert row["fee_entry_usd"] == pytest.approx(expected_fee)


def test_historical_uses_signal_ts_when_entry_ts_null() -> None:
    trades = _frame(
        [
            _trade(
                entry_ts=None,
                signal_ts=datetime(2026, 7, 10, 12, 0, tzinfo=UTC),
            )
        ],
        TRADE_SCHEMA,
    )
    scored = fee_rescore.rescore_trades(trades, "historical")
    assert scored["fee_rate"].to_list() == [pytest.approx(0.05)]


def test_historical_missing_timestamp_is_unpriced() -> None:
    trades = _frame(
        [_trade(entry_ts=None, signal_ts=None)],
        TRADE_SCHEMA,
    )
    scored = fee_rescore.rescore_trades(trades, "historical")
    row = scored.row(0, named=True)
    assert row["fee_rate"] is None
    assert row["fee_entry_usd"] is None
    assert row["fees_usd"] is None


@pytest.mark.parametrize("league", ["ita1", "seriea", "Serie A", "ncaab", "NCAAB"])
def test_exception_league_codes_charge_from_2026_02_18(league: str) -> None:
    trades = _frame(
        [
            _trade(entry_ts=datetime(2026, 2, 18, 0, 0, tzinfo=UTC), league=league),
            _trade(
                entry_ts=datetime(2026, 2, 17, 23, 59, 59, tzinfo=UTC),
                league=league,
            ),
        ],
        TRADE_SCHEMA,
    )
    rates = fee_rescore.rescore_trades(trades, "historical")["fee_rate"].to_list()
    assert rates == [pytest.approx(0.03), pytest.approx(0.0)]


@pytest.mark.parametrize("league", ["epl", "lal", "bun", "fl1"])
def test_real_tape_codes_follow_the_all_sports_schedule(league: str) -> None:
    # These four codes are the ones the landed artifacts actually carry.
    trades = _frame(
        [
            _trade(entry_ts=datetime(2026, 3, 1, tzinfo=UTC), league=league),
            _trade(entry_ts=datetime(2026, 3, 30, 0, 0, tzinfo=UTC), league=league),
        ],
        TRADE_SCHEMA,
    )
    rates = fee_rescore.rescore_trades(trades, "historical")["fee_rate"].to_list()
    assert rates == [pytest.approx(0.0), pytest.approx(0.03)]


def test_historical_resolves_each_row_not_the_frame() -> None:
    trades = _frame(
        [
            _trade(entry_ts=datetime(2026, 2, 18, 0, 0, tzinfo=UTC), league="ita1"),
            _trade(entry_ts=datetime(2026, 7, 10, 0, 0, tzinfo=UTC), league="epl"),
        ],
        TRADE_SCHEMA,
    )
    rates = fee_rescore.rescore_trades(trades, "historical")["fee_rate"].to_list()
    assert rates == [pytest.approx(0.03), pytest.approx(0.05)]


def test_historical_panel_resolves_each_row_date() -> None:
    panel = _frame(
        [
            _panel_row(timestamp=datetime(2026, 2, 18, tzinfo=UTC), league="ncaab"),
            _panel_row(timestamp=datetime(2026, 7, 10, tzinfo=UTC), league="epl"),
        ],
        PANEL_SCHEMA,
    )
    rates = fee_rescore.rescore_panel(panel, "historical")["fee_rate"].to_list()
    assert rates == [pytest.approx(0.03), pytest.approx(0.05)]


# --- panel ------------------------------------------------------------------


def test_panel_maker_roles_pay_no_taker_fee() -> None:
    panel = _frame(
        [
            _panel_row(role="maker", markout_bp_30s=21.0),
            _panel_row(role="taker", markout_bp_30s=0.0),
        ],
        PANEL_SCHEMA,
    )
    scored = fee_rescore.rescore_panel(panel, "cost_5pct")
    maker, taker = (scored.row(index, named=True) for index in (0, 1))
    assert maker["fee_entry_usd"] == 0.0
    assert maker["fee_bps_entry"] == 0.0
    assert maker["fee_status"] == "maker_exempt"
    assert maker["net_markout_bp_30s"] == pytest.approx(21.0)
    assert maker["net_markout_roundtrip_bp_30s"] == pytest.approx(21.0)
    assert taker["fee_entry_usd"] == pytest.approx(1.25)
    assert taker["fee_status"] == "priced"
    assert taker["net_markout_bp_30s"] == pytest.approx(-250.0)

    summary = fee_rescore.aggregate_panel(scored)
    by_role = {row["role"]: row for row in summary.to_dicts()}
    assert by_role["maker"]["fee_bps_entry"] == pytest.approx(0.0)
    assert by_role["maker"]["net_markout_bp_30s"] == pytest.approx(21.0)
    assert by_role["taker"]["fee_bps_entry"] == pytest.approx(250.0)
    assert by_role["taker"]["net_markout_bp_30s"] == pytest.approx(-250.0)


def test_panel_null_role_is_not_silently_priced() -> None:
    panel = _frame([_panel_row(role=None)], PANEL_SCHEMA)
    scored = fee_rescore.rescore_panel(panel, "cost_5pct")
    row = scored.row(0, named=True)
    assert row["fee_entry_usd"] is None
    assert row["fee_status"] == "role_missing"


@pytest.mark.parametrize("role", ["unknown", "mixed", "mm", "TAKER_PENDING"])
def test_panel_unknown_role_is_unpriced_not_maker_exempt(role: str) -> None:
    panel = _frame([_panel_row(role=role)], PANEL_SCHEMA)
    row = fee_rescore.rescore_panel(panel, "cost_5pct").row(0, named=True)
    assert row["fee_entry_usd"] is None
    assert row["fee_bps_entry"] is None
    assert row["fee_status"] == "role_missing"


def test_panel_statuses_stay_inside_the_registered_vocabulary() -> None:
    panel = _frame(
        [
            _panel_row(role="taker"),
            _panel_row(role="maker"),
            _panel_row(role=None),
            _panel_row(role="taker", exec_price=None),
            _panel_row(role="taker", exec_price=1.5),
            _panel_row(role="taker", shares=None),
            _panel_row(
                role="taker", timestamp=None, league=None
            ),
        ],
        PANEL_SCHEMA,
    )
    for regime in ("gross", "cost_5pct", "cost_3pct", "historical"):
        scored = fee_rescore.rescore_panel(panel, regime)
        assert set(scored["fee_status"].to_list()) <= fee_rescore.PANEL_STATUS_VOCABULARY


def test_gross_panel_does_not_need_a_price() -> None:
    panel = _frame(
        [_panel_row(exec_price=None, markout_bp_30s=15.0)],
        PANEL_SCHEMA,
    )
    scored = fee_rescore.rescore_panel(panel, "gross")
    row = scored.row(0, named=True)
    assert row["fee_entry_usd"] == 0.0
    assert row["fee_bps_entry"] == 0.0
    assert row["fee_status"] == "priced"
    assert row["net_markout_bp_30s"] == pytest.approx(15.0)


def test_panel_fee_bps_and_net_markout() -> None:
    panel = _frame([_panel_row(markout_bp_30s=0.0)], PANEL_SCHEMA)
    scored = fee_rescore.rescore_panel(panel, "cost_5pct")
    row = scored.row(0, named=True)
    assert row["fee_entry_usd"] == pytest.approx(1.25)
    assert row["fee_bps_entry"] == pytest.approx(250.0)
    assert row["net_markout_bp_30s"] == pytest.approx(-250.0)
    assert row["net_markout_roundtrip_bp_30s"] == pytest.approx(-500.0)
    assert row["fee_status"] == "priced"

    aggregated = fee_rescore.aggregate_panel(scored)
    assert aggregated.height == 1
    summary = aggregated.row(0, named=True)
    assert summary["notional_usd"] == pytest.approx(50.0)
    assert summary["fee_bps_entry"] == pytest.approx(250.0)
    assert summary["net_markout_bp_30s"] == pytest.approx(-250.0)
    assert summary["net_markout_roundtrip_bp_30s"] == pytest.approx(-500.0)


def test_panel_null_markout_stays_null() -> None:
    panel = _frame([_panel_row(markout_bp_30s=None)], PANEL_SCHEMA)
    scored = fee_rescore.rescore_panel(panel, "cost_5pct")
    row = scored.row(0, named=True)
    assert row["markout_bp_30s"] is None
    assert row["net_markout_bp_30s"] is None
    assert row["fee_bps_entry"] == pytest.approx(250.0)


def test_panel_aggregate_is_notional_weighted() -> None:
    panel = _frame(
        [
            _panel_row(cost_usd=50.0, markout_bp_30s=100.0),
            _panel_row(cost_usd=10.0, markout_bp_30s=300.0),
        ],
        PANEL_SCHEMA,
    )
    scored = fee_rescore.rescore_panel(panel, "cost_5pct")
    summary = fee_rescore.aggregate_panel(scored).row(0, named=True)
    expected = (50.0 * 100.0 + 10.0 * 300.0) / 60.0
    assert summary["markout_bp_30s"] == pytest.approx(expected)
    assert summary["net_markout_bp_30s"] == pytest.approx(expected - 250.0)


def test_panel_net_uses_only_rows_that_carry_a_markout_and_a_fee() -> None:
    # Row A has a markout but no fee (entry price unpriced); row B has both.
    panel = _frame(
        [
            _panel_row(exec_price=None, cost_usd=50.0, markout_bp_30s=300.0),
            _panel_row(exec_price=0.40, cost_usd=50.0, markout_bp_30s=100.0),
        ],
        PANEL_SCHEMA,
    )
    scored = fee_rescore.rescore_panel(panel, "cost_5pct")
    assert scored["fee_bps_entry"][0] is None
    assert scored["fee_bps_entry"][1] == pytest.approx(300.0)

    summary = fee_rescore.aggregate_panel(scored).row(0, named=True)
    # Raw markout keeps both rows.
    assert summary["markout_bp_30s"] == pytest.approx(200.0)
    assert summary["n_null_markout_bp_30s"] == 0
    # Net is the paired row only: its markout minus its own fee.
    assert summary["n_paired_net_markout_bp_30s"] == 1
    assert summary["net_markout_bp_30s"] == pytest.approx(100.0 - 300.0)


def test_panel_net_is_null_when_no_row_carries_a_fee() -> None:
    panel = _frame([_panel_row(exec_price=None, markout_bp_30s=300.0)], PANEL_SCHEMA)
    summary = fee_rescore.aggregate_panel(fee_rescore.rescore_panel(panel, "cost_5pct")).row(
        0, named=True
    )
    assert summary["markout_bp_30s"] == pytest.approx(300.0)
    assert summary["n_paired_net_markout_bp_30s"] == 0
    assert summary["net_markout_bp_30s"] is None


# --- aggregates -------------------------------------------------------------


def test_aggregate_trades_sums_exactly() -> None:
    trades = _frame(
        [
            _trade(gross_pnl_usd=10.0, net_pnl_excl_fees_usd=10.0),
            _trade(
                gross_pnl_usd=-4.0,
                net_pnl_excl_fees_usd=-4.0,
                exit_kind="wallet_sell",
                shares_sold=100.0,
                shares_settled=0.0,
                wallet_leg_gross_usd=10.0,
            ),
            _trade(
                gross_pnl_usd=2.0,
                net_pnl_excl_fees_usd=2.0,
                entry_cost_usd=None,
                copy_entry_vwap=None,
            ),
        ],
        TRADE_SCHEMA,
    )
    scored = fee_rescore.rescore_trades(trades, "cost_5pct")
    aggregated = fee_rescore.aggregate_trades(scored)
    assert aggregated.height == 1
    row = aggregated.row(0, named=True)
    assert row["n_trades"] == 3
    assert row["n_fees_present"] == 2
    assert row["n_fees_null"] == 1
    assert row["n_money_priced"] == 2
    # The money columns use the priced rows only, so the identity holds.
    assert row["gross_pnl_usd"] == pytest.approx(6.0)
    assert row["slippage_cost_usd"] == pytest.approx(0.0)
    assert row["net_pnl_excl_fees_usd"] == pytest.approx(6.0)
    assert row["fees_usd"] == pytest.approx(1.25 + 2.45)
    assert row["net_pnl_after_fees_usd"] == pytest.approx(10.0 - 1.25 - 4.0 - 2.45)
    # The excluded row stays visible in the all-rows sums.
    assert row["gross_pnl_all_rows_usd"] == pytest.approx(8.0)
    assert row["net_pnl_excl_all_rows_usd"] == pytest.approx(8.0)
    assert row["net_basis"] == "gross - slippage - fees"
    assert row["gross_pnl_usd"] - row["slippage_cost_usd"] - row["fees_usd"] == (
        pytest.approx(row["net_pnl_after_fees_usd"], abs=1e-9)
    )
    assert row["regime_badge"] == "cost_5pct"


def test_aggregate_money_is_identical_across_regimes() -> None:
    # One row whose wallet-sell exit price is out of range (0.50 + 50.02/100 =
    # 1.0002) and one clean settlement row.  The invalid row must stay out of
    # the priced sums under every regime, so gross and net-excl cannot move
    # with the rate; only the fee and net-after columns differ.
    trades = _frame(
        [
            _trade(),
            _trade(
                exit_kind="wallet_sell",
                shares_sold=100.0,
                shares_settled=0.0,
                wallet_leg_gross_usd=50.02,
                gross_pnl_usd=4.0,
                net_pnl_excl_fees_usd=4.0,
            ),
        ],
        TRADE_SCHEMA,
    )
    regimes = ("gross", "cost_5pct", "cost_3pct", "historical")
    rows = {
        regime: fee_rescore.aggregate_trades(
            fee_rescore.rescore_trades(trades, regime)
        ).row(0, named=True)
        for regime in regimes
    }
    gross = {regime: rows[regime]["gross_pnl_usd"] for regime in regimes}
    net_excl = {regime: rows[regime]["net_pnl_excl_fees_usd"] for regime in regimes}
    gross_all = {regime: rows[regime]["gross_pnl_all_rows_usd"] for regime in regimes}
    assert len(set(gross.values())) == 1
    assert len(set(net_excl.values())) == 1
    assert len(set(gross_all.values())) == 1
    assert gross["gross"] == pytest.approx(10.0)
    assert net_excl["gross"] == pytest.approx(10.0)
    assert gross_all["gross"] == pytest.approx(14.0)
    assert {rows[regime]["n_price_valid"] for regime in regimes} == {1}
    assert {rows[regime]["n_money_priced"] for regime in regimes} == {1}
    # Net-after is net-excl minus the fee: it is the only aggregate that moves.
    assert rows["gross"]["net_pnl_after_fees_usd"] == pytest.approx(10.0)
    assert rows["cost_5pct"]["net_pnl_after_fees_usd"] == pytest.approx(10.0 - 1.25)
    assert rows["cost_3pct"]["net_pnl_after_fees_usd"] == pytest.approx(10.0 - 0.75)
    assert rows["historical"]["net_pnl_after_fees_usd"] == pytest.approx(10.0 - 0.75)
    for regime in regimes:
        row = rows[regime]
        assert row["gross_pnl_usd"] - row["slippage_cost_usd"] - row["fees_usd"] == (
            pytest.approx(row["net_pnl_after_fees_usd"], abs=1e-9)
        )


def test_aggregate_trades_splits_a_fee_that_has_no_net() -> None:
    # An unresolved trade has an entry fee but no exit leg, hence no stored net.
    trades = _frame(
        [
            _trade(),
            _trade(
                exit_kind="unresolved",
                shares_sold=0.0,
                shares_settled=0.0,
                gross_pnl_usd=None,
                net_pnl_excl_fees_usd=None,
            ),
        ],
        TRADE_SCHEMA,
    )
    scored = fee_rescore.rescore_trades(trades, "cost_5pct")
    row = fee_rescore.aggregate_trades(scored).row(0, named=True)
    assert row["n_trades"] == 2
    assert row["n_fees_present"] == 2
    assert row["n_money_priced"] == 1
    assert row["fees_usd"] == pytest.approx(1.25)
    assert row["fees_without_net_usd"] == pytest.approx(1.25)
    assert (
        row["gross_pnl_usd"]
        - row["slippage_cost_usd"]
        - row["fees_usd"]
        == pytest.approx(row["net_pnl_after_fees_usd"], abs=1e-9)
    )
    # A price-valid row with none of the money columns is outside both sum sets
    # and is not a membership split: the documented unresolved class must not
    # fail the gate.
    assert row["n_price_valid"] == 2
    assert row["n_membership_split"] == 0
    summary = fee_rescore.trade_identity_summary(
        fee_rescore.aggregate_trades(fee_rescore.rescore_trades(trades, "cost_5pct"))
    )
    assert summary["mismatch_count"] == 0
    assert summary["membership_mismatch_count"] == 0


def test_aggregate_trades_ratios_use_priced_rows_only() -> None:
    trades = _frame(
        [_trade(), _trade()],
        TRADE_SCHEMA,
    )
    scored = fee_rescore.rescore_trades(trades, "cost_5pct")
    row = fee_rescore.aggregate_trades(scored).row(0, named=True)
    assert row["fee_bps_of_notional"] == pytest.approx(10_000.0 * 2.50 / 100.0)
    assert row["net_roi_on_notional"] == pytest.approx(17.50 / 100.0)


def test_aggregate_trades_groups_by_requested_columns() -> None:
    trades = _frame(
        [
            _trade(cohort="delay_0s", delay_seconds=0),
            _trade(cohort="delay_0s", delay_seconds=15),
        ],
        TRADE_SCHEMA,
    )
    scored = fee_rescore.rescore_trades(trades, "gross")
    aggregated = fee_rescore.aggregate_trades(
        scored, group_cols=("regime", "cohort", "delay_seconds")
    )
    assert aggregated.height == 2
    assert set(aggregated["delay_seconds"].to_list()) == {0, 15}


# --- artifact and note ------------------------------------------------------


def _identity_frame(
    deltas: list[float],
    *,
    splits: list[int] | None = None,
    expected: list[float] | None = None,
) -> pl.DataFrame:
    """A synthetic aggregate frame with only the identity columns published."""

    height = len(deltas)
    return pl.DataFrame(
        {
            "regime": ["r"] * height,
            "n_price_valid": [1] * height,
            "n_money_priced": [1] * height,
            "n_membership_split": splits if splits is not None else [0] * height,
            "identity_delta_usd": deltas,
            "expected_stored_slippage_delta_usd": (
                expected if expected is not None else [0.0] * height
            ),
        },
        schema={
            "regime": pl.String,
            "n_price_valid": pl.Int64,
            "n_money_priced": pl.Int64,
            "n_membership_split": pl.Int64,
            "identity_delta_usd": pl.Float64,
            "expected_stored_slippage_delta_usd": pl.Float64,
        },
    )


def test_aggregate_trade_identity_holds_on_the_money_complete_set() -> None:
    scored = fee_rescore.rescore_trades(_frame([_trade()], TRADE_SCHEMA), "cost_5pct")
    aggregated = fee_rescore.aggregate_trades(scored)
    row = aggregated.row(0, named=True)
    assert row["identity_delta_usd"] == pytest.approx(0.0, abs=1e-12)
    assert row["n_membership_split"] == 0
    assert row["stored_slippage_mismatch_count"] == 0
    assert row["expected_stored_slippage_delta_usd"] == pytest.approx(0.0)
    summary = fee_rescore.trade_identity_summary(aggregated)
    assert summary == {
        "mismatch_count": 0,
        "membership_mismatch_count": 0,
        "arithmetic_mismatch_count": 0,
        "stored_slippage_mismatch_count": 0,
        "max_abs_delta_usd": 0.0,
        "max_abs_residual_usd": 0.0,
        "max_abs_stored_slippage_departure_usd": 0.0,
        "tolerance_usd": fee_rescore.IDENTITY_TOLERANCE_USD,
        "mismatch_keys": [],
    }
    fee_rescore.assert_trade_identity(aggregated)


def test_trade_identity_flags_a_price_valid_row_with_a_null_fee() -> None:
    # A price-valid row whose fee the historical schedule cannot resolve enters
    # the gross sum but not the fee/net sum, so the published aggregate breaks
    # the identity while every row-level score is legitimate.
    trades = _frame(
        [
            _trade(),
            _trade(
                gross_pnl_usd=7.5,
                net_pnl_excl_fees_usd=7.5,
                entry_ts=None,
                signal_ts=None,
            ),
        ],
        TRADE_SCHEMA,
    )
    scored = fee_rescore.rescore_trades(trades, "historical")
    assert scored["price_valid"].to_list() == [True, True]
    assert scored["fees_usd"].to_list()[1] is None
    assert scored["net_pnl_after_fees_usd"].to_list()[1] is None
    aggregated = fee_rescore.aggregate_trades(scored)
    row = aggregated.row(0, named=True)
    assert row["n_price_valid"] == 2
    assert row["n_money_priced"] == 1
    assert row["n_membership_split"] == 1
    assert row["fees_usd"] == pytest.approx(0.75)
    assert row["identity_delta_usd"] == pytest.approx(7.5)
    summary = fee_rescore.trade_identity_summary(aggregated)
    assert summary["mismatch_count"] == 1
    # A membership split is not arithmetic corruption: the residual cannot be
    # attributed while the sums cover different rows, so it is reported as
    # membership only.
    assert summary["membership_mismatch_count"] == 1
    assert summary["arithmetic_mismatch_count"] == 0
    assert summary["stored_slippage_mismatch_count"] == 0
    assert summary["max_abs_delta_usd"] == pytest.approx(7.5)
    assert summary["mismatch_keys"] == [
        repr(("historical", "delay_30s", 30, "2026-05"))
    ]
    with pytest.raises(ValueError, match="trade identity mismatch") as raised:
        fee_rescore.assert_trade_identity(aggregated, regime="historical")
    message = str(raised.value)
    assert "membership divergence" in message
    assert "arithmetic corruption" not in message
    assert repr(("historical", "delay_30s", 30, "2026-05")) in message


def test_trade_identity_accepts_a_stored_slippage_departure() -> None:
    # The stored slippage is authoritative: gross - net_excl is 0.25 away from
    # it, which is published as the expected departure and subtracted before the
    # tolerance comparison.  It is counted, not fatal.
    scored = fee_rescore.rescore_trades(
        _frame(
            [_trade(gross_pnl_usd=10.0, net_pnl_excl_fees_usd=10.0, slippage_cost_usd=0.25)],
            TRADE_SCHEMA,
        ),
        "gross",
    )
    row = scored.row(0, named=True)
    assert row["slippage_mismatch"] is True
    aggregated = fee_rescore.aggregate_trades(scored)
    published = aggregated.row(0, named=True)
    assert published["stored_slippage_mismatch_count"] == 1
    assert published["expected_stored_slippage_delta_usd"] == pytest.approx(-0.25)
    summary = fee_rescore.trade_identity_summary(aggregated)
    assert summary["mismatch_count"] == 0
    assert summary["membership_mismatch_count"] == 0
    assert summary["arithmetic_mismatch_count"] == 0
    assert summary["stored_slippage_mismatch_count"] == 1
    assert summary["mismatch_keys"] == []
    assert summary["max_abs_residual_usd"] == pytest.approx(0.0, abs=1e-12)
    assert summary["max_abs_delta_usd"] == pytest.approx(0.25)
    assert summary["max_abs_stored_slippage_departure_usd"] == pytest.approx(0.25)
    fee_rescore.assert_trade_identity(aggregated)


def test_trade_identity_accumulates_opposite_slippage_departures_in_one_group() -> None:
    # Two stored-slippage rows in one group, with departures -0.25 and +0.25.
    # The signed group departure is 0.0, so the identity holds only if both are
    # accumulated: replacing the list instead of appending would leave a
    # residual of 0.25 and fail the run.  The published maximum keeps the
    # tolerated class bounded even though the signed sum cancels.
    trades = _frame(
        [
            _trade(
                gross_pnl_usd=10.0,
                net_pnl_excl_fees_usd=10.0,
                slippage_cost_usd=0.25,
            ),
            _trade(
                gross_pnl_usd=10.5,
                net_pnl_excl_fees_usd=10.0,
                slippage_cost_usd=0.25,
            ),
        ],
        TRADE_SCHEMA,
    )
    scored = fee_rescore.rescore_trades(trades, "cost_5pct")
    assert scored["slippage_mismatch"].to_list() == [True, True]
    aggregated = fee_rescore.aggregate_trades(scored)
    row = aggregated.row(0, named=True)
    assert row["stored_slippage_mismatch_count"] == 2
    assert row["expected_stored_slippage_delta_usd"] == pytest.approx(0.0)
    assert row["max_abs_stored_slippage_departure_usd"] == pytest.approx(0.25)
    summary = fee_rescore.trade_identity_summary(aggregated)
    assert summary["mismatch_count"] == 0
    assert summary["arithmetic_mismatch_count"] == 0
    assert summary["stored_slippage_mismatch_count"] == 2
    assert summary["max_abs_residual_usd"] == pytest.approx(0.0, abs=1e-12)
    assert summary["max_abs_stored_slippage_departure_usd"] == pytest.approx(0.25)
    fee_rescore.assert_trade_identity(aggregated)


def test_trade_identity_classifies_membership_before_a_slippage_departure() -> None:
    # One row keeps a stored slippage (a -0.25 departure) and one null-fee row
    # splits the sums.  The group must fail as membership, never as an
    # arithmetic break caused by the tolerated departure.
    trades = _frame(
        [
            _trade(
                gross_pnl_usd=10.0,
                net_pnl_excl_fees_usd=10.0,
                slippage_cost_usd=0.25,
            ),
            _trade(
                gross_pnl_usd=7.5,
                net_pnl_excl_fees_usd=7.5,
                entry_ts=None,
                signal_ts=None,
            ),
        ],
        TRADE_SCHEMA,
    )
    scored = fee_rescore.rescore_trades(trades, "historical")
    aggregated = fee_rescore.aggregate_trades(scored)
    row = aggregated.row(0, named=True)
    assert row["n_membership_split"] == 1
    assert row["stored_slippage_mismatch_count"] == 1
    summary = fee_rescore.trade_identity_summary(aggregated)
    assert summary["membership_mismatch_count"] == 1
    assert summary["arithmetic_mismatch_count"] == 0
    assert summary["max_abs_stored_slippage_departure_usd"] == pytest.approx(0.25)
    assert math.isfinite(summary["max_abs_residual_usd"])
    with pytest.raises(ValueError, match="trade identity mismatch") as raised:
        fee_rescore.assert_trade_identity(aggregated, regime="historical")
    message = str(raised.value)
    assert "membership divergence" in message
    assert "arithmetic corruption" not in message


def test_trade_identity_flags_arithmetic_corruption_when_membership_is_clean() -> None:
    frame = _identity_frame([-0.05])
    summary = fee_rescore.trade_identity_summary(frame)
    assert summary["mismatch_count"] == 1
    assert summary["membership_mismatch_count"] == 0
    assert summary["arithmetic_mismatch_count"] == 1
    with pytest.raises(ValueError, match="trade identity mismatch") as raised:
        fee_rescore.assert_trade_identity(frame, regime="gross")
    assert "arithmetic corruption" in str(raised.value)
    assert "membership divergence" not in str(raised.value)


def test_trade_identity_takes_the_absolute_residual() -> None:
    # A negative residual beyond tolerance is a mismatch, and the published
    # magnitude is positive: dropping ``abs`` would hide the sign.
    summary = fee_rescore.trade_identity_summary(_identity_frame([-1e-3]))
    assert summary["mismatch_count"] == 1
    assert summary["max_abs_residual_usd"] == pytest.approx(1e-3)
    assert summary["max_abs_delta_usd"] == pytest.approx(1e-3)
    with pytest.raises(ValueError, match="trade identity mismatch"):
        fee_rescore.assert_trade_identity(_identity_frame([-1e-3]))


def test_trade_identity_uses_the_published_delta_and_tolerance() -> None:
    # The published delta is authoritative: the check does not re-sum the
    # money columns, so summation order cannot change the verdict.
    assert fee_rescore.trade_identity_summary(_identity_frame([1e-9]))[
        "mismatch_count"
    ] == 0
    assert fee_rescore.trade_identity_summary(_identity_frame([-1e-9]))[
        "mismatch_count"
    ] == 0
    fee_rescore.assert_trade_identity(_identity_frame([1e-9]))
    fee_rescore.assert_trade_identity(_identity_frame([1e-9]), tolerance=1e-9)
    assert fee_rescore.trade_identity_summary(_identity_frame([1e-3]))[
        "mismatch_count"
    ] == 1
    with pytest.raises(ValueError, match="trade identity mismatch"):
        fee_rescore.assert_trade_identity(_identity_frame([1e-3]))


def test_trade_identity_treats_a_non_finite_delta_as_a_mismatch() -> None:
    # NaN > tolerance is false; a non-finite delta is still a mismatch.
    frame = _identity_frame([float("nan")])
    summary = fee_rescore.trade_identity_summary(frame)
    assert summary["mismatch_count"] == 1
    assert summary["arithmetic_mismatch_count"] == 1
    assert math.isinf(summary["max_abs_delta_usd"])
    assert math.isinf(summary["max_abs_residual_usd"])
    with pytest.raises(ValueError, match="trade identity mismatch"):
        fee_rescore.assert_trade_identity(frame)


def test_trade_identity_treats_a_non_finite_departure_as_a_mismatch() -> None:
    frame = _identity_frame([0.0], expected=[float("inf")])
    summary = fee_rescore.trade_identity_summary(frame)
    assert summary["mismatch_count"] == 1
    assert summary["arithmetic_mismatch_count"] == 1
    with pytest.raises(ValueError, match="trade identity mismatch"):
        fee_rescore.assert_trade_identity(frame)


def test_trade_identity_empty_frame_is_clean() -> None:
    empty = pl.DataFrame(
        schema={"regime": pl.String, "identity_delta_usd": pl.Float64}
    )
    assert fee_rescore.trade_identity_summary(empty) == {
        "mismatch_count": 0,
        "membership_mismatch_count": 0,
        "arithmetic_mismatch_count": 0,
        "stored_slippage_mismatch_count": 0,
        "max_abs_delta_usd": 0.0,
        "max_abs_residual_usd": 0.0,
        "max_abs_stored_slippage_departure_usd": 0.0,
        "tolerance_usd": fee_rescore.IDENTITY_TOLERANCE_USD,
        "mismatch_keys": [],
    }
    fee_rescore.assert_trade_identity(empty)



def test_artifact_and_note_are_deterministic(script, tmp_path: Path) -> None:
    trades = _frame(
        [
            _trade(),
            _trade(
                exit_kind="wallet_sell",
                shares_sold=100.0,
                shares_settled=0.0,
                wallet_leg_gross_usd=10.0,
            ),
        ],
        TRADE_SCHEMA,
    )
    panel = _frame([_panel_row()], PANEL_SCHEMA)
    trades_path = tmp_path / "trades.parquet"
    panel_path = tmp_path / "panel.parquet"
    trades.write_parquet(trades_path)
    panel.write_parquet(panel_path)

    def build() -> tuple[dict, str]:
        artifact = script.build_artifact(
            trades=trades,
            panel=panel,
            trades_path=trades_path,
            panel_path=panel_path,
            regimes=["gross", "cost_5pct", "historical"],
        )
        return artifact, script.render_note(artifact)

    first, first_note = build()
    second, second_note = build()
    assert json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)
    assert first_note == second_note
    assert first["schema"] == fee_rescore.RESCORE_SCHEMA
    assert first["settlement_fee_rate"] == 0.0
    assert set(first["trades"]) == {"gross", "cost_5pct", "historical"}
    assert "not available" not in first_note.split("## Trades", 1)[0]


def test_note_shows_the_charged_total_beside_the_priced_fee(
    script, tmp_path: Path
) -> None:
    # One fee-bearing row with a stored net plus one unresolved row that is
    # charged 1.25 but has no stored net: the priced fee column shows 1.25 and
    # the charged total must still read 2.50.
    trades = _frame(
        [
            _trade(),
            _trade(
                exit_kind="unresolved",
                shares_sold=0.0,
                shares_settled=0.0,
                gross_pnl_usd=None,
                net_pnl_excl_fees_usd=None,
            ),
        ],
        TRADE_SCHEMA,
    )
    panel = _frame([_panel_row()], PANEL_SCHEMA)
    trades_path = tmp_path / "trades.parquet"
    panel_path = tmp_path / "panel.parquet"
    trades.write_parquet(trades_path)
    panel.write_parquet(panel_path)
    artifact = script.build_artifact(
        trades=trades,
        panel=panel,
        trades_path=trades_path,
        panel_path=panel_path,
        regimes=["cost_5pct"],
    )
    row = artifact["trades"]["cost_5pct"][0]
    assert row["n_trades"] == 2
    assert row["n_price_valid"] == 2
    assert row["n_money_priced"] == 1
    assert row["fees_usd"] == pytest.approx(1.25)
    assert row["fees_without_net_usd"] == pytest.approx(1.25)
    assert row["fees_charged_usd"] == pytest.approx(2.50)
    note = script.render_note(artifact)
    trades_section = note.split("## Trades", 1)[1].split("## Panel", 1)[0]
    assert "2.50" in trades_section
    assert "fees no net USD" in trades_section
    assert "net excl all rows USD" in trades_section


def test_artifact_exports_panel_fee_status_counts(script, tmp_path: Path) -> None:
    trades = _frame([_trade()], TRADE_SCHEMA)
    panel = _frame(
        [_panel_row(role="maker"), _panel_row(role=None), _panel_row(role="taker")],
        PANEL_SCHEMA,
    )
    trades_path = tmp_path / "trades.parquet"
    panel_path = tmp_path / "panel.parquet"
    trades.write_parquet(trades_path)
    panel.write_parquet(panel_path)
    artifact = script.build_artifact(
        trades=trades,
        panel=panel,
        trades_path=trades_path,
        panel_path=panel_path,
        regimes=["cost_5pct"],
    )
    panel_counts = artifact["panel_fee_status_counts"]["cost_5pct"]
    assert panel_counts["maker_exempt"] == 1
    assert panel_counts["role_missing"] == 1
    assert panel_counts["priced"] == 1
    note = script.render_note(artifact)
    assert "panel `cost_5pct`" in note


def test_script_rejects_unknown_regime(script, tmp_path: Path) -> None:
    trades_path = tmp_path / "trades.parquet"
    panel_path = tmp_path / "panel.parquet"
    _frame([_trade()], TRADE_SCHEMA).write_parquet(trades_path)
    _frame([_panel_row()], PANEL_SCHEMA).write_parquet(panel_path)
    code = script.main(
        [
            "--trades",
            str(trades_path),
            "--panel",
            str(panel_path),
            "--output",
            str(tmp_path / "out.json"),
            "--note",
            str(tmp_path / "note.md"),
            "--regimes",
            "gross,bogus",
        ]
    )
    assert code == 2
    assert not (tmp_path / "out.json").exists()


def test_script_fails_on_missing_column(script, tmp_path: Path) -> None:
    trades_path = tmp_path / "trades.parquet"
    panel_path = tmp_path / "panel.parquet"
    _frame([_trade()], TRADE_SCHEMA).drop("cohort").write_parquet(trades_path)
    _frame([_panel_row()], PANEL_SCHEMA).write_parquet(panel_path)
    code = script.main(
        [
            "--trades",
            str(trades_path),
            "--panel",
            str(panel_path),
            "--output",
            str(tmp_path / "out.json"),
            "--note",
            str(tmp_path / "note.md"),
            "--regimes",
            "gross",
        ]
    )
    assert code == 2
    assert not (tmp_path / "out.json").exists()


def test_script_rejects_maker_rebate(script, tmp_path: Path, capsys) -> None:
    trades_path = tmp_path / "trades.parquet"
    panel_path = tmp_path / "panel.parquet"
    _frame([_trade()], TRADE_SCHEMA).write_parquet(trades_path)
    _frame([_panel_row()], PANEL_SCHEMA).write_parquet(panel_path)
    code = script.main(
        [
            "--trades",
            str(trades_path),
            "--panel",
            str(panel_path),
            "--output",
            str(tmp_path / "out.json"),
            "--note",
            str(tmp_path / "note.md"),
            "--regimes",
            "gross,maker_rebate",
        ]
    )
    assert code == 2
    assert not (tmp_path / "out.json").exists()
    stderr = capsys.readouterr().err.strip().splitlines()
    assert len(stderr) == 1
    assert "maker_rebate" in stderr[0]


def test_script_writes_artifact_and_note(script, tmp_path: Path) -> None:
    trades_path = tmp_path / "trades.parquet"
    panel_path = tmp_path / "panel.parquet"
    output_path = tmp_path / "out.json"
    note_path = tmp_path / "note.md"
    _frame([_trade()], TRADE_SCHEMA).write_parquet(trades_path)
    _frame([_panel_row()], PANEL_SCHEMA).write_parquet(panel_path)
    code = script.main(
        [
            "--trades",
            str(trades_path),
            "--panel",
            str(panel_path),
            "--output",
            str(output_path),
            "--note",
            str(note_path),
            "--regimes",
            "gross,cost_5pct",
        ]
    )
    assert code == 0
    artifact = json.loads(output_path.read_text(encoding="utf-8"))
    assert artifact["schema"] == fee_rescore.RESCORE_SCHEMA
    assert artifact["schema_version"] == fee_rescore.RESCORE_SCHEMA_VERSION
    assert artifact["inputs"]["trades"]["rows"] == 1
    assert artifact["inputs"]["panel"]["rows"] == 1
    assert artifact["artifact_paths"]["json"] == str(output_path)
    assert artifact["artifact_paths"]["note"] == str(note_path)
    assert artifact["code_version"]["git_sha"]
    assert len(artifact["code_version"]["script_sha256_16"]) == 16
    note = note_path.read_text(encoding="utf-8")
    assert note.startswith("# Copy-trade fee re-score")
    # The note's provenance line names the file it was actually rendered from.
    assert str(output_path) in note.split("## Question", 1)[0]


def test_artifact_exports_the_trade_identity_summary(
    script, tmp_path: Path
) -> None:
    trades_path = tmp_path / "trades.parquet"
    panel_path = tmp_path / "panel.parquet"
    _frame([_trade()], TRADE_SCHEMA).write_parquet(trades_path)
    _frame([_panel_row()], PANEL_SCHEMA).write_parquet(panel_path)
    artifact = script.build_artifact(
        trades=_frame([_trade()], TRADE_SCHEMA),
        panel=_frame([_panel_row()], PANEL_SCHEMA),
        trades_path=trades_path,
        panel_path=panel_path,
        regimes=["gross", "cost_5pct"],
    )
    assert fee_rescore.RESCORE_SCHEMA_VERSION == 4
    assert artifact["schema_version"] == 4
    assert artifact["schema"] == "copy_trade_fee_rescore_v1"
    assert artifact["trades_identity_mismatch_count"] == {"gross": 0, "cost_5pct": 0}
    assert artifact["trades_identity_membership_mismatch_count"] == {
        "gross": 0,
        "cost_5pct": 0,
    }
    assert artifact["trades_identity_arithmetic_mismatch_count"] == {
        "gross": 0,
        "cost_5pct": 0,
    }
    assert artifact["trades_stored_slippage_mismatch_count"] == {
        "gross": 0,
        "cost_5pct": 0,
    }
    assert artifact["trades_identity_max_abs_delta_usd"] == {
        "gross": 0.0,
        "cost_5pct": 0.0,
    }
    assert artifact["trades_identity_max_abs_residual_usd"] == {
        "gross": 0.0,
        "cost_5pct": 0.0,
    }
    assert artifact["trades_identity_max_abs_stored_slippage_departure_usd"] == {
        "gross": 0.0,
        "cost_5pct": 0.0,
    }
    assert artifact["trades_identity_tolerance_usd"] == (
        fee_rescore.IDENTITY_TOLERANCE_USD
    )
    # Every published aggregate row carries the delta next to its net.
    for rows in artifact["trades"].values():
        assert all(row["identity_delta_usd"] == 0.0 for row in rows)


def test_artifact_writes_when_only_the_stored_slippage_disagrees(
    script, tmp_path: Path
) -> None:
    # gross - net_excl is 0.00 where the stored slippage says 0.25.  The stored
    # value is authoritative, so the run publishes the artifact and counts the
    # disagreement instead of aborting on it.
    trades = _frame(
        [
            _trade(
                gross_pnl_usd=10.0,
                net_pnl_excl_fees_usd=10.0,
                slippage_cost_usd=0.25,
            )
        ],
        TRADE_SCHEMA,
    )
    panel = _frame([_panel_row()], PANEL_SCHEMA)
    trades_path = tmp_path / "trades.parquet"
    panel_path = tmp_path / "panel.parquet"
    output_path = tmp_path / "out.json"
    note_path = tmp_path / "note.md"
    trades.write_parquet(trades_path)
    panel.write_parquet(panel_path)
    code = script.main(
        [
            "--trades",
            str(trades_path),
            "--panel",
            str(panel_path),
            "--output",
            str(output_path),
            "--note",
            str(note_path),
            "--regimes",
            "gross,cost_5pct",
        ]
    )
    assert code == 0
    assert output_path.exists() and note_path.exists()
    artifact = json.loads(output_path.read_text(encoding="utf-8"))
    assert artifact["trades_identity_mismatch_count"] == {"gross": 0, "cost_5pct": 0}
    assert artifact["trades_identity_membership_mismatch_count"] == {
        "gross": 0,
        "cost_5pct": 0,
    }
    assert artifact["trades_identity_arithmetic_mismatch_count"] == {
        "gross": 0,
        "cost_5pct": 0,
    }
    assert artifact["trades_stored_slippage_mismatch_count"] == {
        "gross": 1,
        "cost_5pct": 1,
    }
    assert artifact["trades_identity_max_abs_residual_usd"] == {
        "gross": 0.0,
        "cost_5pct": 0.0,
    }
    assert artifact["trades_identity_max_abs_stored_slippage_departure_usd"] == {
        "gross": 0.25,
        "cost_5pct": 0.25,
    }
    row = artifact["trades"]["cost_5pct"][0]
    assert row["stored_slippage_mismatch_count"] == 1
    assert row["slippage_cost_usd"] == pytest.approx(0.25)
    assert row["identity_delta_usd"] == pytest.approx(-0.25)
    assert row["expected_stored_slippage_delta_usd"] == pytest.approx(-0.25)
    assert row["max_abs_stored_slippage_departure_usd"] == pytest.approx(0.25)
    note = note_path.read_text(encoding="utf-8")
    assert "stored slippage kept over gross - net-excl `gross`: 1 row(s)" in note
    assert "max |departure| 0.25 USD" in note



def test_script_fails_before_writing_when_the_trade_identity_breaks(
    script, tmp_path: Path, capsys
) -> None:
    trades_path = tmp_path / "trades.parquet"
    panel_path = tmp_path / "panel.parquet"
    output_path = tmp_path / "out.json"
    note_path = tmp_path / "note.md"
    _frame(
        [
            _trade(),
            _trade(
                gross_pnl_usd=7.5,
                net_pnl_excl_fees_usd=7.5,
                entry_ts=None,
                signal_ts=None,
            ),
        ],
        TRADE_SCHEMA,
    ).write_parquet(trades_path)
    _frame([_panel_row()], PANEL_SCHEMA).write_parquet(panel_path)
    code = script.main(
        [
            "--trades",
            str(trades_path),
            "--panel",
            str(panel_path),
            "--output",
            str(output_path),
            "--note",
            str(note_path),
            "--regimes",
            "historical",
        ]
    )
    assert code != 0
    assert not output_path.exists()
    assert not note_path.exists()
    stderr = capsys.readouterr().err
    assert "trade identity mismatch" in stderr
    # The message is the only operator surface on failure: it names the regime,
    # the cause and the first group key.
    assert "historical" in stderr
    assert "membership divergence" in stderr
    assert repr(("historical", "delay_30s", 30, "2026-05")) in stderr

# --- pinned outputs (guards the speed-up of the fee re-score) -----------------
#
# The digests pin the exact outputs of rescore_trades, rescore_panel and
# aggregate_panel on a seeded synthetic fixture: every value, dtype, column
# order and row order.  A digest change is a behaviour change, not a speed-up.
# To regenerate after a deliberate semantic change, call _pin_digests() and
# copy the result into PIN_DIGESTS.

PIN_SEED = 20261211

_PIN_BOUNDARIES = [
    datetime(2026, 2, 17, 23, 59, tzinfo=UTC),
    datetime(2026, 2, 18, 0, 0, tzinfo=UTC),
    datetime(2026, 3, 29, 23, 59, 59, tzinfo=UTC),
    datetime(2026, 3, 30, 0, 0, tzinfo=UTC),
    datetime(2026, 5, 1, 12, 0, tzinfo=UTC),
    datetime(2026, 5, 1, 12, 0, tzinfo=UTC),
    datetime(2026, 7, 9, 23, 59, tzinfo=UTC),
    datetime(2026, 7, 10, 0, 0, tzinfo=UTC),
]
_PIN_LEAGUES = ["EPL", "epl", "ita1", "seriea", "NCAAB", "lal", "Serie A", None, ""]
_PIN_PRICES = [None, 0.0, 0.01, 0.37, 0.5, 0.5, 0.92, 1.0, 1.2, -0.1]
_PIN_ROLES = ["taker", "TAKER", " taker ", "maker", "MAKER", "mixed", "", None]
_PIN_EXITS = ["settlement", "wallet_sell", "unresolved", None]
_PIN_MARKOUTS = [None, -20.0, 0.0, 0.0, 12.5, 40.0]


def _pin_trades(seed: int) -> pl.DataFrame:
    rng = random.Random(seed)
    rows = []
    for _ in range(96):
        rows.append(
            _trade(
                entry_ts=rng.choice(_PIN_BOUNDARIES + [None]),
                signal_ts=rng.choice(_PIN_BOUNDARIES + [None]),
                league=rng.choice(_PIN_LEAGUES),
                exit_kind=rng.choice(_PIN_EXITS),
                copy_entry_vwap=rng.choice(_PIN_PRICES),
                entry_cost_usd=rng.choice([None, 0.0, 6.25, 50.0, 125.0]),
                shares=rng.choice([None, 0.0, 1.0, 12.5, 100.0, 250.0]),
                shares_sold=rng.choice([None, 0.0, 10.0, 40.0]),
                shares_settled=rng.choice([None, -1.0, 0.0, 30.0, 100.0]),
                wallet_leg_gross_usd=rng.choice([None, 0.0, -12.0, 4.5, 120.0]),
                gross_pnl_usd=rng.choice([None, 0.0, 7.0, -3.25]),
                slippage_cost_usd=rng.choice([None, 0.0, 0.5, 1.25]),
                net_pnl_excl_fees_usd=rng.choice([None, 0.0, 9.0, -4.0]),
            )
        )
    return _frame(rows, TRADE_SCHEMA)


def _pin_panel(seed: int) -> pl.DataFrame:
    rng = random.Random(seed + 1)
    rows = []
    for _ in range(128):
        rows.append(
            _panel_row(
                wallet=rng.choice(["0xa", "0xb", "0xc", "0xd"]),
                condition_id=rng.choice(["0xcond1", "0xcond2", "0xcond3"]),
                token_symbol=rng.choice(["YES", "NO"]),
                timestamp=rng.choice(_PIN_BOUNDARIES + [None]),
                role=rng.choice(_PIN_ROLES),
                exec_price=rng.choice(_PIN_PRICES),
                shares=rng.choice([None, 0.0, 5.0, 100.0]),
                cost_usd=rng.choice([None, 0.0, 2.5, 50.0]),
                league=rng.choice(_PIN_LEAGUES),
                markout_bp_5s=rng.choice(_PIN_MARKOUTS),
                markout_bp_15s=rng.choice(_PIN_MARKOUTS),
                markout_bp_30s=rng.choice(_PIN_MARKOUTS),
                markout_bp_300s=rng.choice(_PIN_MARKOUTS),
            )
        )
    return _frame(rows, PANEL_SCHEMA)


def _digest(frame: pl.DataFrame) -> str:
    payload = {
        "schema": [[name, str(dtype)] for name, dtype in frame.schema.items()],
        "rows": frame.rows(),
    }
    encoded = json.dumps(payload, default=str, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _pin_digests() -> dict[str, str]:
    trades = _pin_trades(PIN_SEED)
    panel = _pin_panel(PIN_SEED)
    scored = pl.concat(
        [
            fee_rescore.rescore_panel(panel, regime)
            for regime in ("gross", "cost_5pct", "historical")
        ]
    )
    return {
        "trades_historical": _digest(fee_rescore.rescore_trades(trades, "historical")),
        "trades_cost_5pct_settle": _digest(
            fee_rescore.rescore_trades(trades, "cost_5pct", settlement_fee_rate=0.02)
        ),
        "panel_historical": _digest(fee_rescore.rescore_panel(panel, "historical")),
        "panel_stacked": _digest(scored),
        "aggregate_panel": _digest(fee_rescore.aggregate_panel(scored)),
        "aggregate_panel_empty": _digest(fee_rescore.aggregate_panel(scored.head(0))),
    }


PIN_DIGESTS: dict[str, str] = {
    "trades_historical": "11965077a60b5a58e16e0eac4de5d07daef47fdcc254b71223e393bf72eca26c",
    "trades_cost_5pct_settle": "17d9513d84427e4d564ef54dfac4aaf5f395ecec8d1ebfa8270a06b2869833d2",
    "panel_historical": "fe4ef205ca5d56c4bb8d69b7ec7a61de59e06cbbb0ea9fe1ac9a38d912a15bb0",
    "panel_stacked": "0ae8757d58a9d1589aa4bc3156aa31e99d554cf722713fa225510852bbfc798a",
    "aggregate_panel": "cbd872bb74bbb518eaf5ecf7e4b428ccafd6fd31e957a670a010969d658b38bd",
    "aggregate_panel_empty": "e6520da6b31b0cbe9844e677f66bb76a4c1537fc642ace99a3a3cb8ac851dc5c",
}


def test_pinned_fixture_is_varied_enough_to_guard_the_optimisation() -> None:
    trades = _pin_trades(PIN_SEED)
    panel = _pin_panel(PIN_SEED)
    rescored_trades = fee_rescore.rescore_trades(trades, "historical")
    rescored_panel = fee_rescore.rescore_panel(panel, "historical")
    assert trades.height == 96 and panel.height == 128
    assert rescored_trades["fee_status"].n_unique() >= 3
    assert rescored_panel["fee_status"].n_unique() >= 3
    assert rescored_panel["fee_rate"].n_unique() >= 3
    assert panel["timestamp"].null_count() > 0 and panel["league"].null_count() > 0
    assert panel["role"].null_count() > 0


def test_fee_rescore_outputs_match_the_pinned_digests() -> None:
    assert _pin_digests() == PIN_DIGESTS
