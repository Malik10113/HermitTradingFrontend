"""Quiet-book rule wired into the production readers (edge v2, owner 2026-12-15).

A snapshot older than ``C.FRESH_BOOK_S`` is still the live book while no taker print on the token
happened after it (``book.book_state_expr``, cap ``C.BOOK_QUIET_MAX_S``).  These tests drive the
*default* production paths of each consumer over a synthetic compact book store written under
``tmp_path`` (``config.BOOKS_DIR`` and ``config.MARKETS`` are monkeypatched).  No network, no
sibling repository, no var/.

Snapshot: 10 minutes before ``T0``, one level each side, mid 0.50.  "Quiet" = no taker print after
the snapshot; "stale" = one taker print between the snapshot and the query.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import polars as pl
import pytest

from backend import config
from backend.data.copy_trade.edge import book as B
from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge import fixed_instant as FI
from backend.data.copy_trade.edge import market_picture as MP
from backend.data.copy_trade.edge import pipeline as P
from backend.data.copy_trade.edge import response as R
from backend.data.copy_trade.edge import run_r6 as R6
from backend.data.copy_trade.edge import spine as S

T0 = int(datetime(2026, 1, 15, 12, 0, tzinfo=timezone.utc).timestamp())  # 2026-01, inside coverage
SNAP_TS = T0 - 600  # ten minutes old at T0
MATCH = "M1"
CONDITION = "c_home"
TOKEN_KEY = "c_home:YES"
TOKEN_ID = "tok_c_home_yes"
MID = 0.50
BID, ASK = 0.49, 0.51
DEEP = 1_000_000.0  # shares: the full stake is walked, so a full fill is never partial
STALE_PRINT_TS = T0 - 300  # after the snapshot, before the query
STALE_PRICE = 0.42


# ---------------------------------------------------------------------------
# synthetic store and frames
# ---------------------------------------------------------------------------


def _levels(levels: list[tuple[float, float]]) -> str:
    return json.dumps([{"price": str(p), "size": str(s)} for p, s in levels])


def _snapshot_row(ts_s: int) -> dict:
    bids, asks = [(BID, DEEP)], [(ASK, DEEP)]
    return {
        "token_id": TOKEN_ID, "condition_id": CONDITION, "market_id": "mk1",
        "market_slug": "epl-test-2026-01-15", "market_type": "moneyline", "event_date": "2026-01-15",
        "side": "token1", "timestamp_ms": ts_s * 1000, "indexed_at_ms": ts_s * 1000 + 5,
        "tick_size": 0.01, "book_hash": f"h{ts_s}", "best_bid": BID, "best_ask": ASK,
        "bid_depth": DEEP, "ask_depth": DEEP, "n_bid_levels": 1, "n_ask_levels": 1,
        "bids": _levels(bids), "asks": _levels(asks),
    }


def _write_store(root: Path, monkeypatch, snap_ts: int) -> Path:
    """Book store with one snapshot at ``snap_ts`` for the home YES token; the market table too."""

    root.mkdir(parents=True, exist_ok=True)
    markets = root / "markets.parquet"
    pl.DataFrame(
        {"condition_id": [CONDITION], "token1": [TOKEN_ID], "token2": ["tok_c_home_no"]}
    ).write_parquet(markets)
    monkeypatch.setattr(config, "MARKETS", markets)
    books = root / "orderbooks_compact"
    part = books / "year_month=2026-01" / "league=epl"
    part.mkdir(parents=True, exist_ok=True)
    pl.DataFrame([_snapshot_row(snap_ts)]).write_parquet(part / "data_0.parquet")
    monkeypatch.setattr(config, "BOOKS_DIR", books)
    return books


@pytest.fixture
def store(tmp_path: Path, monkeypatch) -> Path:
    """The 10-minute-old snapshot (SNAP_TS): quiet unless a later print is in the spine."""

    return _write_store(tmp_path, monkeypatch, SNAP_TS)


def _spine(prints: list[tuple[int, float]]) -> pl.DataFrame:
    """SPINE_SCHEMA frame of taker prints on the home YES token: (ts_s, price)."""

    rows = []
    for li, (ts, price) in enumerate(prints):
        rows.append({
            "wallet": "w1", "role": "taker", "side": "BUY", "condition_id": CONDITION,
            "token_symbol": "YES", "token_key": TOKEN_KEY, "match_key": MATCH, "leg": "home",
            "league": "EPL", "ts_s": ts, "log_index": li, "tx_fingerprint": 1, "price": price,
            "shares": 10.0, "usd": 10.0 * price, "y": None, "month": "2026-01",
        })
    return pl.DataFrame(rows, schema=C.SPINE_SCHEMA)


def _tokens() -> pl.DataFrame:
    return pl.DataFrame(
        [{
            "token_key": TOKEN_KEY, "condition_id": CONDITION, "token_symbol": "YES",
            "match_key": MATCH, "leg": "home", "league": "EPL", "y": None, "resolved": False,
            "resolved_ts_s": None,
        }],
        schema=C.TOKENS_SCHEMA,
    )


def _queries(ts_s: int) -> pl.DataFrame:
    return pl.DataFrame({"token_key": [TOKEN_KEY], "ts_s": [ts_s]}, schema={"token_key": pl.Utf8, "ts_s": pl.Int64})


def _one(frame: pl.DataFrame) -> dict:
    assert frame.height == 1
    return frame.row(0, named=True)


# ---------------------------------------------------------------------------
# cost_at: production bindings (run_r6.production_bindings) -> quotes, fills, prints
# ---------------------------------------------------------------------------


def _production_cost(monkeypatch, store: Path, prints: list[tuple[int, float]], tmp_path: Path) -> dict:
    tokens = _tokens()
    token_map = B.map_tokens(tokens)
    spine_frame = _spine(prints)
    monkeypatch.setattr(P, "_read_manifest", lambda base: {"books_dir": str(store)})
    monkeypatch.setattr(P, "_read_table", lambda path, schema: token_map)
    monkeypatch.setattr(P, "_window", lambda base, manifest, month: (spine_frame, {}))
    monkeypatch.setattr(P, "_last_prints", lambda p, cov, q: S.last_print_asof(p, q))
    bindings = R6.production_bindings(tmp_path)("2026-01")
    rows = pl.DataFrame(
        {"event_id": ["e1"], "token_key": [TOKEN_KEY], "delay_s": [0], "t_s": [T0],
         "league": ["EPL"], "match_key": [MATCH], "is_placebo": [False]},
        schema={"event_id": pl.Utf8, "token_key": pl.Utf8, "delay_s": pl.Int64, "t_s": pl.Int64,
                "league": pl.Utf8, "match_key": pl.Utf8, "is_placebo": pl.Boolean},
    )
    out = R.cost_at(rows, fills_fn=bindings.fills_fn, quotes_fn=bindings.quotes_fn, prints_fn=bindings.prints_fn)
    return _one(out)


def test_cost_at_production_path_prices_a_quiet_snapshot(tmp_path, store, monkeypatch) -> None:
    row = _production_cost(monkeypatch, store, prints=[], tmp_path=tmp_path)
    assert row["book_state"] == "quiet"
    assert row["exec_source"] == "book_quiet"
    assert row["fresh"] is False
    assert row["book_age_s"] == pytest.approx(600.0)
    assert row["ref_price"] == pytest.approx(MID)
    assert row["fill_price"] == pytest.approx(ASK)
    assert row["fill_frac"] == pytest.approx(1.0)
    assert row["cost"] == pytest.approx(ASK - MID + row["fee"])


def test_cost_at_production_path_with_a_later_print_is_not_quiet(tmp_path, store, monkeypatch) -> None:
    row = _production_cost(monkeypatch, store, prints=[(STALE_PRINT_TS, STALE_PRICE)], tmp_path=tmp_path)
    assert row["book_state"] == "stale"
    assert row["exec_source"] == "conservative_fallback"
    assert row["ref_price"] == pytest.approx(STALE_PRICE)


# ---------------------------------------------------------------------------
# fixed_instant: default readers (no injected book_quotes / book_fills)
# ---------------------------------------------------------------------------


def test_fixed_instant_default_readers_price_a_quiet_snapshot(store) -> None:
    tokens = _tokens()
    queries = _queries(T0)
    fills_raw = FI._raw_fills_fn(tokens)(queries)
    quotes = FI._raw_quotes_fn(tokens)(queries)
    lp = S.last_print_asof(_spine([]), queries)
    state = FI._book_state_frame(fills_raw, lp)
    fills_bf = FI._apply_book_state(fills_raw, state)
    assert _one(state)["book_state"] == "quiet"
    assert _one(quotes)["mid"] == pytest.approx(MID)
    assert _one(quotes)["book_age_s"] == pytest.approx(600.0)
    assert _one(fills_bf)["vwap_ask"] == pytest.approx(ASK)
    assert _one(fills_bf)["book_null_reason"] is None


def test_fixed_instant_default_readers_null_a_snapshot_with_a_later_print(store) -> None:
    tokens = _tokens()
    queries = _queries(T0)
    fills_raw = FI._raw_fills_fn(tokens)(queries)
    lp = S.last_print_asof(_spine([(STALE_PRINT_TS, STALE_PRICE)]), queries)
    state = FI._book_state_frame(fills_raw, lp)
    fills_bf = FI._apply_book_state(fills_raw, state)
    row = _one(fills_bf)
    assert _one(state)["book_state"] == "stale"
    assert row["vwap_ask"] is None
    assert row["book_null_reason"] == "stale"


# ---------------------------------------------------------------------------
# spine.match_leg_prices_asof: default quotes path (fresh or quiet book, else last print)
# ---------------------------------------------------------------------------


def test_match_leg_prices_default_path_uses_a_quiet_book_mid(store) -> None:
    out = S.match_leg_prices_asof(
        pl.DataFrame({"match_key": [MATCH], "ts_s": [T0]}), tokens=_tokens(), prints=_spine([])
    )
    row = _one(out)
    assert row["p_home"] == pytest.approx(MID)
    assert row["source_home"] == "book_mid_quiet"
    assert row["max_age_s"] is None  # draw and away are unpriced: no max age over all legs


def test_match_leg_prices_default_path_with_a_later_print_uses_the_print(store) -> None:
    out = S.match_leg_prices_asof(
        pl.DataFrame({"match_key": [MATCH], "ts_s": [T0]}),
        tokens=_tokens(),
        prints=_spine([(STALE_PRINT_TS, STALE_PRICE)]),
    )
    row = _one(out)
    assert row["p_home"] == pytest.approx(STALE_PRICE)
    assert row["source_home"] == "last_print"


def test_match_leg_prices_fresh_book_keeps_the_book_mid_label(tmp_path, monkeypatch) -> None:
    # A snapshot 30 s old is fresh: the label stays book_mid (not book_mid_quiet).
    _write_store(tmp_path, monkeypatch, T0 - 30)
    row = _one(S.match_leg_prices_asof(
        pl.DataFrame({"match_key": [MATCH], "ts_s": [T0]}), tokens=_tokens(), prints=_spine([])
    ))
    assert row["p_home"] == pytest.approx(MID)
    assert row["source_home"] == "book_mid"
    assert row["max_age_s"] is None


# ---------------------------------------------------------------------------
# market_picture.build_picture_month: default quotes and micro paths
# ---------------------------------------------------------------------------


def _picture_events(t0: int) -> pl.DataFrame:
    base = {
        "month": "2026-01", "wallet": "w1", "match_key": MATCH, "league": "EPL", "entry_price": 0.5,
        "size_usd": 10.0, "p_skilled": 0.9, "own_edge_shrunk": 0.1, "is_skilled": True, "is_placebo": False,
        "phase": "in_play", "secs_to_kickoff": -1800, "goal_diff": 0, "price_band": "mid", "y": 1.0,
        "event_id": "e1", "token_key": TOKEN_KEY, "t0_s": t0,
    }
    return pl.DataFrame([base], schema=C.SKILL_EVENT_SCHEMA)


def _picture(prints: list[tuple[int, float]]) -> pl.DataFrame:
    return MP.build_picture_month(
        _picture_events(T0),
        "2026-01",
        lag_s=0,
        tokens=_tokens(),
        spine=_spine(prints),
        match_events=pl.DataFrame(schema=C.MATCH_EVENTS_SCHEMA),
        covered=pl.DataFrame({"match_key": [MATCH]}),
    )


def _picture_row(frame: pl.DataFrame, label: str) -> dict:
    hit = frame.filter(pl.col("delay_label") == label)
    assert hit.height == 1, f"expected one {label!r} row, got {hit.height}"
    return hit.row(0, named=True)


def test_market_picture_default_quotes_path_prices_a_quiet_book(store) -> None:
    row = _picture_row(_picture([]), "300")
    assert row["price_source"] == "book_mid_quiet"
    assert row["price_at"] == pytest.approx(MID)
    assert row["book_age_s"] == pytest.approx(900.0)  # snapshot T0-600 read at T0+300


def test_market_picture_default_path_with_a_later_print_is_not_quiet(store) -> None:
    row = _picture_row(_picture([(STALE_PRINT_TS, STALE_PRICE)]), "300")
    assert row["price_source"] == "last_print"
    assert row["price_at"] == pytest.approx(STALE_PRICE)


# ---------------------------------------------------------------------------
# response.decide: only fresh or quiet full walks are executable.
# book_partial stays non-executable: test_edge_response.py::test_decide_does_not_act_on_a_partial_walk
# encodes that, and the brief's book_partial change conflicts with it (reported, not edited here).
# ---------------------------------------------------------------------------


def _decide_rows(exec_source: str):
    costs = pl.DataFrame(
        {
            "event_id": ["e1"], "delay_s": [0], "token_key": [TOKEN_KEY], "match_key": [MATCH],
            "is_placebo": [False], "league": ["EPL"], "t_s": [T0], "fill_price": [0.51], "fee": [0.01],
            "cost": [0.02], "exec_source": [exec_source], "fresh": [False],
        },
        schema={
            "event_id": pl.Utf8, "delay_s": pl.Int64, "token_key": pl.Utf8, "match_key": pl.Utf8,
            "is_placebo": pl.Boolean, "league": pl.Utf8, "t_s": pl.Int64, "fill_price": pl.Float64,
            "fee": pl.Float64, "cost": pl.Float64, "exec_source": pl.Utf8, "fresh": pl.Boolean,
        },
    )
    pred = pl.DataFrame(
        {"event_id": ["e1"], "delay_label": ["0"], "pred_gap_mean": [0.2]},
        schema={"event_id": pl.Utf8, "delay_label": pl.Utf8, "pred_gap_mean": pl.Float64},
    )
    return R.decide(pred, costs, theta=0.05)


@pytest.mark.parametrize(("source", "acted"), [("book", True), ("book_quiet", True),
                                              ("conservative_fallback", False), ("unfilled", False)])
def test_decide_acts_fresh_and_quiet_full_walks_only(source: str, acted: bool) -> None:
    row = _one(_decide_rows(source))
    assert row["acted"] is acted
    assert row["exec_source"] == source
