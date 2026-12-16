"""Tests for ``book.bid_queue_asof`` (v3 maker queue position, L0 order-book layer).

Synthetic data only: ``synthetic.write_inputs`` writes a book store with one c_home YES token.
Snapshots used here (c_home YES, token1; best level is last in the store):

* K1-120   bids 0.47x100, 0.48x50, 0.49x5    asks 0.53x100, 0.52x10, 0.51x4   (best ask 0.51)
* K1+1190  bids 0.52x100, 0.54x20            asks 0.60x200, 0.58x8, 0.57x5    (best ask 0.57)
* K1+1300  bids 0.68x50, 0.69x10             asks 0.73x100, 0.72x10           (best ask 0.72)

Hand-computed values are noted inline.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import polars as pl
import pytest

from backend import config
from backend.data.copy_trade.edge import book
from backend.data.copy_trade.edge import contracts as C
from tests.data.fixtures.edge import synthetic
from tests.data.fixtures.edge.synthetic import K1

TOKEN_MAP = pl.DataFrame(
    {
        "token_key": ["c_home:YES"],
        "book_token_id": ["tok_c_home_yes"],
        "book_side": ["token1"],
    }
)
BOOK_SNAP_MS = (K1 + 1190) * 1000
PRE_SNAP_MS = (K1 - 120) * 1000


def _q(qrows: list[int], keys: list[str], ts: list[int], prices: list[float]) -> pl.DataFrame:
    return pl.DataFrame(
        {"qrow": qrows, "token_key": keys, "ts_s": ts, "price": prices},
        schema={"qrow": pl.Int64, "token_key": pl.Utf8, "ts_s": pl.Int64, "price": pl.Float64},
    )


def _one(frame: pl.DataFrame) -> dict:
    assert frame.height == 1
    return frame.row(0, named=True)


@pytest.fixture
def store(tmp_path, monkeypatch) -> Path:
    paths = synthetic.write_inputs(tmp_path / "base")
    monkeypatch.setattr(config, "BOOKS_DIR", paths["books_dir"])
    return paths["books_dir"]


def _store_with(tmp_path: Path, monkeypatch, extra: list[dict]) -> Path:
    """Copy of the fixture store with extra snapshot rows appended (same columns)."""

    base = synthetic.orderbooks()
    template = base.row(0, named=True)
    rows = []
    for spec in extra:
        row = dict(template)
        row.update(spec)
        rows.append(row)
    frame = pl.concat([base, pl.DataFrame(rows, schema=base.schema)], how="vertical")
    root = tmp_path / "store" / "orderbooks_compact" / "year_month=2026-02" / "league=epl"
    root.mkdir(parents=True, exist_ok=True)
    frame.write_parquet(root / "data_0.parquet")
    monkeypatch.setattr(config, "BOOKS_DIR", tmp_path / "store" / "orderbooks_compact")
    return tmp_path / "store" / "orderbooks_compact"


def _snap(ts_s: int, bids, asks) -> dict:
    def lv(levels):
        return json.dumps([{"price": str(p), "size": str(s)} for p, s in levels])

    return {
        "timestamp_ms": ts_s * 1000,
        "indexed_at_ms": ts_s * 1000 + 5,
        "book_hash": f"hx{ts_s}",
        "bids": lv(bids),
        "asks": lv(asks),
        "best_bid": bids[-1][0] if bids else None,
        "best_ask": asks[-1][0] if asks else None,
        "bid_depth": sum(s for _, s in bids),
        "ask_depth": sum(s for _, s in asks),
        "n_bid_levels": len(bids),
        "n_ask_levels": len(asks),
    }


def _queue(ts: int, price: float, *, store: Path, max_age_s: int | None = None) -> dict:
    kwargs = {} if max_age_s is None else {"max_age_s": max_age_s}
    out = book.bid_queue_asof(
        _q([0], ["c_home:YES"], [ts], [price]), token_map=TOKEN_MAP, books_dir=store, **kwargs
    )
    return _one(out)


# ---------------------------------------------------------------------------
# Output shape and input validation
# ---------------------------------------------------------------------------


def test_empty_queries_give_empty_frame_with_schema(store):
    empty = _q([], [], [], [])
    out = book.bid_queue_asof(empty, token_map=TOKEN_MAP, books_dir=store)
    assert out.height == 0
    assert out.columns == list(C.MAKER_BOOK_SCHEMA)
    assert out.dtypes == list(C.MAKER_BOOK_SCHEMA.values())


def test_missing_columns_raise_naming_them(store):
    bad = pl.DataFrame({"qrow": [0], "token_key": ["c_home:YES"], "ts_s": [K1 + 1195]})
    with pytest.raises(ValueError, match="price"):
        book.bid_queue_asof(bad, token_map=TOKEN_MAP, books_dir=store)


def test_duplicate_qrow_rejected(store):
    dup = _q([1, 1], ["c_home:YES", "c_home:YES"], [K1 + 1195, K1 + 1195], [0.52, 0.52])
    with pytest.raises(ValueError, match="qrow"):
        book.bid_queue_asof(dup, token_map=TOKEN_MAP, books_dir=store)


def test_output_schema_and_book_fields_hand_computed(store):
    out = book.bid_queue_asof(_q([0], ["c_home:YES"], [K1 + 1195], [0.52]), token_map=TOKEN_MAP, books_dir=store)
    assert out.columns == list(C.MAKER_BOOK_SCHEMA)
    r = _one(out)
    assert r["qrow"] == 0
    assert r["book_ts_ms"] == BOOK_SNAP_MS
    assert r["book_age_s"] == pytest.approx(5.0)
    assert r["best_bid"] == pytest.approx(0.54)  # bids best-last in the store
    assert r["best_ask"] == pytest.approx(0.57)  # asks best-last in the store


# ---------------------------------------------------------------------------
# Queue position at the query price
# ---------------------------------------------------------------------------


def test_exact_level_hit_returns_displayed_size(store):
    # bid 0.52 x100 sits in the snapshot; 0.52 < best ask 0.57
    r = _queue(K1 + 1195, 0.52, store=store)
    assert r["queue_ahead_shares"] == pytest.approx(100.0)


def test_exact_level_hit_tolerates_float_noise(store):
    r = _queue(K1 + 1195, 0.52 + 1e-12, store=store)
    assert r["queue_ahead_shares"] == pytest.approx(100.0)


def test_absent_level_below_best_ask_is_zero(store):
    # no bid at 0.53 and 0.53 < 0.57: nothing displayed ahead
    r = _queue(K1 + 1195, 0.53, store=store)
    assert r["queue_ahead_shares"] == 0.0
    assert r["best_ask"] == pytest.approx(0.57)


def test_no_asks_absent_level_is_zero_and_present_level_is_size(tmp_path, monkeypatch):
    store = _store_with(tmp_path, monkeypatch, [_snap(K1 + 1200, [(0.52, 40.0)], [])])
    hit = _queue(K1 + 1205, 0.52, store=store)
    miss = _queue(K1 + 1205, 0.50, store=store)
    assert hit["best_ask"] is None
    assert hit["queue_ahead_shares"] == pytest.approx(40.0)
    assert miss["queue_ahead_shares"] == 0.0


def test_duplicate_price_levels_summed_and_invalid_levels_dropped(tmp_path, monkeypatch):
    # bids 0.52 x100 and 0.52 x5 (one displayed level total 105); 0.51 x0 is invalid and dropped
    snap = _snap(K1 + 1200, [(0.51, 0.0), (0.52, 100.0), (0.52, 5.0)], [(0.57, 5.0)])
    store = _store_with(tmp_path, monkeypatch, [snap])
    r = _queue(K1 + 1205, 0.52, store=store)
    assert r["book_ts_ms"] == (K1 + 1200) * 1000
    assert r["queue_ahead_shares"] == pytest.approx(105.0)


# ---------------------------------------------------------------------------
# Marketable and unusable snapshots
# ---------------------------------------------------------------------------


def test_marketable_price_at_best_ask_is_null(store):
    r = _queue(K1 + 1195, 0.57, store=store)
    assert r["queue_ahead_shares"] is None
    # book fields still come from the snapshot; the caller classifies the marketable query
    assert r["best_ask"] == pytest.approx(0.57)
    assert r["book_ts_ms"] == BOOK_SNAP_MS


def test_marketable_price_above_best_ask_is_null(store):
    assert _queue(K1 + 1195, 0.60, store=store)["queue_ahead_shares"] is None


def test_stale_snapshot_is_null_and_keeps_diagnostics(store):
    # snapshot K1-120 is 1309 s old at K1+1189; with the 60 s staleness bound it is unusable
    r = _queue(K1 + 1189, 0.48, store=store, max_age_s=C.BOOK_STALENESS_S)
    assert r["queue_ahead_shares"] is None
    assert r["best_bid"] is None and r["best_ask"] is None
    assert r["book_ts_ms"] == PRE_SNAP_MS
    assert r["book_age_s"] == pytest.approx(1309.0)


def test_quiet_book_within_default_max_age_is_usable(store):
    # same snapshot, default max_age_s = BOOK_QUIET_MAX_S (6 h): usable, best ask 0.51, level 0.48 x50
    r = _queue(K1 + 1189, 0.48, store=store)
    assert r["queue_ahead_shares"] == pytest.approx(50.0)
    assert r["best_ask"] == pytest.approx(0.51)
    assert r["book_age_s"] == pytest.approx(1309.0)


def test_future_snapshot_is_ignored(store):
    # K1+1300 (future to the query) has bid 0.68 x50 and asks from 0.72; if it were read, 0.68 would
    # be a resting bid below 0.72 and the answer would be 50.0.  The 1190 snapshot is used instead:
    # 0.68 >= its best ask 0.57, so the query is marketable -> null.
    r = _queue(K1 + 1195, 0.68, store=store)
    assert r["book_ts_ms"] == BOOK_SNAP_MS
    assert r["best_ask"] == pytest.approx(0.57)
    assert r["queue_ahead_shares"] is None


def test_unmapped_token_is_null(store):
    out = book.bid_queue_asof(_q([4], ["c_home:NO"], [K1 + 1195], [0.52]), token_map=TOKEN_MAP, books_dir=store)
    r = _one(out)
    assert r["qrow"] == 4
    assert r["book_ts_ms"] is None and r["book_age_s"] is None
    assert r["best_bid"] is None and r["best_ask"] is None
    assert r["queue_ahead_shares"] is None


def test_no_snapshot_is_null(store):
    ts = int(datetime(2026, 1, 1, 0, 0, 10, tzinfo=timezone.utc).timestamp())
    r = _queue(ts, 0.52, store=store)
    assert r["book_ts_ms"] is None and r["queue_ahead_shares"] is None


def test_outside_coverage_needs_no_store(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "BOOKS_DIR", tmp_path / "does-not-exist")
    k2_nov = int(datetime(2025, 11, 15, 20, 0, tzinfo=timezone.utc).timestamp())
    r = _one(book.bid_queue_asof(_q([0], ["c_home:YES"], [k2_nov], [0.52]), token_map=TOKEN_MAP))
    assert r["book_ts_ms"] is None and r["queue_ahead_shares"] is None


# ---------------------------------------------------------------------------
# Ordering
# ---------------------------------------------------------------------------


def test_qrow_order_is_preserved(store):
    queries = _q(
        [7, 3, 5],
        ["c_home:YES", "c_home:NO", "c_home:YES"],
        [K1 + 1195, K1 + 1195, K1 + 1189],
        [0.52, 0.52, 0.48],
    )
    out = book.bid_queue_asof(queries, token_map=TOKEN_MAP, books_dir=store)
    assert out["qrow"].to_list() == [7, 3, 5]
    assert out["queue_ahead_shares"].to_list() == [
        pytest.approx(100.0),  # 7: exact hit in the 1190 snapshot
        None,  # 3: unmapped token
        pytest.approx(50.0),  # 5: quiet book at K1-120, level 0.48 x50
    ]
