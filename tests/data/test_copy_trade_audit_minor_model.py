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


# ---------------------------------------------------------------------------
# S1-005 — execution_source labels are pinned, not inferred
# ---------------------------------------------------------------------------

EXPECTED_EXECUTION_SOURCE = {
    "Frictionless": "Frictionless",
    "Optimistic": "Optimistic",
    "Conservative": "Conservative",
    "Stress": "Stress",
    "Book": "conservative_fallback",
}


def test_profile_set_is_pinned() -> None:
    assert tuple(EXPECTED_EXECUTION_SOURCE) == model.PROFILES


@pytest.mark.parametrize("profile", sorted(EXPECTED_EXECUTION_SOURCE))
def test_execution_source_label_for_a_closed_fill(profile: str) -> None:
    signals, buys = _signals_and_buys(_one_signal_rows())
    trades = _simulate(signals, buys)
    trades.pop()
    assert len(trades) == 1
    rows, _slip, _entry = model.apply_profile(trades, profile)
    assert len(rows) == 1
    assert rows[0]["profile"] == profile
    assert rows[0]["execution_source"] == EXPECTED_EXECUTION_SOURCE[profile]


@pytest.mark.parametrize("profile", sorted(EXPECTED_EXECUTION_SOURCE))
def test_execution_source_label_for_an_unresolved_fill(profile: str) -> None:
    trade = {
        "wallet": WALLET,
        "raw_entry": 0.5,
        "shares": 100.0,
        "exit_kind": "unresolved",
        "raw_exit": float("nan"),
    }
    rows, slip, entry = model.apply_profile([trade], profile)
    assert len(rows) == 1
    assert rows[0]["execution_source"] == EXPECTED_EXECUTION_SOURCE[profile]
    assert rows[0]["net_pnl_excl_fees_usd"] is None
    assert slip == 0.0
    # The run totals count closed fills only; an unresolved row adds no entry cost.
    assert entry == 0.0


def test_execution_source_is_not_a_profile_alias_for_book() -> None:
    # Book is the only profile whose label differs from its name.
    assert model._execution_source("Book") == "conservative_fallback"
    for profile in EXPECTED_EXECUTION_SOURCE:
        if profile != "Book":
            assert model._execution_source(profile) == profile


def test_unknown_profile_is_refused_not_relabelled() -> None:
    with pytest.raises(ValueError, match="unknown profile"):
        model.apply_profile([], "Realistic")


# ---------------------------------------------------------------------------
# S1 — the entry search window is inclusive at start + SEARCH_WINDOW_SECONDS
# ---------------------------------------------------------------------------


def _print_index(rows: list[tuple[int, int, float, float]]) -> model.PrintIndex:
    """``(token_id, timestamp, exec_price, cost_usd)`` prints."""

    return model.PrintIndex(
        pl.DataFrame(
            rows,
            schema={
                "token_id": pl.Int64,
                "timestamp": pl.Int64,
                "exec_price": pl.Float64,
                "cost_usd": pl.Float64,
            },
            orient="row",
        )
    )


def test_search_window_is_one_hour() -> None:
    assert model.SEARCH_WINDOW_SECONDS == 3600


def test_walk_uses_a_print_exactly_at_the_search_window_end() -> None:
    start = BASE
    index = _print_index([(1, start + model.SEARCH_WINDOW_SECONDS, 0.5, 100.0)])
    walked = index.walk(1, start_ts=start, target_usd=100.0, signal_ts=start - 1)
    assert walked is not None
    raw_entry, filled, shares, used, first_price, first_ts, last_ts = walked
    assert filled == pytest.approx(100.0)
    assert last_ts == start + model.SEARCH_WINDOW_SECONDS
    assert first_ts == start + model.SEARCH_WINDOW_SECONDS
    assert used == 1


def test_walk_refuses_a_print_one_second_after_the_search_window() -> None:
    start = BASE
    index = _print_index([(1, start + model.SEARCH_WINDOW_SECONDS + 1, 0.5, 100.0)])
    assert index.walk(1, start_ts=start, target_usd=100.0, signal_ts=start - 1) is None


def test_walk_stops_at_the_window_and_keeps_the_later_print_unconsumed() -> None:
    start = BASE
    index = _print_index(
        [
            (1, start + 1, 0.5, 50.0),
            (1, start + model.SEARCH_WINDOW_SECONDS, 0.5, 50.0),
            (1, start + model.SEARCH_WINDOW_SECONDS + 1, 0.5, 50.0),
        ]
    )
    walked = index.walk(1, start_ts=start, target_usd=500.0, signal_ts=start - 1)
    assert walked is not None
    _raw, filled, _shares, used, _fp, _ft, last_ts = walked
    assert used == 2
    assert filled == pytest.approx(100.0)
    assert last_ts == start + model.SEARCH_WINDOW_SECONDS
    # The print past the window was never consumed.
    assert index.remaining[2] == pytest.approx(50.0)


def test_simulated_entry_at_the_search_window_end_is_filled() -> None:
    signal_ts = BASE
    rows = [
        _event(wallet=WALLET, timestamp=signal_ts, cost=1_000.0),
        _event(
            wallet=OTHER,
            timestamp=signal_ts + model.SEARCH_WINDOW_SECONDS,
            cost=5_000.0,
        ),
    ]
    signals, buys = _signals_and_buys(rows)
    signals = signals.with_columns(
        pl.lit(signal_ts + 10 * model.SEARCH_WINDOW_SECONDS, dtype=pl.Int64).alias(
            "window_end"
        )
    )
    trades = _simulate(signals, buys)
    trades.pop()
    assert len(trades) == 1
    assert trades[0]["entry_ts"] == signal_ts + model.SEARCH_WINDOW_SECONDS


def test_simulated_entry_one_second_past_the_search_window_is_missed() -> None:
    signal_ts = BASE
    rows = [
        _event(wallet=WALLET, timestamp=signal_ts, cost=1_000.0),
        _event(
            wallet=OTHER,
            timestamp=signal_ts + model.SEARCH_WINDOW_SECONDS + 1,
            cost=5_000.0,
        ),
    ]
    signals, buys = _signals_and_buys(rows)
    signals = signals.with_columns(
        pl.lit(signal_ts + 10 * model.SEARCH_WINDOW_SECONDS, dtype=pl.Int64).alias(
            "window_end"
        )
    )
    trades = _simulate(signals, buys)
    counters = trades.pop()["__counters__"]
    assert trades == []
    assert counters["missed"] == 1
