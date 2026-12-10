"""Copy-trade audit fixes in the fill simulators (A8, A15).

A8: an unresolved position books no net, but its stake is returned to cash when
its slot is released, so a later signal is not refused for lack of cash.

A15: the entry walk never uses a print at or after the market's resolution, and
never a print after the signal's window end (the window end itself is kept).

Synthetic in-memory fixtures only: no ``var/``, no network.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import polars as pl
import pytest

from backend.data.copy_trade import model, sltp
from backend.data.copy_trade.sltp_contracts import ExitSpec, SizingSpec

OTHER = "0x" + "22" * 20
WALLET = "0x" + "11" * 20
BASE = int(datetime.fromisoformat("2025-06-01T12:00:00+00:00").timestamp())


def _event(
    *,
    wallet: str,
    condition: str = "cond-1",
    timestamp: int,
    price: float = 0.5,
    cost: float = 1_000.0,
    settlement: float | None = 1.0,
    known: bool = True,
    resolved: int | None = None,
) -> dict[str, Any]:
    return {
        "wallet": wallet,
        "condition_id": condition,
        "token_symbol": "YES",
        "side": "BUY",
        "timestamp": timestamp,
        "exec_price": price,
        "cost_usd": cost,
        "yes_settlement": settlement,
        "token_settlement": settlement,
        "settlement_known": known,
        "resolved_ts": resolved,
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


def _model_run(
    rows: list[dict[str, Any]],
    *,
    window_end: int | None = None,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Run ``simulate_fills`` over cohort-B signals built from ``rows``.

    Every BUY row is a print; a row whose wallet is a cohort-B wallet is also a
    signal.  ``window_end`` overrides the signal window end for every signal.
    """

    buys = model.prepare_events(_frame(rows))
    buys = model.add_token_ids(
        buys, condition_ids=sorted(buys["condition_id"].unique().to_list())
    )
    signals = model.build_cohort_b_signals(buys)
    if window_end is not None:
        signals = signals.with_columns(
            pl.lit(window_end, dtype=pl.Int64).alias("window_end")
        )
    result = model.simulate_fills(
        signals,
        prints=model.PrintIndex(buys),
        sells=model.SellIndex(buys.filter(pl.col("side") == "SELL")),
        delay=0,
    )
    counters = result.pop()["__counters__"] if result else {}
    return result, counters


# ---------------------------------------------------------------------------
# A8 — unresolved stake returns to cash (model.py)
# ---------------------------------------------------------------------------


def test_model_unresolved_stake_returns_to_cash_for_a_later_fill(monkeypatch) -> None:
    monkeypatch.setattr(model, "PAPER_BANKROLL_USD", 1_000.0)
    resolved = BASE + 1_000
    rows = [
        # First signal: unknown settlement, so the position is unresolved.
        _event(
            wallet=model.COHORT_B_WALLETS[0],
            timestamp=BASE,
            cost=100_000.0,
            settlement=None,
            known=False,
            resolved=resolved,
        ),
        _event(wallet=OTHER, timestamp=BASE + 1, cost=5_000.0),
        # Second signal at the release second, in another market: the cash the
        # first position took must be back, or this signal is refused.
        _event(
            wallet=model.COHORT_B_WALLETS[1],
            condition="cond-2",
            timestamp=resolved,
            cost=100_000.0,
        ),
        _event(wallet=OTHER, condition="cond-2", timestamp=resolved + 1, cost=5_000.0),
    ]
    trades, counters = _model_run(rows)
    assert len(trades) == 2
    first, second = trades
    assert first["exit_kind"] == "unresolved"
    assert first["entry_cost_usd"] == pytest.approx(1_000.0, abs=1e-6)
    assert second["entry_cost_usd"] == pytest.approx(1_000.0, abs=1e-6)
    assert counters.get("cash", 0) == 0
    assert counters["filled"] == 2
    # Realised net of the unresolved trade is still excluded (zero, not None
    # pretending to be a fill): the profile reports it as not available.
    rows_net, _slip, _entry = model.apply_profile(trades, "Frictionless")
    assert rows_net[0]["net_pnl_excl_fees_usd"] is None


# ---------------------------------------------------------------------------
# A15 — entry walk stops at resolution and window end (model.py)
# ---------------------------------------------------------------------------


def test_model_entry_print_at_resolution_is_not_used() -> None:
    resolved = BASE + 1_000
    rows = [
        _event(
            wallet=model.COHORT_B_WALLETS[0],
            timestamp=BASE,
            cost=100_000.0,
            resolved=resolved,
        ),
        _event(wallet=OTHER, timestamp=resolved, cost=5_000.0),
    ]
    trades, counters = _model_run(rows)
    assert trades == []
    assert counters["missed"] == 1
    assert counters["filled"] == 0


def test_model_entry_print_before_resolution_is_used() -> None:
    resolved = BASE + 1_000
    rows = [
        _event(
            wallet=model.COHORT_B_WALLETS[0],
            timestamp=BASE,
            cost=100_000.0,
            resolved=resolved,
        ),
        _event(wallet=OTHER, timestamp=resolved - 1, cost=5_000.0),
        _event(wallet=OTHER, timestamp=resolved + 5, cost=5_000.0),
    ]
    trades, counters = _model_run(rows)
    assert len(trades) == 1
    assert trades[0]["entry_ts"] == resolved - 1
    assert counters["filled"] == 1


def test_model_entry_print_after_window_end_is_not_used() -> None:
    window_end = BASE + 500
    rows = [
        _event(wallet=model.COHORT_B_WALLETS[0], timestamp=BASE, cost=100_000.0),
        _event(wallet=OTHER, timestamp=window_end + 1, cost=5_000.0),
    ]
    trades, counters = _model_run(rows, window_end=window_end)
    assert trades == []
    assert counters["missed"] == 1


def test_model_entry_print_at_window_end_is_kept() -> None:
    window_end = BASE + 500
    rows = [
        _event(wallet=model.COHORT_B_WALLETS[0], timestamp=BASE, cost=100_000.0),
        _event(wallet=OTHER, timestamp=window_end, cost=5_000.0),
    ]
    trades, _counters = _model_run(rows, window_end=window_end)
    assert len(trades) == 1
    assert trades[0]["entry_ts"] == window_end


# ---------------------------------------------------------------------------
# sltp.simulate: same two rules (sltp.py)
# ---------------------------------------------------------------------------

EVENT_SCHEMA = {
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
}
SIGNAL_SCHEMA = {
    "decision_month": pl.String,
    "wallet": pl.String,
    "condition_id": pl.String,
    "token_symbol": pl.String,
    "timestamp": pl.Int64,
    "signal_price": pl.Float64,
    "signal_cost_usd": pl.Float64,
    "yes_settlement": pl.Float64,
    "token_settlement": pl.Float64,
    "settlement_known": pl.Boolean,
    "resolved_ts": pl.Int64,
    "window_end": pl.Int64,
}


def _print(*, ts: int, price: float = 0.5, cost: float = 100_000.0, cond: str = "cond-1"):
    return {
        "wallet": OTHER,
        "condition_id": cond,
        "token_symbol": "YES",
        "side": "BUY",
        "timestamp": ts,
        "exec_price": price,
        "cost_usd": cost,
        "yes_settlement": 1.0,
        "token_settlement": 1.0,
        "settlement_known": True,
        "resolved_ts": None,
    }


def _signal(
    *,
    ts: int,
    wallet: str = WALLET,
    cond: str = "cond-1",
    window_end: int,
    resolved_ts: int | None = None,
    settlement: float | None = 1.0,
    known: bool = True,
) -> dict[str, Any]:
    return {
        "decision_month": "2025-06",
        "wallet": wallet,
        "condition_id": cond,
        "token_symbol": "YES",
        "timestamp": ts,
        "signal_price": 0.5,
        "signal_cost_usd": 100_000.0,
        "yes_settlement": settlement,
        "token_settlement": settlement,
        "settlement_known": known,
        "resolved_ts": resolved_ts,
        "window_end": window_end,
    }


def _sltp_run(events: list[dict[str, Any]], signals: list[dict[str, Any]]) -> dict[str, Any]:
    event_frame = pl.DataFrame(events, schema=EVENT_SCHEMA)
    signal_frame = pl.DataFrame(signals, schema=SIGNAL_SCHEMA)
    conditions = sorted(
        set(event_frame["condition_id"].to_list())
        | set(signal_frame["condition_id"].to_list())
    )
    prepared = model.add_token_ids(
        model.prepare_events(event_frame), condition_ids=conditions
    )
    mapping = {value: index for index, value in enumerate(conditions)}
    indexed = (
        signal_frame.with_columns(
            pl.col("condition_id")
            .replace_strict(mapping, default=-1, return_dtype=pl.Int32)
            .alias("condition_code"),
        )
        .with_columns(
            (pl.col("condition_code") * 2).cast(pl.Int32).alias("token_id"),
        )
        .sort("timestamp")
    )
    buys = prepared.filter(pl.col("side") == "BUY")
    sells = prepared.filter(pl.col("side") == "SELL")
    prints = model.PrintIndex(buys)
    return sltp.simulate(
        signals=sltp.build_signal_frame(indexed),
        prints=prints,
        sells=model.SellIndex(sells),
        price_paths=sltp.PricePathIndex(prints),
        sizing=SizingSpec(
            mode="fixed_stake",
            fixed_stake_usd=1_000.0,
            max_position_fraction=1.0,
            signal_notional_fraction=None,
        ),
        exit_spec=ExitSpec(stop_bps=None, take_bps=None, fill_model="wallet_only"),
        delay_s=0,
        collect_trades=True,
    )


def test_sltp_unresolved_stake_returns_to_cash_for_a_later_fill(monkeypatch) -> None:
    monkeypatch.setattr(sltp, "BASE_BANKROLL_USD", 1_000.0)
    resolved = BASE + 1_000
    events = [
        _print(ts=BASE + 1, cost=5_000.0, cond="cond-1"),
        _print(ts=resolved + 1, cost=5_000.0, cond="cond-2"),
    ]
    signals = [
        _signal(
            ts=BASE,
            cond="cond-1",
            window_end=BASE + 500,
            resolved_ts=resolved,
            settlement=None,
            known=False,
        ),
        _signal(
            ts=resolved,
            cond="cond-2",
            wallet=OTHER,
            window_end=resolved + 5_000,
            resolved_ts=resolved + 4_000,
        ),
    ]
    result = _sltp_run(events, signals)
    trades = result["trades"]
    assert len(trades) == 2
    first, second = trades
    assert first["exit_kind"] == "unresolved"
    assert second["entry_cost_usd"] == pytest.approx(1_000.0, abs=1e-6)
    # The unresolved position books zero net; the bankroll is unchanged by it.
    assert result["profiles"]["frictionless"]["_trade_rows"][0]["net"] == 0.0


def test_sltp_unresolved_remainder_returns_its_stake_after_partial_exit(
    monkeypatch,
) -> None:
    monkeypatch.setattr(sltp, "BASE_BANKROLL_USD", 1_000.0)
    resolved = BASE + 1_000
    sell = _print(ts=BASE + 100, price=0.5, cost=500.0, cond="cond-1")
    sell.update({"wallet": WALLET, "side": "SELL"})
    events = [
        # Entry: $1,000 at 0.5 buys 2,000 shares.
        _print(ts=BASE + 1, price=0.5, cost=1_000.0, cond="cond-1"),
        # The position's wallet sells; only $600 of bids at 0.6 (1,000 shares)
        # exist, so half the position is sold and the remainder is unresolved.
        sell,
        _print(ts=BASE + 200, price=0.6, cost=600.0, cond="cond-1"),
        # A later fill in another market, at the release second.  Cash after
        # release is 1,100, so the full $1,000 stake fits; a remainder that
        # lost its stake would leave only 600 of cash and cap this fill.
        _print(ts=resolved + 1, price=0.5, cost=5_000.0, cond="cond-2"),
    ]
    signals = [
        _signal(
            ts=BASE,
            cond="cond-1",
            window_end=BASE + 2_500,
            resolved_ts=resolved,
            settlement=None,
            known=False,
        ),
        _signal(ts=resolved, cond="cond-2", wallet=OTHER, window_end=resolved + 2_500),
    ]
    result = _sltp_run(events, signals)
    assert len(result["trades"]) == 2
    trade, later = result["trades"]
    assert later["entry_cost_usd"] == pytest.approx(1_000.0, abs=1e-6)
    assert trade["exit_kind"] == "wallet_sell"
    assert trade["exit_kind"] == "wallet_sell"
    assert trade["remainder_kind"] == "unresolved"
    assert trade["shares"] == pytest.approx(2_000.0, abs=1e-6)
    assert trade["shares_sold"] == pytest.approx(1_000.0, abs=1e-6)
    assert trade["shares_unresolved"] == pytest.approx(1_000.0, abs=1e-6)
    assert trade["entry_cost_usd"] == pytest.approx(1_000.0, abs=1e-6)
    # Net = sold proceeds (600) minus half the stake (500); the unresolved
    # half of the stake (500) is returned to cash when the slot is released,
    # so it books no loss.  Cash after release = 1,000 - 1,000 + 1,100 = 1,100.
    rows = result["profiles"]["frictionless"]["_trade_rows"]
    assert rows[0]["net"] == pytest.approx(100.0, abs=1e-6)


def test_sltp_entry_print_at_resolution_is_not_used() -> None:
    resolved = BASE + 1_000
    events = [_print(ts=resolved, cost=5_000.0)]
    signals = [
        _signal(ts=BASE, window_end=BASE + 2_500, resolved_ts=resolved),
    ]
    result = _sltp_run(events, signals)
    assert result["trades"] == []
    assert result["counters"]["missed"] == 1


def test_sltp_entry_print_before_resolution_is_used() -> None:
    resolved = BASE + 1_000
    events = [_print(ts=resolved - 1, cost=5_000.0)]
    signals = [
        _signal(ts=BASE, window_end=BASE + 2_500, resolved_ts=resolved),
    ]
    result = _sltp_run(events, signals)
    assert len(result["trades"]) == 1
    assert result["trades"][0]["entry_ts"] == resolved - 1
