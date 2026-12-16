"""Phase D maker_bid under the v3 queue rule (response.simulate_actions with queue_fn).

Synthetic inline frames only: no network, no sibling repo, no var/.  The queue lookup is an
injected fake that answers C.MAKER_BOOK_SCHEMA rows from a dict keyed by token_key.  Each
scenario uses its own token so that the fake can be keyed without ambiguity.
"""

from __future__ import annotations

import polars as pl
import pytest
from polars.testing import assert_frame_equal

from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge import response as R

T0 = 1785542400  # 2026-08-01T00:00:00Z
LEAGUE = "epl"
TS = T0 + 100  # decision time t_s for every scenario unless stated otherwise
TOK = {
    "no_book": "t1:YES",
    "marketable": "t2:YES",
    "sweep": "t3:YES",
    "volume": "t4:YES",
    "partial": "t5:YES",
    "unfilled": "t6:YES",
    "window": "t7:YES",
    "unkeyed": "t8:YES",
    "stale": "t9:YES",
}
SNAP_TS_MS = (T0 + 50) * 1000  # a usable snapshot 50 s before t_s
BOOK_OK = {"book_ts_ms": SNAP_TS_MS, "book_age_s": 50.0, "best_bid": 0.2, "best_ask": 0.5}
NO_SNAPSHOT = {"book_ts_ms": None, "book_age_s": None, "best_bid": None, "best_ask": None,
               "queue_ahead_shares": None}


def _book(queue_ahead: float, **kw) -> dict:
    return {**BOOK_OK, "queue_ahead_shares": queue_ahead, **kw}


def _nulls(n: int, dtype: pl.DataType) -> pl.Series:
    return pl.Series([None] * n, dtype=dtype)


def _decisions(rows: list[tuple[str, str, int | None]]) -> pl.DataFrame:
    """rows: (event_id, token_key, t_s).  Nothing is acted: only the maker leg is under test."""

    n = len(rows)
    return pl.DataFrame(
        {
            "event_id": [r[0] for r in rows],
            "token_key": [r[1] for r in rows],
            "match_key": ["m1"] * n,
            "is_placebo": [False] * n,
            "league": [LEAGUE] * n,
            "delay_s": _nulls(n, pl.Int64),
            "t_s": pl.Series([r[2] for r in rows], dtype=pl.Int64),
            "decision_stat": _nulls(n, pl.Float64),
            "theta": [0.05] * n,
            "acted": [False] * n,
            "fill_price": _nulls(n, pl.Float64),
            "fee": _nulls(n, pl.Float64),
            "cost": _nulls(n, pl.Float64),
            "exec_source": _nulls(n, pl.Utf8),
            "fresh": _nulls(n, pl.Boolean),
        }
    )


def _events(rows: list[tuple[str, float | None, float]]) -> pl.DataFrame:
    """rows: (event_id, y, entry_price)."""

    return pl.DataFrame(
        {
            "event_id": [r[0] for r in rows],
            "y": pl.Series([r[1] for r in rows], dtype=pl.Float64),
            "entry_price": pl.Series([r[2] for r in rows], dtype=pl.Float64),
        }
    )


def _prints(rows: list[tuple[str, int, str, str, float, float]]) -> pl.DataFrame:
    """rows: (token_key, ts_s, role, side, price, shares)."""

    return pl.DataFrame(
        {
            "token_key": [r[0] for r in rows],
            "ts_s": pl.Series([r[1] for r in rows], dtype=pl.Int64),
            "role": [r[2] for r in rows],
            "side": [r[3] for r in rows],
            "price": pl.Series([r[4] for r in rows], dtype=pl.Float64),
            "shares": pl.Series([r[5] for r in rows], dtype=pl.Float64),
        }
    )


def _queue_fn(book_by_token: dict[str, dict], record: list | None = None):
    """Fake C.MAKER_BOOK_SCHEMA answers keyed by token_key; unknown tokens get no snapshot."""

    def fn(queries: pl.DataFrame) -> pl.DataFrame:
        if record is not None:
            record.append(queries)
        rows = []
        for qrow, tk in queries.select("qrow", "token_key").iter_rows():
            rows.append({"qrow": qrow, **NO_SNAPSHOT, **book_by_token.get(tk, {})})
        return pl.DataFrame(rows, schema=C.MAKER_BOOK_SCHEMA)

    return fn


def _no_quotes(queries: pl.DataFrame) -> pl.DataFrame:  # pragma: no cover - no acted event
    raise AssertionError("no exit leg is expected in these fixtures")


def _maker(out: pl.DataFrame, event_id: str) -> dict:
    hits = out.filter((pl.col("event_id") == event_id) & (pl.col("action") == "maker_bid")).to_dicts()
    assert len(hits) == 1, event_id
    return hits[0]


def _scenario_inputs():
    """One event per exec source plus a window case and an unkeyed case, all in one month."""

    decisions = _decisions(
        [
            ("no_book", TOK["no_book"], TS),
            ("marketable", TOK["marketable"], TS),
            ("sweep", TOK["sweep"], TS),
            ("volume", TOK["volume"], TS),
            ("partial", TOK["partial"], TS),
            ("unfilled", TOK["unfilled"], TS),
            ("window", TOK["window"], TS),
            ("unkeyed", TOK["unkeyed"], None),
            ("stale", TOK["stale"], TS),
        ]
    )
    events = _events(
        [
            ("no_book", 1.0, 0.30),
            ("marketable", 1.0, 0.45),
            ("sweep", 0.0, 0.30),
            ("volume", 1.0, 0.30),
            ("partial", 1.0, 0.30),
            ("unfilled", 1.0, 0.30),
            ("window", 1.0, 0.30),
            ("unkeyed", 1.0, 0.30),
            ("stale", 1.0, 0.30),
        ]
    )
    prints = _prints(
        [
            # no_book: a sweep below entry, but there is no snapshot -> excluded
            (TOK["no_book"], TS + 50, "taker", "SELL", 0.20, 50.0),
            # marketable: entry 0.45 >= best ask 0.40 -> excluded whatever prints
            (TOK["marketable"], TS + 50, "taker", "SELL", 0.20, 50.0),
            # sweep: a taker SELL strictly below entry sweeps the level, queue ahead ignored
            (TOK["sweep"], TS + 150, "taker", "SELL", 0.25, 5.0),
            # volume: 40 shares at exactly entry; Q 5, S 10/0.30 = 33.33 -> clip((40-5)/S) = 1
            (TOK["volume"], TS + 200, "taker", "SELL", 0.30, 40.0),
            # partial: 20 shares at entry; Q 10 -> (20-10)/33.33 = 0.3; a print above entry is ignored
            (TOK["partial"], TS + 200, "taker", "SELL", 0.30, 20.0),
            (TOK["partial"], TS + 210, "taker", "SELL", 0.31, 100.0),
            # unfilled: 20 shares at entry against Q 50 -> clip(negative) = 0
            (TOK["unfilled"], TS + 200, "taker", "SELL", 0.30, 20.0),
            # window: only the boundary and the earlier-included print count (see window test)
            (TOK["window"], TS + 300, "taker", "SELL", 0.30, 10.0),
            # stale: snapshot timestamp present but every book field null -> maker_no_book
            (TOK["stale"], TS + 50, "taker", "SELL", 0.25, 5.0),
        ]
    )
    books = {
        TOK["stale"]: {"book_ts_ms": SNAP_TS_MS, "book_age_s": 500.0, "best_bid": None,
                       "best_ask": None, "queue_ahead_shares": None},
        TOK["no_book"]: NO_SNAPSHOT,
        TOK["marketable"]: _book(0.0, best_ask=0.40),
        TOK["sweep"]: _book(1000.0),
        TOK["volume"]: _book(5.0),
        TOK["partial"]: _book(10.0),
        TOK["unfilled"]: _book(50.0),
        TOK["window"]: _book(0.0),
    }
    return decisions, events, prints, books


def test_each_maker_exec_source_and_its_fill_arithmetic():
    decisions, events, prints, books = _scenario_inputs()
    out = R.simulate_actions(
        decisions, "2026-08", events=events, prints=prints, quotes_fn=_no_quotes,
        fold="f1", queue_fn=_queue_fn(books),
    )
    C.check_schema(out, C.RESPONSE_SCHEMA)
    assert out.filter(pl.col("action") == "maker_bid").height == decisions.height

    # no snapshot -> maker_no_book, excluded: filled False, fill_frac and realised null
    r = _maker(out, "no_book")
    assert r["exec_source"] == "maker_no_book"
    assert r["filled"] is False and r["fill_frac"] is None and r["realised_edge"] is None

    # entry >= best ask -> maker_marketable, excluded even with a sweep print in the window
    r = _maker(out, "marketable")
    assert r["exec_source"] == "maker_marketable"
    assert r["filled"] is False and r["fill_frac"] is None and r["realised_edge"] is None

    # sweep below entry -> full, whatever the queue ahead
    r = _maker(out, "sweep")
    assert r["exec_source"] == "maker_queue_full"
    assert r["fill_frac"] == pytest.approx(1.0)
    assert r["filled"] is True
    assert r["realised_edge"] == pytest.approx(0.0 - 0.30)

    # volume at exactly entry covers the queue and our 33.33 shares -> clipped to 1 -> full
    r = _maker(out, "volume")
    assert r["exec_source"] == "maker_queue_full"
    assert r["fill_frac"] == pytest.approx(1.0)
    assert r["realised_edge"] == pytest.approx(1.0 - 0.30)

    # (20 - 10) / (10 / 0.30) = 0.3 -> partial, filled, realised per share y - entry
    r = _maker(out, "partial")
    assert r["exec_source"] == "maker_queue_partial"
    assert r["fill_frac"] == pytest.approx(0.3)
    assert r["filled"] is True
    assert r["realised_edge"] == pytest.approx(1.0 - 0.30)

    # 20 shares at entry against 50 ahead -> 0 -> unfilled, realised null
    r = _maker(out, "unfilled")
    assert r["exec_source"] == "maker_queue_unfilled"
    assert r["fill_frac"] == pytest.approx(0.0)
    assert r["filled"] is False
    assert r["realised_edge"] is None

    # maker rows: bid price as fill_price, no fee, no delay, no cost
    for ev in ("sweep", "partial", "unfilled"):
        r = _maker(out, ev)
        assert r["fee"] == pytest.approx(0.0)
        assert r["fill_price"] == pytest.approx(0.30)
        assert r["delay_s"] is None and r["cost"] is None and r["fold"] == "f1"

    # non-maker rows never carry fill_frac or a queue exec source
    other = out.filter(pl.col("action") != "maker_bid")
    assert other.get_column("fill_frac").null_count() == other.height


def test_queue_query_is_one_per_event_with_t_s_and_entry_and_unkeyed_is_not_queried():
    decisions, events, prints, books = _scenario_inputs()
    record: list[pl.DataFrame] = []
    R.simulate_actions(
        decisions, "2026-08", events=events, prints=prints, quotes_fn=_no_quotes,
        queue_fn=_queue_fn(books, record),
    )
    assert len(record) == 1
    q = record[0]
    assert q.columns == ["qrow", "token_key", "ts_s", "price"]
    assert q.get_column("qrow").is_unique().all()
    assert TOK["unkeyed"] not in q.get_column("token_key").to_list()
    expect = {(TOK[k], TS, e) for k, e in [
        ("no_book", 0.30), ("marketable", 0.45), ("sweep", 0.30), ("volume", 0.30),
        ("partial", 0.30), ("unfilled", 0.30), ("window", 0.30), ("stale", 0.30),
    ]}
    got = set(q.select("token_key", "ts_s", "price").iter_rows())
    assert got == expect


def test_unkeyed_event_gets_no_book_and_stays_unfilled():
    decisions, events, prints, books = _scenario_inputs()
    out = R.simulate_actions(
        decisions, "2026-08", events=events, prints=prints, quotes_fn=_no_quotes,
        queue_fn=_queue_fn(books),
    )
    r = _maker(out, "unkeyed")
    assert r["exec_source"] == "maker_no_book"
    assert r["filled"] is False and r["fill_frac"] is None and r["realised_edge"] is None

    # book_ts_ms set but every book field null (stale row): maker_no_book, not classified by timestamp
    r = _maker(out, "stale")
    assert r["exec_source"] == "maker_no_book"
    assert r["filled"] is False and r["fill_frac"] is None and r["realised_edge"] is None


def test_window_is_t_s_exclusive_and_t_s_plus_wait_inclusive_and_side_role_filtered():
    decisions = _decisions([("w", TOK["window"], TS)])
    events = _events([("w", 1.0, 0.30)])
    prints = _prints(
        [
            (TOK["window"], TS, "taker", "SELL", 0.25, 100.0),  # at t_s: ignored (below entry!)
            (TOK["window"], TS + C.MAKER_WAIT_S + 1, "taker", "SELL", 0.25, 100.0),  # after: ignored
            (TOK["window"], TS + 150, "maker", "SELL", 0.25, 100.0),  # not a taker fill: ignored
            (TOK["window"], TS + 150, "taker", "BUY", 0.25, 100.0),  # not a sell: ignored
            (TOK["window"], TS + 150, "taker", "SELL", 0.31, 100.0),  # above entry: ignored
            (TOK["window"], TS + 1, "taker", "SELL", 0.30, 10.0),  # counted
            (TOK["window"], TS + C.MAKER_WAIT_S, "taker", "SELL", 0.30, 10.0),  # boundary: counted
        ]
    )
    out = R.simulate_actions(
        decisions, "2026-08", events=events, prints=prints, quotes_fn=_no_quotes,
        queue_fn=_queue_fn({TOK["window"]: _book(0.0)}),
    )
    r = _maker(out, "w")
    # Q 0, V 20, S = 10 / 0.30 -> fill_frac 0.6; no sweep (the below-entry prints are outside)
    assert r["exec_source"] == "maker_queue_partial"
    assert r["fill_frac"] == pytest.approx(0.6)


def test_queue_mode_requires_shares_on_prints_and_touch_mode_does_not():
    decisions, events, prints, books = _scenario_inputs()
    no_shares = prints.drop("shares")
    with pytest.raises(ValueError, match="shares"):
        R.simulate_actions(
            decisions, "2026-08", events=events, prints=no_shares, quotes_fn=_no_quotes,
            queue_fn=_queue_fn(books),
        )
    out = R.simulate_actions(
        decisions, "2026-08", events=events, prints=no_shares, quotes_fn=_no_quotes,
    )
    C.check_schema(out, C.RESPONSE_SCHEMA)
    assert out.filter(pl.col("action") == "maker_bid").get_column("exec_source").null_count() == decisions.height


def test_queue_answer_must_cover_every_queried_row_exactly_once():
    decisions, events, prints, books = _scenario_inputs()
    base_fn = _queue_fn(books)

    def dropping(queries: pl.DataFrame) -> pl.DataFrame:
        return base_fn(queries).head(-1)

    with pytest.raises(ValueError, match="qrow mismatch"):
        R.simulate_actions(
            decisions, "2026-08", events=events, prints=prints, quotes_fn=_no_quotes,
            queue_fn=dropping,
        )


def test_touch_path_is_unchanged_when_queue_fn_is_none():
    decisions, events, prints, _ = _scenario_inputs()
    prints_no_shares = prints.drop("shares")
    default = R.simulate_actions(
        decisions, "2026-08", events=events, prints=prints_no_shares, quotes_fn=_no_quotes, fold="f",
    )
    explicit_none = R.simulate_actions(
        decisions, "2026-08", events=events, prints=prints_no_shares, quotes_fn=_no_quotes, fold="f",
        queue_fn=None,
    )
    assert_frame_equal(default, explicit_none)
    C.check_schema(default, C.RESPONSE_SCHEMA)
    maker = default.filter(pl.col("action") == "maker_bid")
    # touch rule: fill_frac is 1.0 or 0.0 and exec_source stays null
    assert set(maker.get_column("fill_frac").to_list()) <= {0.0, 1.0}
    assert maker.get_column("exec_source").null_count() == maker.height
    # the sweep event fills under the touch rule (a SELL at 0.25 <= 0.30 in the window)
    assert _maker(default, "sweep")["fill_frac"] == pytest.approx(1.0)
    assert _maker(default, "no_book")["filled"] is True
