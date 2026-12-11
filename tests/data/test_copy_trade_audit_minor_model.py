"""Copy-trade model contracts from the audit's minor findings (S1-003, S1-005).

S1-003: ``simulate_fills`` refuses signal frames without the ``window_end`` or
``resolved_ts`` column.  A missing column must never read as "no bound".  A null
value in a present column keeps its meaning.

Synthetic in-memory fixtures only: no ``var/``, no network.
"""

from __future__ import annotations

import hashlib
import json
import random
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


# ---------------------------------------------------------------------------
# C9 — output pin for the functions whose implementation is optimised.
#
# Both snapshots are seeded and fixture-only.  Each is canonicalised to JSON
# (exact float repr, int/float/None/NaN distinguished, list order kept) and
# hashed.  The hash was generated from the pre-optimisation code, so any
# change to a value, dtype, row order or column order breaks the pin.
# ---------------------------------------------------------------------------

PIN_WALLETS = ["0x" + f"{byte:02x}" * 20 for byte in (0x31, 0x32, 0x33, 0x34, 0x35)]
PIN_SELL_INDEX_DIGEST = "b8f38b88ccc4fbe30255eafd3a124187dd1cec3afc6a4edba8620fa794976d5d"
PIN_APPLY_PROFILE_DIGEST = "29cccbe3ad1465142d3d7b3eac86f268dbacea2a7a18c62aa4fa7ad8d16f76b7"


def _pin_sells() -> pl.DataFrame:
    rng = random.Random(20261211)
    rows: list[tuple[Any, ...]] = []
    prices = [0.2, 0.5, 0.5, 0.75, 0.0, None, float("nan"), 0.999]
    costs = [100.0, 250.0, 0.0, None, 1_000.0, 37.5]
    for _ in range(1_500):
        wallet = rng.choice(PIN_WALLETS[:4])  # the fifth wallet has no sells
        token = rng.randint(1, 6)  # token 6 has no sells at all
        timestamp = BASE + 60 * rng.randint(0, 40)  # dense, many ties
        rows.append((wallet, token, timestamp, rng.choice(prices), rng.choice(costs)))
    return pl.DataFrame(
        rows,
        schema={
            "wallet": pl.String,
            "token_id": pl.Int64,
            "timestamp": pl.Int64,
            "exec_price": pl.Float64,
            "cost_usd": pl.Float64,
        },
        orient="row",
    )


def _pin_sell_index_snapshot() -> list[Any]:
    index = model.SellIndex(_pin_sells())
    snapshot: list[Any] = []
    seen_sets: list[set[tuple[str, int]]] = [
        set(),
        {(PIN_WALLETS[0], 1), (PIN_WALLETS[1], 2), (PIN_WALLETS[2], 3)},
        {(wallet, token) for wallet in PIN_WALLETS for token in range(1, 7)},
    ]
    for wallet in PIN_WALLETS:
        for token in range(1, 8):
            for after_ts in (BASE - 60, BASE, BASE + 300, BASE + 1_200):
                for before_ts in (BASE + 600, BASE + 2_400, BASE + 10**6):
                    first = index.first_after(
                        wallet, token, after_ts=after_ts, before_ts=before_ts
                    )
                    between = index.sells_between(
                        wallet, token, after_ts=after_ts, before_ts=before_ts
                    )
                    snapshot.append(
                        [wallet, token, after_ts, before_ts, first, [list(item) for item in between]]
                    )
    for seen in seen_sets:
        snapshot.append(["missed_close", index.missed_close_count(seen)])
        snapshot.append(
            ["missed_close_signals", index.missed_close_count(seen, {(PIN_WALLETS[0], 1), (PIN_WALLETS[3], 5)})]
        )
    return snapshot


def _pin_trades() -> list[dict[str, Any]]:
    rng = random.Random(20261212)
    trades: list[dict[str, Any]] = []
    raw_entries = [0.1, 0.25, 0.4999, 0.5, 0.75, 0.9, 0.9995]
    shares_choices = [100.0, 1234.5678, 0.0001, 4000.0]
    raw_exits = [0.0005, 0.3, 0.5, 0.9995]
    for index in range(300):
        kind = rng.choice(["sell", "settlement", "unresolved"])
        shares = rng.choice(shares_choices)
        raw_entry = rng.choice(raw_entries)
        raw_exit = float("nan") if kind == "unresolved" else rng.choice(raw_exits)
        trade: dict[str, Any] = {
            "wallet": PIN_WALLETS[index % len(PIN_WALLETS)],
            "condition_id": f"cond-{index % 7}",
            "condition_code": index % 7,
            "token_symbol": "YES",
            "token_id": index % 11,
            "decision_month": "all",
            "signal_ts": BASE + index,
            "signal_month": "2025-06",
            "entry_ts": BASE + index + 1,
            "raw_entry": raw_entry,
            "shares": shares,
            "entry_cost_usd": shares * raw_entry,
            "exit_kind": kind,
            "exit_ts": BASE + index + 2 + rng.randint(0, 500),
            "raw_exit": raw_exit,
            "shares_sold": shares,
            "shares_settled": 0.0,
            "shares_unresolved": 0.0,
            "remainder_kind": None,
            "settlement_price": None,
            "partial_exit": False,
            "capacity_capped": index % 5 == 0,
            "walk_prints": 1 + index % 4,
            "delay_move_bps": None if index % 6 == 0 else float(index % 9) - 4.0,
            "_index": index,
            "_proceeds": shares * raw_entry,
            "_net": 0.0,
        }
        if kind == "sell" and rng.random() < 0.3:
            settled = shares * rng.choice([0.25, 0.4, 0.5])
            trade["shares_settled"] = settled
            trade["shares_sold"] = shares - settled
            trade["remainder_kind"] = "settlement"
            trade["settlement_price"] = rng.choice([0.0, 1.0])
            trade["partial_exit"] = True
        trades.append(trade)
    trades.append({"__counters__": {"filled": len(trades), "missed": 0}})
    return trades


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=False, allow_nan=True, separators=(",", ":"))


def _sell_index_digest() -> str:
    return hashlib.sha256(_canonical(_pin_sell_index_snapshot()).encode()).hexdigest()


def _apply_profile_digest() -> str:
    trades = _pin_trades()
    snapshot: list[Any] = []
    for profile in model.PROFILES:
        rows, total_slip, total_entry = model.apply_profile(trades, profile)
        snapshot.append([profile, rows, total_slip, total_entry])
        for trade in trades:
            values = model.profile_values(trade, profile)
            snapshot.append(None if values is None else list(values))
    return hashlib.sha256(_canonical(snapshot).encode()).hexdigest()


def test_sell_index_outputs_are_pinned() -> None:
    assert _sell_index_digest() == PIN_SELL_INDEX_DIGEST


def test_apply_profile_outputs_are_pinned() -> None:
    assert _apply_profile_digest() == PIN_APPLY_PROFILE_DIGEST


def test_sell_index_tied_timestamps_keep_price_then_notional_order() -> None:
    # Same wallet, token and timestamp: the index order is price, then notional.
    sells = pl.DataFrame(
        [
            (PIN_WALLETS[0], 1, BASE, 0.7, 10.0),
            (PIN_WALLETS[0], 1, BASE, 0.4, 20.0),
            (PIN_WALLETS[0], 1, BASE, 0.4, 5.0),
        ],
        schema={
            "wallet": pl.String,
            "token_id": pl.Int64,
            "timestamp": pl.Int64,
            "exec_price": pl.Float64,
            "cost_usd": pl.Float64,
        },
        orient="row",
    )
    index = model.SellIndex(sells)
    assert index.first_after(PIN_WALLETS[0], 1, after_ts=BASE - 1, before_ts=BASE + 1) == (
        BASE,
        0.4,
    )
    between = index.sells_between(PIN_WALLETS[0], 1, after_ts=BASE - 1, before_ts=BASE)
    assert [(ts, price) for ts, price, _shares in between] == [(BASE, 0.4), (BASE, 0.4), (BASE, 0.7)]
    assert between[0][2] == pytest.approx(5.0 / 0.4)
