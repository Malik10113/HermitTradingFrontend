"""Copy-trade model contracts from the audit's minor findings (S1-003, S1-005).

S1-003: ``simulate_fills`` refuses signal frames without the ``window_end`` or
``resolved_ts`` column.  A missing column must never read as "no bound".  A null
value in a present column keeps its meaning.

Synthetic in-memory fixtures only: no ``var/``, no network.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import polars as pl
import pytest

from backend.data.copy_trade import model

WALLET = model.COHORT_B_WALLETS[0]
OTHER = "0x" + "22" * 20
BASE = int(datetime.fromisoformat("2025-06-01T12:00:00+00:00").timestamp())


def _event(
    *,
    wallet: str,
    timestamp: int,
    condition: str = "cond-1",
    price: float = 0.5,
    cost: float = 1_000.0,
    side: str = "BUY",
) -> dict[str, Any]:
    return {
        "wallet": wallet,
        "condition_id": condition,
        "token_symbol": "YES",
        "side": side,
        "timestamp": timestamp,
        "exec_price": price,
        "cost_usd": cost,
        "yes_settlement": 1.0,
        "token_settlement": 1.0,
        "settlement_known": True,
        "resolved_ts": None,
    }


def _frame(rows: list[dict[str, Any]]) -> pl.DataFrame:
    return pl.DataFrame(
        rows,
        schema={
            "wallet": pl.String,
            "condition_id": pl.String,
            "token_symbol": pl.String,
            "side": pl.String,
            "timestamp": pl.Int64,
            "exec_price": pl.Float64,
            "cost_usd": pl.Float64,
            "yes_settlement": pl.Float64,
            "token_settlement": pl.Float64,
            "settlement_known": pl.Boolean,
            "resolved_ts": pl.Int64,
        },
    )


def _prepared_buys(rows: list[dict[str, Any]]) -> pl.DataFrame:
    prepared = model.prepare_events(_frame(rows))
    return model.add_token_ids(
        prepared, condition_ids=sorted(prepared["condition_id"].unique().to_list())
    )


def _signals_and_buys(rows: list[dict[str, Any]]) -> tuple[pl.DataFrame, pl.DataFrame]:
    buys = _prepared_buys(rows)
    return model.build_cohort_b_signals(buys), buys


def _simulate(signals: pl.DataFrame, buys: pl.DataFrame) -> list[dict[str, Any]]:
    sells = pl.DataFrame(schema=buys.schema)
    return model.simulate_fills(
        signals,
        prints=model.PrintIndex(buys),
        sells=model.SellIndex(sells),
        delay=0,
    )


def _one_signal_rows() -> list[dict[str, Any]]:
    return [
        _event(wallet=WALLET, timestamp=BASE, cost=1_000.0),
        _event(wallet=OTHER, timestamp=BASE + 1, cost=5_000.0),
    ]


# ---------------------------------------------------------------------------
# S1-003 — refuse input without the window or resolution columns
# ---------------------------------------------------------------------------


def test_simulate_fills_refuses_signals_without_window_end_column() -> None:
    signals, buys = _signals_and_buys(_one_signal_rows())
    assert "window_end" in signals.columns
    with pytest.raises(ValueError, match="window_end"):
        _simulate(signals.drop("window_end"), buys)


def test_simulate_fills_refuses_signals_without_resolved_ts_column() -> None:
    signals, buys = _signals_and_buys(_one_signal_rows())
    assert "resolved_ts" in signals.columns
    with pytest.raises(ValueError, match="resolved_ts"):
        _simulate(signals.drop("resolved_ts"), buys)


def test_simulate_fills_refusal_names_every_missing_column() -> None:
    signals, buys = _signals_and_buys(_one_signal_rows())
    with pytest.raises(ValueError) as excinfo:
        _simulate(signals.drop(["window_end", "resolved_ts"]), buys)
    message = str(excinfo.value)
    assert "window_end" in message
    assert "resolved_ts" in message


def test_simulate_fills_refuses_a_frame_missing_the_columns_even_when_empty() -> None:
    signals, buys = _signals_and_buys(_one_signal_rows())
    with pytest.raises(ValueError, match="window_end"):
        _simulate(signals.head(0).drop("window_end"), buys)


def test_null_values_in_present_columns_keep_their_meaning() -> None:
    # Both columns present, values null: no window bound and no resolution
    # bound, exactly as before the column check existed.
    signals, buys = _signals_and_buys(_one_signal_rows())
    nulled = signals.with_columns(
        pl.lit(None, dtype=pl.Int64).alias("window_end"),
        pl.lit(None, dtype=pl.Int64).alias("resolved_ts"),
    )
    trades = _simulate(nulled, buys)
    counters = trades.pop()["__counters__"]
    assert len(trades) == 1
    assert trades[0]["wallet"] == WALLET
    assert counters["filled"] == 1


def test_null_window_end_value_still_allows_a_fill_after_the_window_bound() -> None:
    # A null window_end is "no bound", so a print one hour after the signal is
    # still reachable through the walk's search window.
    signals, buys = _signals_and_buys(
        [
            _event(wallet=WALLET, timestamp=BASE, cost=1_000.0),
            _event(wallet=OTHER, timestamp=BASE + 60, cost=5_000.0),
        ]
    )
    nulled = signals.with_columns(pl.lit(None, dtype=pl.Int64).alias("window_end"))
    trades = _simulate(nulled, buys)
    trades.pop()
    assert len(trades) == 1
    assert trades[0]["entry_ts"] == BASE + 60


def test_production_signal_builders_emit_both_columns() -> None:
    signals, _buys = _signals_and_buys(_one_signal_rows())
    assert {"window_end", "resolved_ts"} <= set(signals.columns)
    empty = model.build_cohort_b_signals(
        pl.DataFrame(schema=_prepared_buys(_one_signal_rows()).schema)
    )
    assert {"window_end", "resolved_ts"} <= set(empty.columns)
    assert empty.height == 0
    assert "window_end" in model._empty_signals().columns
    assert "resolved_ts" in model._empty_signals().columns
