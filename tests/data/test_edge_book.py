"""Tests for the L0 order-book layer (``backend/data/copy_trade/edge/book.py``).

Synthetic data only: ``synthetic.write_inputs(tmp_path)`` writes a book store with
one c_home YES token.  Extra snapshots needed by a test are appended to a copy of
that store under ``tmp_path``.  Hand-computed numbers are noted inline.
"""

from __future__ import annotations

import json
import random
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
BOOK_SNAP_MS = (K1 + 1190) * 1000  # fixture snapshot: asks 0.57x5, 0.58x8, 0.60x200


def _q(keys: list[str], ts: list[int]) -> pl.DataFrame:
    return pl.DataFrame({"token_key": keys, "ts_s": ts}, schema={"token_key": pl.Utf8, "ts_s": pl.Int64})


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


def _snap(ts_s: int, bids, asks, *, indexed_ms: int | None = None, book_hash: str | None = None) -> dict:
    def lv(levels):
        return json.dumps([{"price": str(p), "size": str(s)} for p, s in levels])

    return {
        "timestamp_ms": ts_s * 1000,
        "indexed_at_ms": indexed_ms if indexed_ms is not None else ts_s * 1000 + 5,
        "book_hash": book_hash or f"hx{ts_s}",
        "bids": lv(bids),
        "asks": lv(asks),
        "best_bid": bids[-1][0] if bids else None,
        "best_ask": asks[-1][0] if asks else None,
        "bid_depth": sum(s for _, s in bids),
        "ask_depth": sum(s for _, s in asks),
        "n_bid_levels": len(bids),
        "n_ask_levels": len(asks),
    }


# ---------------------------------------------------------------------------
# Depth walk (pure)
# ---------------------------------------------------------------------------


def test_walk_small_stake_hand_computed():
    asks = [(0.57, 5.0), (0.58, 8.0), (0.60, 200.0)]  # best first
    out = book.walk_asks(asks, 10.0)
    # 0.57*5 = 2.85, 0.58*8 = 4.64, remaining 2.51 at 0.60 -> 2.51/0.60 shares
    shares = 5.0 + 8.0 + (10.0 - 2.85 - 4.64) / 0.60
    assert out["levels_used"] == 3
    assert out["filled_usd"] == pytest.approx(10.0, rel=1e-12)
    assert out["filled_shares"] == pytest.approx(shares, rel=1e-12)
    assert out["vwap"] == pytest.approx(10.0 / shares, rel=1e-12)


def test_walk_partial_fill_when_depth_exhausted():
    asks = [(0.57, 5.0), (0.58, 8.0), (0.60, 200.0)]
    out = book.walk_asks(asks, 1000.0)
    total_usd = 0.57 * 5 + 0.58 * 8 + 0.60 * 200  # 127.49 available
    assert out["filled_usd"] == pytest.approx(total_usd, rel=1e-12)
    assert out["filled_shares"] == pytest.approx(213.0, rel=1e-12)
    assert out["levels_used"] == 3
    assert out["vwap"] == pytest.approx(total_usd / 213.0, rel=1e-12)


def test_walk_caps_at_book_max_levels():
    asks = [(0.50, 1.0)] * 12  # twelve levels of $0.50 each
    out = book.walk_asks(asks, 100.0)
    assert out["levels_used"] == C.BOOK_MAX_LEVELS
    assert out["filled_usd"] == pytest.approx(5.0, rel=1e-12)
    assert out["vwap"] == pytest.approx(0.50, rel=1e-12)


def test_walk_nothing_to_fill_gives_null_vwap():
    assert book.walk_asks([], 10.0)["vwap"] is None


# ---------------------------------------------------------------------------
# Quotes
# ---------------------------------------------------------------------------


def test_quotes_best_level_is_last_and_depth_hand_computed(store):
    out = book.quotes_asof(_q(["c_home:YES"], [K1 + 1195]), token_map=TOKEN_MAP, books_dir=store)
    assert out.columns == list(C.BOOK_QUOTE_SCHEMA)
    r = _one(out)
    # bids stored ascending (0.52x100, 0.54x20): best bid is 0.54
    assert r["best_bid"] == pytest.approx(0.54)
    # asks stored descending (0.60x200, 0.58x8, 0.57x5): best ask is 0.57
    assert r["best_ask"] == pytest.approx(0.57)
    assert r["mid"] == pytest.approx(0.555)
    assert r["spread"] == pytest.approx(0.03)
    assert r["bid_depth_usd"] == pytest.approx(0.54 * 20 + 0.52 * 100)  # 62.8
    assert r["ask_depth_usd"] == pytest.approx(0.57 * 5 + 0.58 * 8 + 0.60 * 200)  # 127.49
    assert r["book_ts_ms"] == BOOK_SNAP_MS
    assert r["book_age_s"] == pytest.approx(5.0)
    assert r["tick_size"] == pytest.approx(0.01)
    assert r["book_null_reason"] is None


def test_quotes_stale_reports_age_and_nulls_values(store):
    out = book.quotes_asof(_q(["c_home:YES"], [K1 + 1189]), token_map=TOKEN_MAP, books_dir=store)
    r = _one(out)
    assert r["book_null_reason"] == "stale"
    assert r["book_ts_ms"] == (K1 - 120) * 1000
    assert r["book_age_s"] == pytest.approx(1309.0)
    assert r["best_bid"] is None and r["best_ask"] is None and r["mid"] is None
    assert r["bid_depth_usd"] is None and r["ask_depth_usd"] is None


def test_quotes_age_boundary_sixty_seconds(store):
    fresh = _one(book.quotes_asof(_q(["c_home:YES"], [K1 + 1360]), token_map=TOKEN_MAP, books_dir=store))
    stale = _one(book.quotes_asof(_q(["c_home:YES"], [K1 + 1361]), token_map=TOKEN_MAP, books_dir=store))
    # snapshot K1+1300 is the last one: age 60 is fresh, age 61 is stale
    assert fresh["book_null_reason"] is None and fresh["best_ask"] is not None
    assert stale["book_null_reason"] == "stale"


def test_quotes_strict_uses_strictly_earlier_snapshot(store):
    at_ts = _one(book.quotes_asof(_q(["c_home:YES"], [K1 + 1190]), token_map=TOKEN_MAP, books_dir=store))
    strict = _one(
        book.quotes_asof(_q(["c_home:YES"], [K1 + 1190]), token_map=TOKEN_MAP, books_dir=store, strict=True)
    )
    assert at_ts["book_ts_ms"] == BOOK_SNAP_MS and at_ts["book_age_s"] == pytest.approx(0.0)
    assert strict["book_ts_ms"] == (K1 - 120) * 1000
    assert strict["book_null_reason"] == "stale"


def test_quotes_far_after_last_snapshot_is_stale(store):
    r = _one(book.quotes_asof(_q(["c_home:YES"], [K1 + 1400]), token_map=TOKEN_MAP, books_dir=store))
    assert r["book_null_reason"] == "stale"
    assert r["book_ts_ms"] == (K1 + 1300) * 1000
    assert r["book_age_s"] == pytest.approx(100.0)


def test_outside_coverage_needs_no_store(tmp_path, monkeypatch):
    # 2025-11 is before BOOK_COVERAGE; the store path does not even exist.
    monkeypatch.setattr(config, "BOOKS_DIR", tmp_path / "does-not-exist")
    k2_nov = int(datetime(2025, 11, 15, 20, 0, tzinfo=timezone.utc).timestamp())
    r = _one(book.quotes_asof(_q(["c_home:YES"], [k2_nov]), token_map=TOKEN_MAP))
    assert r["book_null_reason"] == "outside_coverage"
    assert r["book_ts_ms"] is None and r["book_age_s"] is None and r["best_ask"] is None
    f = _one(book.fills_asof(_q(["c_home:YES"], [k2_nov]), token_map=TOKEN_MAP))
    assert f["book_null_reason"] == "outside_coverage" and f["vwap_ask"] is None


def test_first_coverage_second_without_snapshot_is_no_snapshot(store):
    ts = int(datetime(2026, 1, 1, 0, 0, 10, tzinfo=timezone.utc).timestamp())
    r = _one(book.quotes_asof(_q(["c_home:YES"], [ts]), token_map=TOKEN_MAP, books_dir=store))
    assert r["book_null_reason"] == "no_snapshot"
    assert r["book_ts_ms"] is None and r["book_age_s"] is None


def test_unmapped_token_is_reported(store):
    r = _one(book.quotes_asof(_q(["c_home:NO"], [K1 + 1195]), token_map=TOKEN_MAP, books_dir=store))
    assert r["book_null_reason"] == "unmapped_token"


def test_missing_store_fails_clearly(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "BOOKS_DIR", tmp_path / "absent")
    with pytest.raises(FileNotFoundError, match="orderbooks_compact"):
        book.quotes_asof(_q(["c_home:YES"], [K1 + 1195]), token_map=TOKEN_MAP)


def test_never_reads_snapshot_after_query_property(store):
    rng = random.Random(C.SEED)
    ts = [K1 - 3600 + rng.randrange(0, 7200) for _ in range(400)]
    queries = _q(["c_home:YES"] * len(ts), ts)
    for strict in (False, True):
        out = book.quotes_asof(queries, token_map=TOKEN_MAP, books_dir=store, strict=strict)
        for row in out.iter_rows(named=True):
            if row["book_ts_ms"] is None:
                continue
            limit = row["ts_s"] * 1000
            assert row["book_ts_ms"] <= limit
            if strict:
                assert row["book_ts_ms"] < limit
            assert row["book_age_s"] == pytest.approx((limit - row["book_ts_ms"]) / 1000.0)


def test_duplicate_snapshot_higher_indexed_at_wins(tmp_path, monkeypatch):
    dup = _snap(K1 + 1190, [(0.52, 100.0)], [(0.66, 5.0)], indexed_ms=(K1 + 1190) * 1000 + 9, book_hash="a")
    store = _store_with(tmp_path, monkeypatch, [dup])
    r = _one(book.quotes_asof(_q(["c_home:YES"], [K1 + 1195]), token_map=TOKEN_MAP, books_dir=store))
    assert r["best_ask"] == pytest.approx(0.66)  # indexed 9 ms beats 5 ms, despite a smaller hash


def test_duplicate_equal_indexed_at_higher_book_hash_wins(tmp_path, monkeypatch):
    dup = _snap(K1 + 1190, [(0.52, 100.0)], [(0.61, 5.0)], indexed_ms=(K1 + 1190) * 1000 + 5, book_hash="hzzz")
    store = _store_with(tmp_path, monkeypatch, [dup])
    r = _one(book.quotes_asof(_q(["c_home:YES"], [K1 + 1195]), token_map=TOKEN_MAP, books_dir=store))
    assert r["best_ask"] == pytest.approx(0.61)  # 'hzzz' > 'h1770...'


def test_empty_side_and_invalid_levels(tmp_path, monkeypatch):
    empty_asks = _snap(K1 + 1000, [(0.40, 10.0)], [])
    messy = _snap(
        K1 + 1100,
        [(0.30, 4.0), (0.45, 0.0), (1.0, 3.0)],  # size 0 and price 1.0 dropped
        [(0.80, 10.0), (0.0, 5.0), (0.70, 2.0)],  # price 0 dropped
    )
    store = _store_with(tmp_path, monkeypatch, [empty_asks, messy])

    q = _q(["c_home:YES", "c_home:YES"], [K1 + 1010, K1 + 1105])
    quotes = book.quotes_asof(q, token_map=TOKEN_MAP, books_dir=store)
    empty, cleaned = quotes.row(0, named=True), quotes.row(1, named=True)
    assert empty["book_null_reason"] == "empty_side"
    assert empty["best_bid"] == pytest.approx(0.40)
    assert empty["best_ask"] is None and empty["mid"] is None and empty["ask_depth_usd"] is None
    assert cleaned["book_null_reason"] is None
    assert cleaned["best_bid"] == pytest.approx(0.30)
    assert cleaned["best_ask"] == pytest.approx(0.70)
    assert cleaned["bid_depth_usd"] == pytest.approx(1.2)
    assert cleaned["ask_depth_usd"] == pytest.approx(0.70 * 2 + 0.80 * 10)  # 9.4

    fills = book.fills_asof(q, token_map=TOKEN_MAP, stake_usd=10.0, books_dir=store)
    assert fills.row(0, named=True)["book_null_reason"] == "empty_side"
    assert fills.row(0, named=True)["vwap_ask"] is None
    # cleaned asks total 0.70x2 + 0.80x10 = 9.40 USD < 10 USD stake: partial fill
    f = fills.row(1, named=True)
    assert f["filled_usd"] == pytest.approx(9.4, rel=1e-12)
    assert f["filled_shares"] == pytest.approx(12.0, rel=1e-12)
    assert f["vwap_ask"] == pytest.approx(9.4 / 12.0, rel=1e-12)
    assert f["fill_frac"] == pytest.approx(0.94, rel=1e-12)
    assert f["levels_used"] == 2


# ---------------------------------------------------------------------------
# Fills
# ---------------------------------------------------------------------------


def test_fills_hand_computed_stake_ten(store):
    out = book.fills_asof(_q(["c_home:YES"], [K1 + 1195]), token_map=TOKEN_MAP, books_dir=store)
    assert out.columns == list(C.BOOK_FILL_SCHEMA)
    r = _one(out)
    shares = 5.0 + 8.0 + (10.0 - 2.85 - 4.64) / 0.60
    assert r["filled_usd"] == pytest.approx(10.0)
    assert r["filled_shares"] == pytest.approx(shares)
    assert r["vwap_ask"] == pytest.approx(10.0 / shares)
    assert r["fill_frac"] == pytest.approx(1.0)
    assert r["levels_used"] == 3
    assert r["book_age_s"] == pytest.approx(5.0)
    assert r["book_null_reason"] is None


def test_fills_partial_fill_for_large_stake(store):
    r = _one(book.fills_asof(_q(["c_home:YES"], [K1 + 1195]), token_map=TOKEN_MAP, stake_usd=1000.0, books_dir=store))
    assert r["filled_usd"] == pytest.approx(127.49)
    assert r["fill_frac"] == pytest.approx(0.12749)
    assert r["filled_shares"] == pytest.approx(213.0)
    assert r["vwap_ask"] == pytest.approx(127.49 / 213.0)


def test_fills_stale_snapshot_nulls_values(store):
    r = _one(book.fills_asof(_q(["c_home:YES"], [K1 + 1189]), token_map=TOKEN_MAP, books_dir=store))
    assert r["book_null_reason"] == "stale"
    assert r["book_age_s"] == pytest.approx(1309.0)
    assert r["vwap_ask"] is None and r["filled_usd"] is None and r["fill_frac"] is None


def test_fills_rejects_non_positive_stake(store):
    with pytest.raises(ValueError):
        book.fills_asof(_q(["c_home:YES"], [K1 + 1195]), token_map=TOKEN_MAP, stake_usd=0.0, books_dir=store)


# ---------------------------------------------------------------------------
# Token mapping
# ---------------------------------------------------------------------------


def _markets(tmp_path: Path, monkeypatch) -> Path:
    path = tmp_path / "markets.parquet"
    pl.DataFrame(
        {
            "condition_id": ["c_home", "c_away", "c_amb", "c_amb"],
            "token1": ["tok_c_home_yes", "tok_c_away_yes", "tok_amb_1", "tok_amb_9"],
            "token2": ["tok_c_home_no", "tok_c_away_no", "tok_amb_2", "tok_amb_8"],
        }
    ).write_parquet(path)
    monkeypatch.setattr(config, "MARKETS", path)
    return path


def test_map_tokens_verified_yes_token1_no_token2(tmp_path, monkeypatch):
    _markets(tmp_path, monkeypatch)
    # Store with one snapshot per c_home side: token1 (YES) and token2 (NO).
    template = synthetic.orderbooks().row(0, named=True)
    schema = synthetic.orderbooks().schema
    rows = [
        {**template, "token_id": "tok_c_home_yes", "condition_id": "c_home", "side": "token1"},
        {**template, "token_id": "tok_c_home_no", "condition_id": "c_home", "side": "token2"},
    ]
    store = tmp_path / "store" / "orderbooks_compact"
    part = store / "year_month=2026-02" / "league=epl"
    part.mkdir(parents=True)
    pl.DataFrame(rows, schema=schema).write_parquet(part / "data_0.parquet")

    keys = pl.DataFrame(
        {"token_key": ["c_home:YES", "c_home:NO", "c_away:YES", "c_draw:YES", "c_amb:YES", "bad"]}
    )
    out = book.map_tokens(keys, books_dir=store)
    got = {r["token_key"]: (r["book_token_id"], r["book_side"]) for r in out.iter_rows(named=True)}
    # YES -> token1, NO -> token2; c_away's token is not in the store, c_draw has no
    # markets row, c_amb has two different token pairs (ambiguous), 'bad' is malformed.
    assert got == {
        "c_home:YES": ("tok_c_home_yes", "token1"),
        "c_home:NO": ("tok_c_home_no", "token2"),
    }
    assert out.columns == ["token_key", "book_token_id", "book_side"]


def test_map_tokens_matches_fixture_intent_for_c_home_yes(store, tmp_path, monkeypatch):
    _markets(tmp_path, monkeypatch)
    out = book.map_tokens(pl.DataFrame({"token_key": ["c_home:YES", "c_home:NO"]}))
    fixture = synthetic.book_token_map()
    expected = fixture.filter((pl.col("condition_id") == "c_home") & (pl.col("token_symbol") == "YES"))
    row = _one(out)
    assert row["token_key"] == "c_home:YES"
    assert row["book_token_id"] == expected["book_token_id"][0]
    assert row["book_side"] == expected["book_side"][0]


def test_map_tokens_empty_when_nothing_in_store(tmp_path, monkeypatch):
    _markets(tmp_path, monkeypatch)
    monkeypatch.setattr(config, "BOOKS_DIR", tmp_path / "empty-store")
    (tmp_path / "empty-store").mkdir()
    out = book.map_tokens(pl.DataFrame({"token_key": ["c_home:YES"]}), books_dir=tmp_path / "empty-store")
    assert out.height == 0
    assert out.columns == ["token_key", "book_token_id", "book_side"]
