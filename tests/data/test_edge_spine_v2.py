"""Known-answer tests for ``spine.match_leg_prices_asof`` (edge v2, DESIGN_V2 §2).

All inputs are inline synthetic frames.  The book quotes are injected through ``quotes_fn``
with the BOOK_QUOTE_SCHEMA shape; nothing reads ``var/``, the network or the sibling repo.
"""

from __future__ import annotations

import polars as pl
import pytest
from polars.testing import assert_frame_equal

from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge import spine as S

TS = 1_767_225_600 + 3600  # 2026-01-01T01:00:00Z
MATCH = "m1"

OUT_COLUMNS = [
    "match_key",
    "ts_s",
    "p_home",
    "p_draw",
    "p_away",
    "source_home",
    "source_draw",
    "source_away",
    "max_age_s",
]


def _tokens(rows: list[tuple[str, str, str, str]]) -> pl.DataFrame:
    """rows: (match_key, leg, token_symbol, token_key)."""

    return pl.DataFrame(
        [
            {
                "token_key": tk,
                "condition_id": f"c_{tk}",
                "token_symbol": sym,
                "match_key": mk,
                "leg": leg,
                "league": "EPL",
                "y": None,
                "resolved": False,
                "resolved_ts_s": None,
            }
            for mk, leg, sym, tk in rows
        ],
        schema=C.TOKENS_SCHEMA,
    )


DEFAULT_TOKENS = _tokens(
    [
        (MATCH, "home", "YES", "m1_home_yes"),
        (MATCH, "home", "NO", "m1_home_no"),
        (MATCH, "draw", "YES", "m1_draw_yes"),
        (MATCH, "draw", "NO", "m1_draw_no"),
        (MATCH, "away", "YES", "m1_away_yes"),
        (MATCH, "away", "NO", "m1_away_no"),
    ]
)


def _prints(rows: list[tuple[str, int, float, int]]) -> pl.DataFrame:
    """rows: (token_key, ts_s, price, log_index); one taker print per row."""

    return pl.DataFrame(
        [
            {
                "wallet": "w_taker",
                "role": "taker",
                "side": "BUY",
                "condition_id": f"c_{tk}",
                "token_symbol": "YES" if tk.endswith("yes") else "NO",
                "token_key": tk,
                "match_key": MATCH,
                "leg": tk.split("_")[1],
                "league": "EPL",
                "ts_s": ts,
                "log_index": li,
                "tx_fingerprint": 1,
                "price": p,
                "shares": 1.0,
                "usd": p,
                "y": None,
                "month": "2026-01",
            }
            for tk, ts, p, li in rows
        ],
        schema=C.SPINE_SCHEMA,
    )


EMPTY_PRINTS = _prints([])


def _quotes(table: dict[str, tuple[float | None, int | None]]):
    """Stub for book.quotes_asof: token_key -> (mid, book_age_s).  Missing token -> no_snapshot."""

    def fn(qq: pl.DataFrame) -> pl.DataFrame:
        rows = []
        for tk, ts in qq.select("token_key", "ts_s").iter_rows():
            mid, age = table.get(tk, (None, None))
            rows.append(
                {
                    "token_key": tk,
                    "ts_s": ts,
                    "book_ts_ms": None if age is None else (ts - age) * 1000,
                    "book_age_s": None if age is None else float(age),
                    "best_bid": None,
                    "best_ask": None,
                    "mid": mid,
                    "spread": None,
                    "bid_depth_usd": None,
                    "ask_depth_usd": None,
                    "tick_size": None,
                    "book_null_reason": None if mid is not None else ("no_snapshot" if age is None else "stale"),
                }
            )
        return pl.DataFrame(rows, schema=C.BOOK_QUOTE_SCHEMA)

    return fn


NO_BOOK = _quotes({})


def _run(queries: list[tuple[str, int]], *, tokens=DEFAULT_TOKENS, prints=EMPTY_PRINTS, quotes=NO_BOOK):
    q = pl.DataFrame(
        {"match_key": [m for m, _ in queries], "ts_s": [t for _, t in queries]},
        schema={"match_key": pl.Utf8, "ts_s": pl.Int64},
    )
    return S.match_leg_prices_asof(q, tokens=tokens, prints=prints, quotes_fn=quotes)


def _one(out: pl.DataFrame, ts_s: int = TS) -> dict:
    sel = out.filter(pl.col("ts_s") == ts_s)
    assert sel.height == 1, f"expected one row at {ts_s}, got {sel.height}"
    return sel.row(0, named=True)


def test_output_columns_and_dtypes():
    out = _run([(MATCH, TS)])
    assert out.columns == OUT_COLUMNS
    for leg in ("home", "draw", "away"):
        assert out.schema[f"p_{leg}"] == pl.Float64
        assert out.schema[f"source_{leg}"] == pl.Utf8
    assert out.schema["max_age_s"] == pl.Float64
    assert out.schema["ts_s"] == pl.Int64


def test_fresh_book_mid_is_preferred_over_a_print():
    prints = _prints([("m1_home_yes", TS - 30, 0.40, 0), ("m1_draw_yes", TS - 30, 0.30, 0), ("m1_away_yes", TS - 30, 0.20, 0)])
    quotes = _quotes({"m1_home_yes": (0.61, 5), "m1_draw_yes": (0.25, 10), "m1_away_yes": (0.14, 20)})
    row = _one(_run([(MATCH, TS)], prints=prints, quotes=quotes))
    assert (row["p_home"], row["p_draw"], row["p_away"]) == (0.61, 0.25, 0.14)
    assert (row["source_home"], row["source_draw"], row["source_away"]) == ("book_mid",) * 3
    assert row["max_age_s"] == 20.0


def test_book_age_exactly_fresh_limit_is_used_and_one_second_over_is_not():
    prints = _prints([("m1_home_yes", TS - 5, 0.33, 0)])
    at_limit = _one(_run([(MATCH, TS)], prints=prints, quotes=_quotes({"m1_home_yes": (0.9, C.FRESH_BOOK_S)})))
    assert (at_limit["p_home"], at_limit["source_home"]) == (0.9, "book_mid")
    over = _one(_run([(MATCH, TS)], prints=prints, quotes=_quotes({"m1_home_yes": (0.9, C.FRESH_BOOK_S + 1)})))
    assert (over["p_home"], over["source_home"]) == (0.33, "last_print")
    assert over["max_age_s"] is None  # draw and away are unpriced


def test_stale_book_falls_back_to_last_print_with_print_age():
    prints = _prints(
        [
            ("m1_home_yes", TS - 10, 0.40, 0),
            ("m1_draw_yes", TS - 50, 0.25, 0),
        ]
    )
    quotes = _quotes(
        {
            "m1_home_yes": (None, 120),  # stale: quotes_asof reports mid null
            "m1_draw_yes": (None, 300),
            "m1_away_yes": (0.14, 3),  # fresh
        }
    )
    row = _one(_run([(MATCH, TS)], prints=prints, quotes=quotes))
    assert (row["p_home"], row["source_home"]) == (0.40, "last_print")
    assert (row["p_draw"], row["source_draw"]) == (0.25, "last_print")
    assert (row["p_away"], row["source_away"]) == (0.14, "book_mid")
    assert row["max_age_s"] == 50.0


def test_book_with_no_mid_falls_back_to_print():
    # One-sided book: quotes_asof gives book_null_reason empty_side and mid null, age still set.
    prints = _prints([("m1_home_yes", TS - 7, 0.44, 0)])
    quotes = _quotes({"m1_home_yes": (None, 2)})
    row = _one(_run([(MATCH, TS)], prints=prints, quotes=quotes))
    assert (row["p_home"], row["source_home"]) == (0.44, "last_print")


def test_neither_book_nor_print_is_null_with_source_none():
    prints = _prints([("m1_home_yes", TS - 4, 0.40, 0), ("m1_draw_yes", TS - 4, 0.25, 0)])
    quotes = _quotes({"m1_home_yes": (0.41, 1), "m1_draw_yes": (0.26, 1)})  # away: no snapshot, no print
    row = _one(_run([(MATCH, TS)], prints=prints, quotes=quotes))
    assert row["p_away"] is None
    assert row["source_away"] == "none"
    assert row["max_age_s"] is None  # any null leg makes the max age null
    assert (row["p_home"], row["source_home"]) == (0.41, "book_mid")


def test_match_absent_from_tokens_is_all_null_and_never_zero():
    prints = _prints([("m1_home_yes", TS - 4, 0.40, 0)])
    out = _run([("m_unknown", TS)], prints=prints, quotes=_quotes({"m1_home_yes": (0.41, 1)}))
    row = _one(out)
    assert row["p_home"] is None and row["p_draw"] is None and row["p_away"] is None
    assert (row["source_home"], row["source_draw"], row["source_away"]) == ("none", "none", "none")
    assert row["max_age_s"] is None


def test_print_at_query_second_is_not_used_but_one_second_earlier_is():
    prints = _prints(
        [
            ("m1_home_yes", TS, 0.90, 0),  # at ts_s: must not be used
            ("m1_draw_yes", TS - 1, 0.50, 0),  # one second before: used
            ("m1_draw_yes", TS, 0.95, 0),
            ("m1_away_yes", TS, 0.05, 0),  # only at ts_s: away stays none
        ]
    )
    row = _one(_run([(MATCH, TS)], prints=prints, quotes=NO_BOOK))
    assert row["p_home"] is None and row["source_home"] == "none"
    assert (row["p_draw"], row["source_draw"]) == (0.50, "last_print")
    assert row["p_away"] is None and row["source_away"] == "none"


def test_latest_print_strictly_before_wins_within_the_window():
    prints = _prints(
        [
            ("m1_home_yes", TS - 100, 0.10, 0),
            ("m1_home_yes", TS - 20, 0.30, 0),
            ("m1_home_yes", TS - 20, 0.35, 1),  # same second: highest log_index is the last print
        ]
    )
    row = _one(_run([(MATCH, TS)], prints=prints, quotes=NO_BOOK))
    assert (row["p_home"], row["max_age_s"]) == (0.35, None)  # draw/away still null


def test_no_print_leaks_across_legs_or_matches():
    prints = _prints([("m1_home_yes", TS - 3, 0.40, 0)])
    row = _one(_run([(MATCH, TS)], prints=prints, quotes=NO_BOOK))
    assert row["source_draw"] == "none" and row["p_draw"] is None
    assert row["source_away"] == "none" and row["p_away"] is None


def test_rows_follow_query_order_and_are_deterministic():
    prints = _prints([("m1_home_yes", TS - 3, 0.40, 0)])
    queries = [(MATCH, TS + 60), ("m_unknown", TS), (MATCH, TS)]
    a = _run(queries, prints=prints, quotes=NO_BOOK)
    b = _run(queries, prints=prints, quotes=NO_BOOK)
    assert a["match_key"].to_list() == [MATCH, "m_unknown", MATCH]
    assert a["ts_s"].to_list() == [TS + 60, TS, TS]
    assert_frame_equal(a, b)


def test_ambiguous_yes_token_for_a_leg_is_rejected():
    tokens = _tokens(
        [
            (MATCH, "home", "YES", "m1_home_yes"),
            (MATCH, "home", "YES", "m1_home_yes_dup"),
            (MATCH, "draw", "YES", "m1_draw_yes"),
            (MATCH, "away", "YES", "m1_away_yes"),
        ]
    )
    with pytest.raises(ValueError, match="more than one YES token"):
        _run([(MATCH, TS)], tokens=tokens)


def test_null_query_is_rejected():
    q = pl.DataFrame({"match_key": [MATCH, None], "ts_s": [TS, TS]}, schema={"match_key": pl.Utf8, "ts_s": pl.Int64})
    with pytest.raises(ValueError, match="null"):
        S.match_leg_prices_asof(q, tokens=DEFAULT_TOKENS, prints=EMPTY_PRINTS, quotes_fn=NO_BOOK)


def test_missing_query_column_is_rejected():
    with pytest.raises(KeyError, match="ts_s"):
        S.match_leg_prices_asof(pl.DataFrame({"match_key": [MATCH]}), tokens=DEFAULT_TOKENS, prints=EMPTY_PRINTS)


def test_quotes_fn_returning_rows_out_of_order_is_rejected():
    def reversed_quotes(qq: pl.DataFrame) -> pl.DataFrame:
        return _quotes({})(qq).reverse()

    prints = _prints([("m1_home_yes", TS - 3, 0.40, 0), ("m1_draw_yes", TS - 3, 0.25, 0)])
    q = pl.DataFrame({"match_key": [MATCH, MATCH], "ts_s": [TS, TS + 1]}, schema={"match_key": pl.Utf8, "ts_s": pl.Int64})
    with pytest.raises(ValueError, match="query order"):
        S.match_leg_prices_asof(q, tokens=DEFAULT_TOKENS, prints=prints, quotes_fn=reversed_quotes)


def test_injected_frames_never_touch_the_tape(monkeypatch):
    def boom(*_a, **_k):
        raise AssertionError("load_spine must not be called when tokens and prints are injected")

    monkeypatch.setattr(S, "load_spine", boom)
    row = _one(_run([(MATCH, TS)], prints=_prints([("m1_home_yes", TS - 2, 0.4, 0)]), quotes=NO_BOOK))
    assert row["source_home"] == "last_print"
