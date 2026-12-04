"""Tests for :meth:`PrintIndex.window_before`.

Synthetic in-memory fixtures only: no ``var/``, no network.
"""

from __future__ import annotations

import numpy as np
import polars as pl

from backend.data.copy_trade.model import PrintIndex

TOKEN_A = 11
TOKEN_B = 22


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
