"""Unit tests for the microstructure imbalance module.

Inline fixtures only: no parquet, no sibling repository, no real tape.  Every
expected number is hand-computed from the fixture below.
"""

from __future__ import annotations

import math

import polars as pl
import pytest

from backend.data.microstructure.imbalance import (
    DEFAULT_BUCKET_S,
    attach_imbalance,
    flow_imbalance,
    imbalance_quantiles,
    reconcile_price_bands,
)

# Bucket boundaries at 3600 s: ts 100 is bucket 0, ts 4000 is bucket 1,
# ts 7600 is bucket 2.
BUCKET_0 = 100
BUCKET_1 = 4_000
BUCKET_2 = 7_600


def _events(rows: list[dict]) -> pl.DataFrame:
    """Event frame shaped like ``tape.py`` role events (34-column subset)."""
    return pl.DataFrame(
        rows,
        schema={
            "role": pl.Utf8,
            "condition_id": pl.Utf8,
            "timestamp": pl.Int64,
            "token_symbol": pl.Utf8,
            "side": pl.Utf8,
            "price_yes": pl.Float64,
            "usd_amount": pl.Float64,
            "cost_usd": pl.Float64,
            "exec_price": pl.Float64,
        },
    )


def _role_rows(
    condition_id: str,
    ts: int,
    token: str,
    price_yes: float,
    usd: float,
    taker_side: str,
) -> list[dict]:
    """One fill exploded into its two role rows, per ``tape.py:249-306``.

    ``cost_usd`` is ``+usd`` for the buyer and ``-usd`` for the seller;
    ``exec_price`` is in the traded token's price space.
    """
    exec_price = price_yes if token == "YES" else 1.0 - price_yes
    maker_side = "SELL" if taker_side == "BUY" else "BUY"
    return [
        {
            "role": "taker",
            "condition_id": condition_id,
            "timestamp": ts,
            "token_symbol": token,
            "side": taker_side,
            "price_yes": price_yes,
            "usd_amount": usd,
            "cost_usd": usd if taker_side == "BUY" else -usd,
            "exec_price": exec_price,
        },
        {
            "role": "maker",
            "condition_id": condition_id,
            "timestamp": ts,
            "token_symbol": token,
            "side": maker_side,
            "price_yes": price_yes,
            "usd_amount": usd,
            "cost_usd": usd if maker_side == "BUY" else -usd,
            "exec_price": exec_price,
        },
    ]


def _fill(condition_id: str, ts: int, token: str, price_yes: float, usd: float, side: str):
    return _role_rows(condition_id, ts, token, price_yes, usd, side)


def _row(
    condition_id: str,
    ts: int,
    token: str,
    side: str,
    usd: float,
    price_yes: float = 0.5,
    role: str = "taker",
) -> dict:
    """A single event row (one wallet side of a fill)."""
    return {
        "role": role,
        "condition_id": condition_id,
        "timestamp": ts,
        "token_symbol": token,
        "side": side,
        "price_yes": price_yes,
        "usd_amount": usd,
        "cost_usd": usd if side == "BUY" else -usd,
        "exec_price": price_yes if token == "YES" else 1.0 - price_yes,
    }


def test_default_bucket_is_one_hour() -> None:
    assert DEFAULT_BUCKET_S == 3600


def test_flow_imbalance_hand_computed() -> None:
    # Bucket 0: YES buy 300 (taker), NO buy 100 (taker), NO buy 200 (maker) ->
    # v_yes = 300, v_no = 300, I = 0.0, n_buy_fills = 3.
    # Bucket 1: YES buy 400 -> v_yes = 400, v_no = 0, I = 1.0, n = 1.
    rows = [
        *_fill("c1", BUCKET_0, "YES", 0.40, 300.0, "BUY"),
        *_fill("c1", BUCKET_0 + 10, "NO", 0.40, 100.0, "BUY"),
        *_fill("c1", BUCKET_0 + 20, "NO", 0.40, 200.0, "SELL"),
        *_fill("c1", BUCKET_1, "YES", 0.55, 400.0, "BUY"),
    ]
    out = flow_imbalance(_events(rows))

    assert out.columns == [
        "condition_id",
        "bucket_index",
        "v_yes_buy_usd",
        "v_no_buy_usd",
        "imbalance",
        "n_buy_fills",
    ]
    assert out["bucket_index"].to_list() == [0, 1]
    assert out["v_yes_buy_usd"].to_list() == [300.0, 400.0]
    assert out["v_no_buy_usd"].to_list() == [300.0, 0.0]
    assert out["imbalance"].to_list() == [0.0, 1.0]
    # One buy row per fill: the maker+seller row of each fill adds nothing.
    assert out["n_buy_fills"].to_list() == [3, 1]


def test_sells_contribute_no_buy_volume() -> None:
    # Selling rows only: classification is by signed cost, not by row counting.
    rows = [
        _row("c1", BUCKET_0, "YES", "SELL", 250.0, 0.60),
        _row("c1", BUCKET_0 + 30, "NO", "SELL", 250.0, 0.60),
    ]
    out = flow_imbalance(_events(rows))

    assert out.height == 1
    assert out["v_yes_buy_usd"].to_list() == [0.0]
    assert out["v_no_buy_usd"].to_list() == [0.0]
    assert out["n_buy_fills"].to_list() == [0]
    # Zero buy volume is "no measurement", never a balanced 0.0 reading.
    assert out["imbalance"].to_list() == [None]


def test_sell_only_bucket_leaves_imbalance_null() -> None:
    rows = [
        _row("c1", BUCKET_0, "YES", "BUY", 100.0, 0.50),
        _row("c1", BUCKET_1 + 50, "YES", "SELL", 90.0, 0.50),
    ]
    out = flow_imbalance(_events(rows))

    assert out["bucket_index"].to_list() == [0, 1]
    assert out["imbalance"].to_list() == [1.0, None]


def test_flow_imbalance_respects_custom_bucket_width() -> None:
    events = _events(
        [
            _row("c1", 0, "YES", "BUY", 10.0),
            _row("c1", 59, "NO", "BUY", 30.0),
            _row("c1", 60, "NO", "BUY", 30.0),
        ]
    )
    out = flow_imbalance(events, bucket_s=60)
    assert out["bucket_index"].to_list() == [0, 1]
    assert out["v_yes_buy_usd"].to_list() == [10.0, 0.0]
    assert out["v_no_buy_usd"].to_list() == [30.0, 30.0]
    assert out["imbalance"].to_list() == [-0.5, -1.0]


def test_flow_imbalance_empty_frame_keeps_schema() -> None:
    out = flow_imbalance(_events([]))
    assert out.height == 0
    assert out.columns == [
        "condition_id",
        "bucket_index",
        "v_yes_buy_usd",
        "v_no_buy_usd",
        "imbalance",
        "n_buy_fills",
    ]


def test_attach_imbalance_lag_zero_and_one() -> None:
    # Three fills -> six event rows (taker + maker each).
    rows = [
        *_fill("c1", BUCKET_0, "YES", 0.40, 100.0, "BUY"),
        *_fill("c1", BUCKET_0 + 100, "NO", 0.40, 100.0, "BUY"),
        *_fill("c1", BUCKET_1 + 5, "YES", 0.40, 300.0, "BUY"),
    ]
    events = _events(rows)
    imbalance = flow_imbalance(events)

    # Bucket 0: v_yes = v_no = 100 -> I = 0.0; bucket 1: I = 1.0.
    same = attach_imbalance(events, imbalance)
    assert same.columns == [
        *events.columns,
        "v_yes_buy_usd",
        "v_no_buy_usd",
        "imbalance",
        "n_buy_fills",
    ]
    assert same["imbalance"].to_list() == [0.0, 0.0, 0.0, 0.0, 1.0, 1.0]
    assert same["v_yes_buy_usd"].to_list() == [100.0, 100.0, 100.0, 100.0, 300.0, 300.0]
    assert same["n_buy_fills"].to_list() == [2, 2, 2, 2, 1, 1]

    lagged = attach_imbalance(events, imbalance, lag_buckets=1)
    # Bucket 0 has no previous bucket -> null; bucket 1 sees bucket 0 (I = 0.0).
    assert lagged["imbalance"].to_list() == [None, None, None, None, 0.0, 0.0]
    assert lagged["v_yes_buy_usd"].to_list() == [None, None, None, None, 100.0, 100.0]


def test_attach_imbalance_missing_bucket_stays_null() -> None:
    events = _events([*_fill("c1", BUCKET_0, "YES", 0.40, 100.0, "BUY")])
    imbalance = flow_imbalance(events)

    # A later fill in a bucket the imbalance frame never saw.
    other = _events([*_fill("c1", BUCKET_2, "YES", 0.40, 100.0, "BUY")])
    joined = attach_imbalance(other, imbalance)
    assert joined["imbalance"].to_list() == [None, None]
    assert joined["n_buy_fills"].to_list() == [None, None]


def test_price_band_reconciliation_hand_computed() -> None:
    # Fills (price_yes, notional, taker buy):
    #   0.31 / 100  -> inside A, outside B
    #   0.40 / 200  -> inside A and B
    #   0.65 / 100  -> inside A and B (inclusive upper edge)
    #   0.80 / 100  -> outside both
    # Total notional 500.
    rows = [
        *_fill("c1", BUCKET_0, "YES", 0.31, 100.0, "BUY"),
        *_fill("c1", BUCKET_0 + 1, "NO", 0.40, 200.0, "BUY"),
        *_fill("c1", BUCKET_0 + 2, "YES", 0.65, 100.0, "BUY"),
        *_fill("c1", BUCKET_0 + 3, "NO", 0.80, 100.0, "BUY"),
    ]
    out = reconcile_price_bands(_events(rows))

    assert out.columns == [
        "band_definition",
        "band_low",
        "band_high",
        "price_band",
        "notional_usd",
        "n_fills",
        "notional_share",
    ]
    by_key = {
        (row["band_definition"], row["price_band"]): row
        for row in out.iter_rows(named=True)
    }

    # A = 0.30-0.65: in-band 400/500 = 0.8 over 3 fills; out 100/500 = 0.2.
    a_in = by_key[("0.30-0.65", "in_band")]
    a_out = by_key[("0.30-0.65", "out_of_band")]
    assert (a_in["notional_usd"], a_in["n_fills"]) == (400.0, 3)
    assert math.isclose(a_in["notional_share"], 0.8)
    assert (a_out["notional_usd"], a_out["n_fills"]) == (100.0, 1)
    assert math.isclose(a_out["notional_share"], 0.2)

    # B = 0.35-0.65: in-band 300/500 = 0.6 over 2 fills; out 200/500 = 0.4.
    b_in = by_key[("0.35-0.65", "in_band")]
    b_out = by_key[("0.35-0.65", "out_of_band")]
    assert (b_in["notional_usd"], b_in["n_fills"]) == (300.0, 2)
    assert math.isclose(b_in["notional_share"], 0.6)
    assert (b_out["notional_usd"], b_out["n_fills"]) == (200.0, 2)
    assert math.isclose(b_out["notional_share"], 0.4)

    # Only the 0.31 fill distinguishes the definitions: 100/500 = 0.2 of volume.
    shared = by_key[("0.35-0.65", "in_band")]["notional_usd"]
    assert a_in["notional_usd"] - shared == 100.0
    assert set(by_key) == {
        ("0.30-0.65", "in_band"),
        ("0.30-0.65", "out_of_band"),
        ("0.35-0.65", "in_band"),
        ("0.35-0.65", "out_of_band"),
    }


def test_price_band_counts_each_fill_once_across_roles() -> None:
    # Two fills, each with a taker and a maker row: 4 event rows, 2 fills.
    rows = [
        *_fill("c1", BUCKET_0, "YES", 0.40, 100.0, "BUY"),
        *_fill("c1", BUCKET_0 + 1, "NO", 0.40, 100.0, "SELL"),
    ]
    out = reconcile_price_bands(_events(rows))
    a_in = out.filter(
        (pl.col("band_definition") == "0.30-0.65") & (pl.col("price_band") == "in_band")
    )
    assert a_in["n_fills"].to_list() == [2]
    assert a_in["notional_usd"].to_list() == [200.0]


def test_price_band_no_notional_gives_null_share() -> None:
    out = reconcile_price_bands(_events([]))
    # Both definitions still report their two bands; nothing is invented.
    assert out.height == 4
    assert set(out["price_band"].to_list()) == {"in_band", "out_of_band"}
    assert out["notional_usd"].to_list() == [0.0, 0.0, 0.0, 0.0]
    assert out["n_fills"].to_list() == [0, 0, 0, 0]
    assert out["notional_share"].to_list() == [None, None, None, None]


def test_imbalance_quantiles_hand_computed() -> None:
    # Five ordered values: -0.9, -0.1, 0.2, 0.35, 0.8 (plus a null row that
    # must be excluded).  Linear interpolation at position q * (n - 1), n = 5:
    #   q=0.1 -> 0.4  -> -0.9 + 0.4 * 0.8  = -0.58
    #   q=0.5 -> 2.0  -> 0.2
    #   q=0.9 -> 3.6  -> 0.35 + 0.6 * 0.45 = 0.62
    imbalance = pl.DataFrame(
        {"imbalance": [-0.9, -0.1, 0.2, 0.35, 0.8, None]},
        schema={"imbalance": pl.Float64},
    )
    got = imbalance_quantiles(imbalance, q=(0.1, 0.5, 0.9))

    assert list(got) == ["q0.1", "q0.5", "q0.9"]
    assert math.isclose(got["q0.1"], -0.58, abs_tol=1e-12)
    assert math.isclose(got["q0.5"], 0.2, abs_tol=1e-12)
    assert math.isclose(got["q0.9"], 0.62, abs_tol=1e-12)


def test_imbalance_quantiles_default_and_empty() -> None:
    frame = pl.DataFrame(
        {"imbalance": [-0.5, -0.25, 0.0, 0.25, 0.5]}, schema={"imbalance": pl.Float64}
    )
    got = imbalance_quantiles(frame)
    assert list(got) == ["q0.25", "q0.5", "q0.75"]
    assert math.isclose(got["q0.25"], -0.25)
    assert math.isclose(got["q0.5"], 0.0)
    assert math.isclose(got["q0.75"], 0.25)

    empty = pl.DataFrame({"imbalance": [None, None]}, schema={"imbalance": pl.Float64})
    assert imbalance_quantiles(empty) == {}


def test_invalid_arguments_are_rejected() -> None:
    events = _events([*_fill("c1", BUCKET_0, "YES", 0.4, 10.0, "BUY")])
    imbalance = flow_imbalance(events)
    with pytest.raises(ValueError):
        flow_imbalance(events, bucket_s=0)
    with pytest.raises(ValueError):
        attach_imbalance(events, imbalance, lag_buckets=-1)
    with pytest.raises(ValueError):
        reconcile_price_bands(events, edges_a=(0.65, 0.30))
    with pytest.raises(ValueError):
        imbalance_quantiles(imbalance, q=(1.5,))
    with pytest.raises(ValueError):
        flow_imbalance(pl.DataFrame({"condition_id": ["c1"]}))


def test_naive_timestamp_is_rejected() -> None:
    from datetime import datetime

    naive = pl.DataFrame(
        {
            "condition_id": ["c1"],
            "timestamp_utc": [datetime(2026, 1, 1, 12, 0, 0)],
            "token_symbol": ["YES"],
            "side": ["BUY"],
            "usd_amount": [10.0],
        }
    )
    with pytest.raises(ValueError):
        flow_imbalance(naive)
