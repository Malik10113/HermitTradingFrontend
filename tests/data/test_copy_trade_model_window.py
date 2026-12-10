"""Tests for :meth:`PrintIndex.window_before` and the tape exit resolver.

Synthetic in-memory fixtures only: no ``var/``, no network.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import polars as pl

from backend.data.copy_trade.model import PrintIndex, SellIndex, _resolve_exit

TOKEN_A = 11
TOKEN_B = 22
WALLET = "0xwallet"


def _index() -> tuple[pl.DataFrame, PrintIndex]:
    frame = pl.DataFrame(
        {
            "token_id": [TOKEN_A, TOKEN_A, TOKEN_A, TOKEN_A, TOKEN_B, TOKEN_B],
            "timestamp": [100, 200, 300, 400, 150, 350],
            "exec_price": [0.10, 0.20, 0.30, 0.40, 0.50, 0.60],
            "cost_usd": [1.0, 2.0, 3.0, 4.0, 5.0, 6.0],
        }
    )
    return frame, PrintIndex(frame)


def test_since_inclusive_until_exclusive() -> None:
    _, index = _index()

    times, prices, notionals = index.window_before(
        TOKEN_A, since_ts=200, until_ts=400
    )

    # 200 is included, 400 is excluded.
    assert times.tolist() == [200, 300]
    assert prices.tolist() == [0.20, 0.30]
    assert notionals.tolist() == [2.0, 3.0]


def test_other_token_never_returned() -> None:
    _, index = _index()

    times, _, _ = index.window_before(TOKEN_A, since_ts=0, until_ts=1_000)
    assert times.tolist() == [100, 200, 300, 400]

    times_b, prices_b, notionals_b = index.window_before(
        TOKEN_B, since_ts=0, until_ts=1_000
    )
    assert times_b.tolist() == [150, 350]
    assert prices_b.tolist() == [0.50, 0.60]
    assert notionals_b.tolist() == [5.0, 6.0]


def test_unknown_token_returns_empty_arrays() -> None:
    _, index = _index()

    times, prices, notionals = index.window_before(999, since_ts=0, until_ts=1_000)

    assert times.size == 0
    assert prices.size == 0
    assert notionals.size == 0


def test_matches_boolean_mask_over_source_frame() -> None:
    frame, index = _index()
    since_ts, until_ts = 150, 301

    masked = (
        frame.filter(
            (pl.col("token_id") == TOKEN_A)
            & (pl.col("timestamp") >= since_ts)
            & (pl.col("timestamp") < until_ts)
        )
        .sort(["token_id", "timestamp", "exec_price", "cost_usd"])
    )

    times, prices, notionals = index.window_before(
        TOKEN_A, since_ts=since_ts, until_ts=until_ts
    )

    assert times.tolist() == masked["timestamp"].to_list()
    assert prices.tolist() == masked["exec_price"].to_list()
    assert notionals.tolist() == masked["cost_usd"].to_list()


def test_does_not_mutate_remaining_and_repeats_identically() -> None:
    _, index = _index()
    before = index.remaining.copy()

    first = index.window_before(TOKEN_A, since_ts=0, until_ts=1_000)
    second = index.window_before(TOKEN_A, since_ts=0, until_ts=1_000)

    assert np.array_equal(index.remaining, before)
    for left, right in zip(first, second):
        assert np.array_equal(left, right)
    assert np.array_equal(index.times, PrintIndex(_index()[0]).times)
    assert np.array_equal(index.prices, PrintIndex(_index()[0]).prices)
    assert np.array_equal(index.notionals, PrintIndex(_index()[0]).notionals)
    assert index._slices == PrintIndex(_index()[0])._slices


def test_empty_window_returns_empty_arrays() -> None:
    _, index = _index()

    times, prices, notionals = index.window_before(
        TOKEN_A, since_ts=500, until_ts=600
    )

    assert times.size == 0
    assert prices.size == 0
    assert notionals.size == 0


def _sells(*prints: tuple[int, float, float]) -> SellIndex:
    return SellIndex(
        pl.DataFrame(
            {
                "wallet": [WALLET] * len(prints),
                "token_id": [TOKEN_A] * len(prints),
                "timestamp": [ts for ts, _price, _cost in prints],
                "exec_price": [price for _ts, price, _cost in prints],
                "cost_usd": [cost for _ts, _price, cost in prints],
            }
        )
    )


def _prints(*prints: tuple[int, float, float]) -> PrintIndex:
    return PrintIndex(
        pl.DataFrame(
            {
                "token_id": [TOKEN_A] * len(prints),
                "timestamp": [ts for ts, _price, _cost in prints],
                "exec_price": [price for _ts, price, _cost in prints],
                "cost_usd": [cost for _ts, _price, cost in prints],
            }
        )
    )


def _row(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "wallet": WALLET,
        "token_id": TOKEN_A,
        "window_end": 1_000,
        "resolved_ts": None,
        "token_settlement": 0.0,
        "settlement_known": True,
    }
    row.update(overrides)
    return row


def test_tape_sell_at_resolution_is_not_an_exit() -> None:
    row = _row(window_end=500, resolved_ts=300)

    result = _resolve_exit(
        row,
        shares=2.0,
        entry_fill_ts=100,
        sells=_sells((300, 0.5, 10.0)),
        prints=_prints((350, 0.5, 10.0)),
        delay=0,
    )

    assert result[1] == "settlement"
    assert result[0] == 300
    assert result[4] == 2.0
    assert result[5] is False


def test_tape_sell_after_resolution_is_not_an_exit() -> None:
    row = _row(window_end=500, resolved_ts=300)

    result = _resolve_exit(
        row,
        shares=2.0,
        entry_fill_ts=100,
        sells=_sells((301, 0.5, 10.0)),
        prints=_prints((350, 0.5, 10.0)),
        delay=0,
    )

    assert result[1] == "settlement"
    assert result[0] == 300
    assert result[4] == 2.0
    assert result[5] is False


def test_tape_fill_past_the_window_is_rejected() -> None:
    row = _row(window_end=1_000, resolved_ts=300)

    result = _resolve_exit(
        row,
        shares=1.0,
        entry_fill_ts=100,
        sells=_sells((200, 0.5, 10.0)),
        # The cheapest path only completes the order at 350, after resolution.
        prints=_prints((250, 0.5, 0.05), (350, 0.5, 10.0)),
        delay=0,
    )

    assert result[1] == "settlement"
    assert result[0] == 300
    assert result[4] == 1.0
    assert result[5] is True


def test_tape_fill_at_the_resolution_second_is_rejected() -> None:
    # The resolution second is not tradeable, so a fill whose final print lands
    # exactly on it is a missed exit, never a sell stamped at settlement.
    row = _row(window_end=1_000, resolved_ts=300)

    result = _resolve_exit(
        row,
        shares=1.0,
        entry_fill_ts=100,
        sells=_sells((200, 0.5, 10.0)),
        prints=_prints((250, 0.5, 0.05), (300, 0.5, 10.0)),
        delay=0,
    )

    assert result[1] == "settlement"
    assert result[0] == 300
    assert result[4] == 1.0
    assert result[5] is True


def test_tape_missing_resolution_keeps_window_semantics() -> None:
    row = _row(window_end=1_000, resolved_ts=None)

    result = _resolve_exit(
        row,
        shares=2.0,
        entry_fill_ts=100,
        sells=_sells((250, 0.5, 10.0)),
        prints=_prints((260, 0.5, 10.0)),
        delay=0,
    )

    assert result[1] == "sell"
    assert result[0] == 260
    assert result[3] == 260
    assert result[4] == 2.0
    assert result[5] is False

    # Without a resolution stamp a fill that lands past ``window_end`` keeps its
    # historical behaviour: it is still recognised as a sell.
    late = _resolve_exit(
        row,
        shares=2.0,
        entry_fill_ts=100,
        sells=_sells((250, 0.5, 10.0)),
        prints=_prints((1_500, 0.5, 10.0)),
        delay=0,
    )
    assert late[1] == "sell"
    assert late[0] == 1_500


def test_tape_fill_at_window_end_is_kept_when_resolution_is_later() -> None:
    # ``window_end`` is inclusive for a print: a fill whose final print lands
    # exactly on it is inside the evaluation window, even when the market
    # resolves much later.  Only the resolution stamp is exclusive.
    row = _row(window_end=1_000, resolved_ts=5_000)

    result = _resolve_exit(
        row,
        shares=1.0,
        entry_fill_ts=100,
        sells=_sells((200, 0.5, 10.0)),
        prints=_prints((1_000, 0.5, 10.0)),
        delay=0,
    )

    assert result[1] == "sell"
    assert result[0] == 1_000
    assert result[3] == 1_000
    assert result[4] == 1.0
    assert result[5] is False


def test_tape_fill_after_window_end_with_a_resolution_stamp_is_rejected() -> None:
    # The mirror case: one second past ``window_end`` is outside the window, so
    # the position is held to settlement and the miss is recorded.
    row = _row(window_end=1_000, resolved_ts=5_000)

    result = _resolve_exit(
        row,
        shares=1.0,
        entry_fill_ts=100,
        sells=_sells((200, 0.5, 10.0)),
        prints=_prints((1_001, 0.5, 10.0)),
        delay=0,
    )

    assert result[1] == "settlement"
    assert result[0] == 5_000
    assert result[4] == 1.0
    assert result[5] is True


def test_rejected_exit_walk_restores_liquidity() -> None:
    # Dyadic notionals and prices keep every subtraction and addition exact.
    index = _prints((250, 0.5, 0.25), (350, 0.5, 8.0))
    before = index.remaining.copy()
    consumed: list[tuple[int, float]] = []

    walked = index.walk_shares(
        TOKEN_A,
        start_ts=100,
        shares=1.0,
        signal_ts=200,
        consumed=consumed,
    )

    assert walked is not None
    assert not np.array_equal(index.remaining, before)
    assert consumed == [(0, 0.25), (1, 0.25)]

    index.restore(consumed)

    assert np.array_equal(index.remaining, before)


def test_rejected_exit_walk_through_resolver_restores_liquidity() -> None:
    # The sell walk completes at 350, after resolution at 300, so the fill is
    # rejected: the prints it consumed must be handed back to the pool.
    row = _row(window_end=1_000, resolved_ts=300)
    prints = _prints((250, 0.5, 0.25), (350, 0.5, 8.0))
    before = prints.remaining.copy()

    result = _resolve_exit(
        row,
        shares=1.0,
        entry_fill_ts=100,
        sells=_sells((200, 0.5, 10.0)),
        prints=prints,
        delay=0,
    )

    assert result[1] == "settlement"
    assert result[5] is True
    assert np.array_equal(prints.remaining, before)
