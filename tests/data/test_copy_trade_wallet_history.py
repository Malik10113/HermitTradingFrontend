"""Offline tests for the expanding-window wallet history ledger.

Synthetic Polars frames only: no network, no sibling repo, no wall clock and no
randomness.  Assertions pin the no-future-leakage contract above all else.
"""

from __future__ import annotations

import math

import polars as pl
import pytest

from backend.data.copy_trade.wallet_history import (
    ExpandingWalletLedger,
    HistorySpec,
    WalletLot,
    WalletSell,
    build_lots,
)

BUY_COLUMNS = [
    "wallet",
    "token_id",
    "condition_id",
    "league",
    "timestamp",
    "exec_price",
    "cost_usd",
    "token_settlement",
    "settlement_known",
    "resolved_ts",
]

SELL_COLUMNS = [
    "wallet",
    "condition_id",
    "token_id",
    "timestamp",
    "exec_price",
    "cost_usd",
    "token_settlement",
    "settlement_known",
    "resolved_ts",
]


BUY_SCHEMA = {
    "wallet": pl.String,
    "token_id": pl.Int64,
    "condition_id": pl.String,
    "league": pl.String,
    "timestamp": pl.Int64,
    "exec_price": pl.Float64,
    "cost_usd": pl.Float64,
    "token_settlement": pl.Float64,
    "settlement_known": pl.Boolean,
    "resolved_ts": pl.Int64,
}

SELL_SCHEMA = {
    "wallet": pl.String,
    "condition_id": pl.String,
    "token_id": pl.Int64,
    "timestamp": pl.Int64,
    "exec_price": pl.Float64,
    "cost_usd": pl.Float64,
    "token_settlement": pl.Float64,
    "settlement_known": pl.Boolean,
    "resolved_ts": pl.Int64,
}


def buy_row(
    *,
    wallet: str = "w",
    token_id: int = 1,
    condition_id: str = "c1",
    league: str = "epl",
    timestamp: int = 100,
    exec_price: float = 0.5,
    cost_usd: float = 10.0,
    token_settlement: float = 1.0,
    settlement_known: bool = True,
    resolved_ts: int | None = 1000,
) -> dict[str, object]:
    return {
        "wallet": wallet,
        "token_id": token_id,
        "condition_id": condition_id,
        "league": league,
        "timestamp": timestamp,
        "exec_price": exec_price,
        "cost_usd": cost_usd,
        "token_settlement": token_settlement,
        "settlement_known": settlement_known,
        "resolved_ts": resolved_ts,
    }


def sell_row(
    *,
    wallet: str = "w",
    condition_id: str = "c1",
    token_id: int | None = 1,
    timestamp: int = 150,
    exec_price: float = 0.6,
    cost_usd: float = 6.0,
    token_settlement: float = 1.0,
    settlement_known: bool = True,
    resolved_ts: int | None = 1000,
) -> dict[str, object]:
    return {
        "wallet": wallet,
        "condition_id": condition_id,
        "token_id": token_id,
        "timestamp": timestamp,
        "exec_price": exec_price,
        "cost_usd": cost_usd,
        "token_settlement": token_settlement,
        "settlement_known": settlement_known,
        "resolved_ts": resolved_ts,
    }


def frame(rows: list[dict[str, object]], columns: list[str]) -> pl.DataFrame:
    schema = BUY_SCHEMA if columns == BUY_COLUMNS else SELL_SCHEMA
    return pl.DataFrame(rows, schema=schema)


def ledger(
    buys: list[dict[str, object]],
    sells: list[dict[str, object]] | None = None,
    *,
    spec: HistorySpec = HistorySpec(),
) -> ExpandingWalletLedger:
    lots, observations = build_lots(
        buys=frame(buys, BUY_COLUMNS),
        sells=frame(sells or [], SELL_COLUMNS),
    )
    return ExpandingWalletLedger(lots=lots, sells=observations, spec=spec)


def test_build_lots_normalises_and_orders_deterministically() -> None:
    buys = [
        buy_row(wallet="b", resolved_ts=2000, condition_id="c2", timestamp=50),
        buy_row(wallet="a", resolved_ts=1000, condition_id="c2", timestamp=90),
        buy_row(wallet="a", resolved_ts=1000, condition_id="c1", timestamp=10),
    ]
    sells = [
        sell_row(wallet="a", condition_id="c2", resolved_ts=2000, timestamp=120),
        sell_row(wallet="b", condition_id="c3", resolved_ts=1000, timestamp=20),
    ]

    lots, observations = build_lots(
        buys=frame(buys, BUY_COLUMNS), sells=frame(sells, SELL_COLUMNS)
    )

    assert [(lot.wallet, lot.resolved_ts, lot.condition_id) for lot in lots] == [
        ("a", 1000, "c1"),
        ("a", 1000, "c2"),
        ("b", 2000, "c2"),
    ]
    assert [(sell.wallet, sell.resolved_ts, sell.condition_id) for sell in observations] == [
        ("b", 1000, "c3"),
        ("a", 2000, "c2"),
    ]
    # Shares are cost / price, never cost alone.
    assert observations[1].shares == pytest.approx(6.0 / 0.6)


def test_invalid_rows_are_dropped_not_guessed() -> None:
    buys = [
        buy_row(),  # valid
        buy_row(settlement_known=False),
        buy_row(resolved_ts=None),
        buy_row(exec_price=0.0),
        buy_row(exec_price=1.0),
        buy_row(cost_usd=0.0),
        buy_row(token_settlement=0.5),
        buy_row(exec_price=float("nan")),
        buy_row(cost_usd=float("inf")),
        buy_row(token_settlement=None),
    ]
    sells = [
        sell_row(),
        sell_row(settlement_known=False),
        sell_row(resolved_ts=None),
        sell_row(exec_price=1.5),
        sell_row(cost_usd=0.0),
        sell_row(token_settlement=0.25),
    ]

    lots, observations = build_lots(
        buys=frame(buys, BUY_COLUMNS), sells=frame(sells, SELL_COLUMNS)
    )

    assert len(lots) == 1
    assert len(observations) == 1


def test_holding_uses_first_strictly_later_sell_only() -> None:
    buys = [
        buy_row(wallet="w", token_id=1, condition_id="c1", timestamp=100, resolved_ts=1000),
        buy_row(wallet="w", token_id=2, condition_id="c1", timestamp=100, resolved_ts=1000),
        buy_row(wallet="w", token_id=3, condition_id="c1", timestamp=200, resolved_ts=1000),
    ]
    sells = [
        # Same-second sell is not an exit (strict >).
        sell_row(wallet="w", condition_id="c1", token_id=1, timestamp=100),
        # First strictly later sell of the same token wins.
        sell_row(wallet="w", condition_id="c1", token_id=1, timestamp=150, exec_price=0.5),
        sell_row(wallet="w", condition_id="c1", token_id=1, timestamp=180, exec_price=0.7),
        # A sell before the buy is never used.
        sell_row(wallet="w", condition_id="c1", token_id=1, timestamp=50),
        sell_row(wallet="w", condition_id="c1", token_id=2, timestamp=130),
    ]

    lots, _ = build_lots(
        buys=frame(buys, BUY_COLUMNS), sells=frame(sells, SELL_COLUMNS)
    )

    holding = {lot.token_id: lot.holding_seconds for lot in lots}
    assert holding[1] == 50
    assert holding[2] == 30
    # Token 3 has no same-token sell.  Token 1's sell in the same condition
    # does not time it, so the lot stays None, never a resolution-derived proxy.
    assert holding[3] is None


def test_token_less_sell_in_condition_never_defines_holding() -> None:
    # A sell with no token_id, and a sell of the complement token, both come
    # from the same condition.  Neither may time the lot bought on token 1.
    buys = [buy_row(wallet="w", token_id=1, condition_id="c1", timestamp=100, resolved_ts=1000)]
    sells = [
        sell_row(wallet="w", condition_id="c1", token_id=None, timestamp=120),
        sell_row(wallet="w", condition_id="c1", token_id=2, timestamp=140),
    ]

    lots, _ = build_lots(
        buys=frame(buys, BUY_COLUMNS), sells=frame(sells, SELL_COLUMNS)
    )

    assert lots[0].holding_seconds is None
    assert ExpandingWalletLedger(lots=lots, sells=[]).history(
        "w", 1_000
    ).avg_holding_seconds is None


def test_unsold_lot_holding_is_none_not_resolution_derived() -> None:
    early = buy_row(timestamp=100, resolved_ts=1_000)
    late = buy_row(timestamp=100, resolved_ts=999_999)

    early_lots, _ = build_lots(
        buys=frame([early], BUY_COLUMNS), sells=frame([], SELL_COLUMNS)
    )
    late_lots, _ = build_lots(
        buys=frame([late], BUY_COLUMNS), sells=frame([], SELL_COLUMNS)
    )

    assert early_lots[0].holding_seconds is None
    assert late_lots[0].holding_seconds is None
    # A different (future) resolution cannot change any history metric value.
    assert early_lots[0].cost_usd == late_lots[0].cost_usd
    assert early_lots[0].price == late_lots[0].price
    assert early_lots[0].outcome == late_lots[0].outcome
    assert early_lots[0].holding_seconds == late_lots[0].holding_seconds
    # An unsold lot contributes no holding to the wallet average either.
    assert ExpandingWalletLedger(lots=late_lots, sells=[]).history(
        "w", 999_999
    ).avg_holding_seconds is None


def test_avg_holding_is_mean_first_sell_holding_over_sold_lots_only() -> None:
    buys = [
        buy_row(wallet="w", token_id=1, condition_id="c1", timestamp=100),
        buy_row(wallet="w", token_id=2, condition_id="c1", timestamp=200),
    ]
    sells = [sell_row(wallet="w", condition_id="c1", timestamp=150)]
    lots, _ = build_lots(
        buys=frame(buys, BUY_COLUMNS), sells=frame(sells, SELL_COLUMNS)
    )
    history = ExpandingWalletLedger(lots=lots, sells=[]).history("w", 2_000)

    assert history.settled_lots == 2
    # Only the lot sold at 150 has a holding (50 s); the other stays None and
    # is not counted in the mean.
    assert history.avg_holding_seconds == pytest.approx(50.0)


def test_negative_cost_sell_row_is_a_usable_sell_observation() -> None:
    # The tape records a SELL as a negative cash flow: -98.18 USD at 0.70 is
    # 140.257 shares, not a dropped row.
    buys = [buy_row(timestamp=100, exec_price=0.50, resolved_ts=1_000)]
    sells = [
        sell_row(
            timestamp=150, exec_price=0.70, cost_usd=-98.18, resolved_ts=1_000
        )
    ]

    lots, observations = build_lots(
        buys=frame(buys, BUY_COLUMNS), sells=frame(sells, SELL_COLUMNS)
    )

    assert len(observations) == 1
    assert observations[0].shares == pytest.approx(98.18 / 0.70)
    history = ExpandingWalletLedger(lots=lots, sells=observations).history("w", 1_000)
    assert history.sell_count == 1
    assert history.sell_edge_per_share == pytest.approx(0.70 - 1.0)
    assert history.avg_holding_seconds == pytest.approx(50.0)


def test_holding_never_uses_a_sell_after_the_lot_resolution() -> None:
    buy = buy_row(timestamp=80, resolved_ts=100)

    leaked, _ = build_lots(
        buys=frame([buy], BUY_COLUMNS),
        sells=frame([sell_row(timestamp=150, resolved_ts=1_000)], SELL_COLUMNS),
    )
    observed, _ = build_lots(
        buys=frame([buy], BUY_COLUMNS),
        sells=frame([sell_row(timestamp=90, resolved_ts=1_000)], SELL_COLUMNS),
    )

    # A sell printed after the lot resolved says nothing about a holding that
    # ended at resolution, and resolved_ts is never substituted for it.
    assert leaked[0].holding_seconds is None
    assert observed[0].holding_seconds == 10
    assert ExpandingWalletLedger(lots=leaked, sells=[]).history(
        "w", 10_000
    ).avg_holding_seconds is None


def test_holding_does_not_use_a_sell_after_resolution_only() -> None:
    # A "sell" whose trade timestamp is later than the buy is an exit even when
    # its own resolution timestamp is much later: only the trade timestamp gates
    # the holding proxy, never the sell's future label.
    buys = [buy_row(timestamp=100, resolved_ts=1000)]
    sells = [sell_row(timestamp=140, resolved_ts=99999)]

    lots, _ = build_lots(
        buys=frame(buys, BUY_COLUMNS), sells=frame(sells, SELL_COLUMNS)
    )

    assert lots[0].holding_seconds == 40


def test_strict_cutoff_includes_equal_and_excludes_next_second() -> None:
    wallet = "w"
    lots = [
        WalletLot(wallet, 100, 10.0, 0.5, 1.0, "epl", "c1", 1, 60),
        WalletLot(wallet, 101, 10.0, 0.5, 0.0, "epl", "c1", 2, 60),
    ]
    ledger_ = ExpandingWalletLedger(lots=lots, sells=[])

    at_100 = ledger_.history(wallet, 100)
    at_101 = ledger_.history(wallet, 101)

    assert at_100.settled_lots == 1
    assert at_100.settlement_roi == pytest.approx(1.0)
    assert at_101.settled_lots == 2
    assert at_101.settlement_roi == pytest.approx(0.0)


def test_future_lot_cannot_change_history_at_t() -> None:
    wallet = "w"
    past = [WalletLot(wallet, 100, 10.0, 0.5, 1.0, "epl", "c1", 1, 60)]
    future = WalletLot(wallet, 200, 10.0, 0.9, 0.0, "epl", "c2", 2, 60)

    baseline = ExpandingWalletLedger(lots=past, sells=[]).history(wallet, 150)
    mutated_future = WalletLot(
        wallet, 200, 999.0, 0.01, 1.0, "epl", "c2", 2, 1
    )
    after = ExpandingWalletLedger(lots=[*past, mutated_future], sells=[]).history(
        wallet, 150
    )

    assert baseline == after
    assert after.settled_lots == 1
    assert after.settlement_roi == pytest.approx(1.0)


def test_expanding_window_grows_with_as_of() -> None:
    wallet = "w"
    lots = [
        WalletLot(wallet, 100, 10.0, 0.5, 1.0, "epl", "c1", 1, 60),
        WalletLot(wallet, 300, 10.0, 0.8, 0.0, "epl", "c2", 2, 60),
        WalletLot(wallet, 500, 10.0, 0.25, 1.0, "epl", "c3", 3, 60),
    ]
    ledger_ = ExpandingWalletLedger(lots=lots, sells=[])

    counts = [ledger_.history(wallet, ts).settled_lots for ts in (99, 100, 300, 499, 500)]
    assert counts == [0, 1, 2, 2, 3]


def test_window_seconds_is_a_trailing_window_with_strict_lower_bound() -> None:
    wallet = "w"
    lots = [
        WalletLot(wallet, 100, 10.0, 0.5, 1.0, "epl", "c1", 1, 60),
        WalletLot(wallet, 200, 10.0, 0.5, 0.0, "epl", "c2", 2, 60),
        WalletLot(wallet, 300, 10.0, 0.5, 1.0, "epl", "c3", 3, 60),
    ]
    ledger_ = ExpandingWalletLedger(
        lots=lots, sells=[], spec=HistorySpec(window_seconds=100)
    )

    # Boundary lot at as_of - window is excluded (strictly greater).
    at_boundary = ledger_.history(wallet, 300)
    assert at_boundary.settled_lots == 1
    assert at_boundary.settlement_roi == pytest.approx(1.0)

    wider = ExpandingWalletLedger(
        lots=lots, sells=[], spec=HistorySpec(window_seconds=150)
    )
    assert wider.history(wallet, 300).settled_lots == 2
    assert wider.history(wallet, 300).settlement_roi == pytest.approx(0.0)


def test_hand_computed_roi_shrunk_roi_brier_and_calibration() -> None:
    wallet = "w"
    lots = [
        WalletLot(wallet, 100, 10.0, 0.25, 1.0, "epl", "c1", 1, 60),
        WalletLot(wallet, 200, 10.0, 0.80, 0.0, "epl", "c2", 2, 120),
    ]
    history = ExpandingWalletLedger(lots=lots, sells=[]).history(wallet, 200)

    assert history.settled_lots == 2
    assert history.settlement_roi == pytest.approx(1.0)
    assert history.settlement_roi_shrunk == pytest.approx(2.0 / 22.0)
    assert history.brier == pytest.approx((0.75**2 + 0.8**2) / 2.0)
    # |0.25-1| and |0.8-0|, equally weighted.
    assert history.calibration_error == pytest.approx((0.75 + 0.8) / 2.0)
    assert history.avg_holding_seconds == pytest.approx(90.0)


def test_none_is_not_zero_for_an_empty_history() -> None:
    history = ExpandingWalletLedger(lots=[], sells=[]).history("missing", 10)

    assert history.settled_lots == 0
    assert history.settlement_roi is None
    assert history.settlement_roi_shrunk is None
    assert history.brier is None
    assert history.calibration_error is None
    assert history.avg_holding_seconds is None
    assert history.sell_count == 0
    assert history.sell_edge_per_share is None
    assert history.insufficient_history is True


def test_insufficient_flag_tracks_min_settled_lots() -> None:
    wallet = "w"
    lots = [
        WalletLot(wallet, ts, 10.0, 0.5, 1.0, "epl", f"c{ts}", ts, 60)
        for ts in range(1, 4)
    ]
    spec = HistorySpec(min_settled_lots=3)
    ledger_ = ExpandingWalletLedger(lots=lots, sells=[], spec=spec)

    assert ledger_.history(wallet, 2).insufficient_history is True
    assert ledger_.history(wallet, 3).insufficient_history is False


def test_sell_edge_is_gated_and_share_weighted() -> None:
    wallet = "w"
    sells = [
        WalletSell(wallet, 100, 10.0, 0.6, 1.0, "c1"),  # 10 * (0.6 - 1) = -4
        WalletSell(wallet, 150, 20.0, 0.5, 0.0, "c2"),  # 20 * (0.5 - 0) = +10
        WalletSell(wallet, 300, 100.0, 0.9, 0.0, "c3"),  # future, excluded at 150
    ]
    ledger_ = ExpandingWalletLedger(lots=[], sells=sells)

    at_150 = ledger_.history(wallet, 150)
    assert at_150.sell_count == 2
    assert at_150.sell_edge_per_share == pytest.approx((-4.0 + 10.0) / 30.0)

    at_300 = ledger_.history(wallet, 300)
    assert at_300.sell_count == 3
    expected = (-4.0 + 10.0 + 90.0) / 130.0
    assert at_300.sell_edge_per_share == pytest.approx(expected)

    assert ledger_.history(wallet, 50).sell_count == 0
    assert ledger_.history(wallet, 50).sell_edge_per_share is None


def test_sell_edge_does_not_change_settlement_roi() -> None:
    wallet = "w"
    lots = [WalletLot(wallet, 100, 10.0, 0.5, 1.0, "epl", "c1", 1, 50)]
    sells = [WalletSell(wallet, 100, 10.0, 0.6, 1.0, "c1")]
    ledger_ = ExpandingWalletLedger(lots=lots, sells=sells)

    history = ledger_.history(wallet, 100)
    assert history.settlement_roi == pytest.approx(1.0)
    assert history.sell_edge_per_share == pytest.approx(-0.4)


def test_unknown_wallet_has_empty_history_even_beside_known_wallets() -> None:
    lots = [WalletLot("known", 100, 10.0, 0.5, 1.0, "epl", "c1", 1, 60)]
    ledger_ = ExpandingWalletLedger(lots=lots, sells=[])

    unknown = ledger_.history("unknown", 10_000)
    assert unknown == ledger_.history("also-unknown", 10_000)
    assert unknown.settled_lots == 0
    assert unknown.insufficient_history is True


def test_repeated_queries_are_deterministic() -> None:
    wallet = "w"
    lots = [
        WalletLot(wallet, ts, 10.0 + ts, 0.3 + (ts % 5) / 10.0, float(ts % 2), "epl", f"c{ts}", ts, ts)
        for ts in range(1, 10)
    ]
    ledger_ = ExpandingWalletLedger(lots=lots, sells=[])

    first = ledger_.history(wallet, 7)
    second = ledger_.history(wallet, 7)
    assert first == second
    assert math.isfinite(first.brier or 0.0)


def test_sells_frame_without_token_id_column_is_refused() -> None:
    # A sell with no token_id COLUMN cannot define a holding; accepting it
    # would silently make every holding None.  Refused, not read as null.
    buys = [buy_row(wallet="w", token_id=1, condition_id="c1", timestamp=100, resolved_ts=1000)]
    columns = {k: v for k, v in SELL_SCHEMA.items() if k != "token_id"}
    sells = [
        {k: v for k, v in sell_row(wallet="w", condition_id="c1", timestamp=150).items() if k != "token_id"}
    ]
    no_token_frame = pl.DataFrame(sells, schema=columns)

    with pytest.raises(ValueError, match="'token_id' column"):
        build_lots(buys=frame(buys, BUY_COLUMNS), sells=no_token_frame)


def test_empty_sells_frame_without_token_id_column_is_refused() -> None:
    buys = [buy_row(wallet="w", token_id=1, condition_id="c1", timestamp=100, resolved_ts=1000)]
    columns = {k: v for k, v in SELL_SCHEMA.items() if k != "token_id"}

    with pytest.raises(ValueError, match="'token_id' column"):
        build_lots(
            buys=frame(buys, BUY_COLUMNS),
            sells=pl.DataFrame(schema=columns),
        )


def test_sell_rows_without_token_id_key_are_refused() -> None:
    buys = [buy_row(wallet="w", token_id=1, condition_id="c1", timestamp=100, resolved_ts=1000)]
    rows = [
        {k: v for k, v in sell_row(wallet="w", condition_id="c1", timestamp=150).items() if k != "token_id"}
    ]

    with pytest.raises(ValueError, match="'token_id' key"):
        build_lots(buys=frame(buys, BUY_COLUMNS), sells=rows)


def test_null_token_id_values_in_existing_column_still_mean_token_less() -> None:
    # The column is present; a null value keeps its meaning: the sell never
    # times the lot, and the holding stays None rather than an error.
    buys = [buy_row(wallet="w", token_id=1, condition_id="c1", timestamp=100, resolved_ts=1000)]
    sells = [sell_row(wallet="w", condition_id="c1", token_id=None, timestamp=150)]

    lots, observations = build_lots(
        buys=frame(buys, BUY_COLUMNS), sells=frame(sells, SELL_COLUMNS)
    )

    assert lots[0].holding_seconds is None
    assert len(observations) == 1


def test_buys_frame_without_token_id_column_is_refused() -> None:
    # A buy with no token_id COLUMN would be dropped row by row and silently
    # vanish; refused up front, naming the buys frame.
    buys = [buy_row(wallet="w", token_id=1, condition_id="c1", timestamp=100, resolved_ts=1000)]
    columns = {k: v for k, v in BUY_SCHEMA.items() if k != "token_id"}
    no_token_frame = pl.DataFrame(
        [{k: v for k, v in row.items() if k != "token_id"} for row in buys],
        schema=columns,
    )

    with pytest.raises(ValueError, match="buys frame has no 'token_id' column"):
        build_lots(buys=no_token_frame, sells=frame([], SELL_COLUMNS))


def test_buy_rows_without_token_id_key_are_refused() -> None:
    rows = [
        {k: v for k, v in buy_row(wallet="w", token_id=1, condition_id="c1", timestamp=100, resolved_ts=1000).items() if k != "token_id"}
    ]

    with pytest.raises(ValueError, match="buys rows have no 'token_id' key"):
        build_lots(buys=rows, sells=frame([], SELL_COLUMNS))


def test_sell_rows_list_without_token_id_key_are_refused_with_buys_intact() -> None:
    buys = [buy_row(wallet="w", token_id=1, condition_id="c1", timestamp=100, resolved_ts=1000)]
    rows = [
        {k: v for k, v in sell_row(wallet="w", condition_id="c1", timestamp=150).items() if k != "token_id"}
    ]

    with pytest.raises(ValueError, match="sells rows have no 'token_id' key"):
        build_lots(buys=frame(buys, BUY_COLUMNS), sells=rows)


def test_build_lots_empty_sequences_return_empty_results() -> None:
    lots, sells = build_lots(buys=[], sells=[])

    assert lots == []
    assert sells == []


def test_pandas_buys_frame_yields_one_lot_per_row() -> None:
    # A pandas DataFrame is converted row by row; it must not be iterated by
    # column name (which would silently yield zero lots).
    pd = pytest.importorskip("pandas")
    buys = pd.DataFrame([buy_row(wallet="w", token_id=1, condition_id="c1", timestamp=100, resolved_ts=1000)])
    sells = pd.DataFrame([sell_row(wallet="w", condition_id="c1", token_id=1, timestamp=150)], columns=SELL_COLUMNS)

    lots, observations = build_lots(buys=buys, sells=sells)

    assert len(lots) == 1
    assert lots[0].wallet == "w"
    assert lots[0].holding_seconds == 50
    assert len(observations) == 1


def test_pandas_empty_frames_yield_no_lots() -> None:
    pd = pytest.importorskip("pandas")
    lots, sells = build_lots(
        buys=pd.DataFrame(columns=BUY_COLUMNS),
        sells=pd.DataFrame(columns=SELL_COLUMNS),
    )

    assert lots == []
    assert sells == []


@pytest.mark.parametrize("bad", [42, "buys", object()])
def test_unsupported_frame_type_raises_value_error(bad: object) -> None:
    # Anything that is not a Polars/pandas frame or a row sequence is refused,
    # never read as an empty result.
    with pytest.raises(ValueError, match="unsupported frame type"):
        build_lots(buys=bad, sells=[])


def test_generator_rows_are_refused_as_unsupported() -> None:
    rows = (buy_row(wallet="w", token_id=1, condition_id="c1", timestamp=100, resolved_ts=1000) for _ in range(1))
    with pytest.raises(ValueError, match="unsupported frame type"):
        build_lots(buys=rows, sells=[])
