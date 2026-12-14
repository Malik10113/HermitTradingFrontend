"""Tests for L1 state features (atom B1): strictness, windows, book/event copy, kickoff sign.

All inputs are synthetic frames built inline, except the known-answer test which derives
its spine-shaped print frame from ``tests.data.fixtures.edge.synthetic.tape_events()``.
Hand-computed expectations are written next to each assertion.
"""

from __future__ import annotations

import polars as pl
import pytest

from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge import state as S
from tests.data.fixtures.edge import synthetic as F

T = "T:YES"
U = "U:YES"
EV_SCHEMA = {
    "token_key": pl.Utf8,
    "ts_s": pl.Int64,
    "secs_since_goal": pl.Float64,
    "secs_since_red": pl.Float64,
    "secs_since_var": pl.Float64,
    "secs_since_penalty": pl.Float64,
    "goal_diff": pl.Int64,
    "events_null_reason": pl.Utf8,
}


def _frame(rows: list[dict], schema: dict) -> pl.DataFrame:
    full = []
    for r in rows:
        d = {c: None for c in schema}
        d.update(r)
        full.append(d)
    return pl.DataFrame(full, schema=schema)


def _spine(fills: list[tuple[str, int, str, float, float]]) -> pl.DataFrame:
    """SPINE_SCHEMA frame: each fill yields a taker row and its maker mirror (maker must be ignored)."""

    rows = []
    for i, (tok, ts, side, price, usd) in enumerate(fills):
        cond, sym = tok.rsplit(":", 1)
        mirror = "SELL" if side == "BUY" else "BUY"
        for role, wallet, wside in (("taker", "w_t", side), ("maker", "w_m", mirror)):
            rows.append(
                {
                    "wallet": wallet,
                    "role": role,
                    "side": wside,
                    "condition_id": cond,
                    "token_symbol": sym,
                    "token_key": tok,
                    "match_key": "M",
                    "leg": "home",
                    "league": "epl",
                    "ts_s": ts,
                    "log_index": i,
                    "tx_fingerprint": 1000 + i,
                    "price": price,
                    "shares": usd / price,
                    "usd": usd,
                    "y": None,
                    "month": "2026-01",
                }
            )
    return pl.DataFrame(rows, schema=C.SPINE_SCHEMA)


def _grid(rows: list[tuple]) -> pl.DataFrame:
    """rows: (token_key, match_key, ts_s[, month])."""

    out = []
    for r in rows:
        tok, m, ts = r[0], r[1], r[2]
        month = r[3] if len(r) > 3 else "2026-01"
        out.append(
            {
                "token_key": tok,
                "match_key": m,
                "ts_s": ts,
                "step_s": 60,
                "weight": 1.0,
                "dense": False,
                "trigger_kind": None,
                "phase": "in_play",
                "month": month,
            }
        )
    return pl.DataFrame(out, schema=C.GRID_SCHEMA)


def _no_book(grid: pl.DataFrame) -> pl.DataFrame:
    """Book rows that say 'no snapshot' for every grid instant (values null)."""

    return _frame(
        [{"token_key": t, "ts_s": s, "book_null_reason": "no_snapshot"} for t, s in grid.select("token_key", "ts_s").iter_rows()],
        C.BOOK_QUOTE_SCHEMA,
    )


def _no_events(grid: pl.DataFrame) -> pl.DataFrame:
    return _frame(
        [{"token_key": t, "ts_s": s, "events_null_reason": "no_events"} for t, s in grid.select("token_key", "ts_s").iter_rows()],
        EV_SCHEMA,
    )


def _matches(rows: list[tuple[str, int | None]]) -> pl.DataFrame:
    return _frame(
        [
            {"match_key": m, "league": "epl", "kickoff_s": k, "end_s": None, "lifecycle_status": "observed" if k else "unknown", "month": "2026-01"}
            for m, k in rows
        ],
        C.MATCHES_SCHEMA,
    )


def _run(fills, grid, *, matches=None, book=None, events=None) -> pl.DataFrame:
    if matches is None:
        matches = _matches([("M", 5000)])
    if book is None:
        book = _no_book(grid)
    if events is None:
        events = _no_events(grid)
    return S.build_state(
        grid,
        spine=_spine(fills),
        tokens=pl.DataFrame(schema=C.TOKENS_SCHEMA),
        matches=matches,
        book_quotes=book,
        events_state=events,
    )


def _row(out: pl.DataFrame, i: int) -> dict:
    return out.row(i, named=True)


# ---------------------------------------------------------------------------
# Strictness
# ---------------------------------------------------------------------------


def test_print_at_exactly_t_is_not_visible():
    fills = [(T, 100, "BUY", 0.40, 4.0), (T, 200, "BUY", 0.60, 6.0)]
    grid = _grid([(T, "M", 200), (T, "M", 201)])
    out = _run(fills, grid)
    C.check_schema(out, C.STATE_SCHEMA)

    at_t = _row(out, 0)
    assert at_t["last_price"] == pytest.approx(0.40)  # the print at 200 is not yet visible
    assert at_t["secs_since_print"] == pytest.approx(100.0)
    assert at_t["prints_60s"] == 0  # window [140, 200) excludes ts == 200
    assert at_t["taker_buy_usd_60s"] == 0.0

    after = _row(out, 1)
    assert after["last_price"] == pytest.approx(0.60)  # visible from t = 201
    assert after["secs_since_print"] == pytest.approx(1.0)
    assert after["prints_60s"] == 1
    assert after["taker_buy_usd_60s"] == pytest.approx(6.0)


# ---------------------------------------------------------------------------
# 60 s / 300 s windows, by hand
# ---------------------------------------------------------------------------

WINDOW_FILLS = [
    (T, 900, "BUY", 0.40, 4.0),
    (T, 1000, "SELL", 0.44, 4.4),
    (T, 1240, "BUY", 0.50, 10.0),
    (T, 1250, "SELL", 0.55, 2.2),
    (T, 1299, "BUY", 0.60, 3.0),
    (T, 1300, "BUY", 0.70, 6.3),  # at t: invisible
    (U, 1245, "BUY", 0.30, 100.0),  # other token: never counted in T's windows
]


def test_windows_and_references_by_hand():
    grid = _grid([(T, "M", 1300), (T, "M", 1100), (U, "M", 1300)])
    out = _run(WINDOW_FILLS, grid)

    # t = 1300: last print 1299 @0.60.  ref(<1240) = 1000 @0.44; ref(<1000) = 900 @0.40.
    r = _row(out, 0)
    assert r["last_price"] == pytest.approx(0.60)
    assert r["secs_since_print"] == pytest.approx(1.0)
    assert r["chg_60s"] == pytest.approx(0.60 - 0.44)
    assert r["chg_300s"] == pytest.approx(0.60 - 0.40)
    # [1240, 1300): 1240 BUY 10.0, 1250 SELL 2.2, 1299 BUY 3.0
    assert r["taker_buy_usd_60s"] == pytest.approx(13.0)
    assert r["taker_sell_usd_60s"] == pytest.approx(2.2)
    assert r["prints_60s"] == 3
    # [1000, 1300): 1000 SELL 4.4, 1240 BUY 10.0, 1250 SELL 2.2, 1299 BUY 3.0 (900 excluded)
    assert r["taker_buy_usd_300s"] == pytest.approx(13.0)
    assert r["taker_sell_usd_300s"] == pytest.approx(6.6)
    assert r["prints_300s"] == 4

    # t = 1100: last print 1000 @0.44 (visible).  ref(<1040) = 1000 -> chg_60 = 0.
    # ref(<800): no print -> chg_300 is null (no reference).
    r = _row(out, 1)
    assert r["last_price"] == pytest.approx(0.44)
    assert r["secs_since_print"] == pytest.approx(100.0)
    assert r["chg_60s"] == pytest.approx(0.0)
    assert r["chg_300s"] is None
    # [1040, 1100): empty -> measured zero, prints 0
    assert r["taker_buy_usd_60s"] == 0.0
    assert r["taker_sell_usd_60s"] == 0.0
    assert r["prints_60s"] == 0
    # [800, 1100): 900 BUY 4.0, 1000 SELL 4.4
    assert r["taker_buy_usd_300s"] == pytest.approx(4.0)
    assert r["taker_sell_usd_300s"] == pytest.approx(4.4)
    assert r["prints_300s"] == 2

    # Other token: 1245 BUY 100.0 is its only print.
    u = _row(out, 2)
    assert u["last_price"] == pytest.approx(0.30)
    assert u["taker_buy_usd_60s"] == pytest.approx(100.0)
    assert u["prints_60s"] == 1
    assert u["chg_60s"] is None  # no print before 1240 for U


def test_token_without_prints_is_null_price_and_measured_zero_counts():
    grid = _grid([(U, "M", 1300)])
    out = _run([(T, 900, "BUY", 0.40, 4.0)], grid)
    r = _row(out, 0)
    assert r["last_price"] is None
    assert r["secs_since_print"] is None
    assert r["chg_60s"] is None
    assert r["prints_60s"] == 0
    assert r["taker_buy_usd_300s"] == 0.0


# ---------------------------------------------------------------------------
# Book: copied with reason, never borrowed; depth imbalance
# ---------------------------------------------------------------------------


def test_book_values_and_book_less_rows_null_with_reason():
    grid = _grid([(T, "M", 1100), (T, "M", 1300), (U, "M", 1100)])
    book = _frame(
        [
            # valid snapshot at 1100: bid depth 62.8, ask depth 127.49, mid .555, spread .03
            {"token_key": T, "ts_s": 1100, "mid": 0.555, "spread": 0.03, "bid_depth_usd": 62.8,
             "ask_depth_usd": 127.49, "book_null_reason": None},
            # stale at 1300: must not borrow the 1100 snapshot
            {"token_key": T, "ts_s": 1300, "book_null_reason": "stale"},
            # zero depth on both sides: imbalance undefined -> null
            {"token_key": U, "ts_s": 1100, "mid": None, "spread": None, "bid_depth_usd": 0.0,
             "ask_depth_usd": 0.0, "book_null_reason": None},
        ],
        C.BOOK_QUOTE_SCHEMA,
    )
    out = _run(WINDOW_FILLS, grid, book=book)

    ok = _row(out, 0)
    assert ok["mid"] == pytest.approx(0.555)
    assert ok["spread"] == pytest.approx(0.03)
    assert ok["bid_depth_usd"] == pytest.approx(62.8)
    assert ok["ask_depth_usd"] == pytest.approx(127.49)
    assert ok["depth_imbalance"] == pytest.approx((62.8 - 127.49) / (62.8 + 127.49))
    assert ok["book_null_reason"] is None

    stale = _row(out, 1)
    assert stale["mid"] is None and stale["spread"] is None
    assert stale["bid_depth_usd"] is None and stale["ask_depth_usd"] is None
    assert stale["depth_imbalance"] is None
    assert stale["book_null_reason"] == "stale"

    zero = _row(out, 2)
    assert zero["depth_imbalance"] is None
    assert zero["book_null_reason"] is None


def test_missing_book_row_is_a_contract_violation():
    grid = _grid([(T, "M", 1300)])
    empty_book = _frame([], C.BOOK_QUOTE_SCHEMA)
    with pytest.raises(ValueError, match="book_quotes has no row"):
        _run(WINDOW_FILLS, grid, book=empty_book)


# ---------------------------------------------------------------------------
# Kickoff sign and pre_match
# ---------------------------------------------------------------------------


def test_kickoff_sign_and_pre_match():
    grid = _grid([("K:YES", "K", 1300), ("K:YES", "K", 1600), ("N:YES", "N", 1300)])
    matches = _matches([("K", 1500), ("N", None)])
    out = _run([], grid, matches=matches)

    before = _row(out, 0)
    assert before["secs_since_kickoff"] == pytest.approx(-200.0)
    assert before["pre_match"] is True

    after = _row(out, 1)
    assert after["secs_since_kickoff"] == pytest.approx(100.0)
    assert after["pre_match"] is False

    no_lifecycle = _row(out, 2)
    assert no_lifecycle["secs_since_kickoff"] is None
    assert no_lifecycle["pre_match"] is None


# ---------------------------------------------------------------------------
# Events copied
# ---------------------------------------------------------------------------


def test_events_state_is_copied_per_token_and_instant():
    grid = _grid([(T, "M", 1300), (T, "M", 1100)])
    events = _frame(
        [
            {"token_key": T, "ts_s": 1300, "secs_since_goal": 100.0, "secs_since_var": 250.0,
             "goal_diff": -1, "events_null_reason": None},
            {"token_key": T, "ts_s": 1100, "events_null_reason": "no_events"},
        ],
        EV_SCHEMA,
    )
    out = _run(WINDOW_FILLS, grid, events=events)
    r = _row(out, 0)
    assert r["secs_since_goal"] == pytest.approx(100.0)
    assert r["secs_since_var"] == pytest.approx(250.0)
    assert r["secs_since_red"] is None and r["secs_since_penalty"] is None
    assert r["goal_diff"] == -1
    assert r["events_null_reason"] is None

    r = _row(out, 1)
    assert r["secs_since_goal"] is None
    assert r["goal_diff"] is None
    assert r["events_null_reason"] == "no_events"


def test_missing_events_row_is_a_contract_violation():
    grid = _grid([(T, "M", 1300)])
    with pytest.raises(ValueError, match="events_state has no row"):
        _run(WINDOW_FILLS, grid, events=_frame([], EV_SCHEMA))


# ---------------------------------------------------------------------------
# Order, schema, month chunking
# ---------------------------------------------------------------------------


def test_output_follows_grid_order_across_month_chunks():
    grid = _grid(
        [
            (T, "M", 1300, "2026-02"),
            (T, "M", 1100, "2026-01"),
            (U, "M", 1300, "2026-01"),
            (T, "M", 1200, "2026-02"),
        ]
    )
    out = _run(WINDOW_FILLS, grid)
    C.check_schema(out, C.STATE_SCHEMA)
    assert out["token_key"].to_list() == [T, T, U, T]
    assert out["ts_s"].to_list() == [1300, 1100, 1300, 1200]
    assert _row(out, 0)["last_price"] == pytest.approx(0.60)
    assert _row(out, 1)["last_price"] == pytest.approx(0.44)
    # t = 1200: last print before 1200 is 1000 @0.44; [1140, 1200) empty;
    # [900, 1200) includes 900 BUY 4.0 (lower bound inclusive) and 1000 SELL 4.4.
    r = _row(out, 3)
    assert r["last_price"] == pytest.approx(0.44)
    assert r["prints_60s"] == 0
    assert r["taker_buy_usd_300s"] == pytest.approx(4.0)  # 900 is inside [900, 1200)
    assert r["taker_sell_usd_300s"] == pytest.approx(4.4)
    assert r["prints_300s"] == 2


def test_empty_spine_gives_null_prices_and_zero_counts():
    grid = _grid([(T, "M", 1300)])
    out = _run([], grid)
    r = _row(out, 0)
    assert r["last_price"] is None
    assert r["prints_300s"] == 0
    assert r["taker_sell_usd_60s"] == 0.0


def test_bad_spine_side_is_rejected():
    grid = _grid([(T, "M", 1300)])
    spine = _spine(WINDOW_FILLS).with_columns(pl.col("side").replace({"BUY": "HOLD"}))
    with pytest.raises(ValueError, match="side outside"):
        S.build_state(
            grid,
            spine=spine,
            tokens=pl.DataFrame(schema=C.TOKENS_SCHEMA),
            matches=_matches([("M", 5000)]),
            book_quotes=_no_book(grid),
            events_state=_no_events(grid),
        )


# ---------------------------------------------------------------------------
# Known answer on the synthetic fixture (spine built here from the raw tape)
# ---------------------------------------------------------------------------


def test_fixture_known_answer_prints_and_kickoff():
    tape = F.tape_events()
    spine = (
        tape.with_columns(
            token_key=pl.concat_str(pl.col("condition_id"), pl.lit(":"), pl.col("token_symbol")),
            ts_s=pl.col("timestamp"),
            price=pl.col("exec_price"),
            shares=pl.col("token_amount"),
            usd=pl.col("usd_amount"),
            y=pl.col("token_settlement"),
            month=pl.lit("2026-02"),
        )
        .select(list(C.SPINE_SCHEMA))
    )
    spine = C.conform(spine, C.SPINE_SCHEMA)
    tok = C.token_key("c_home", "YES")
    grid = _grid([(tok, F.M1, F.K1 + 1100, "2026-02"), (tok, F.M1, F.K1 + 1210, "2026-02")])
    matches = _matches([(F.M1, F.K1)])
    out = S.build_state(
        grid,
        spine=spine,
        tokens=pl.DataFrame(schema=C.TOKENS_SCHEMA),
        matches=matches,
        book_quotes=_no_book(grid),
        events_state=_no_events(grid),
    )
    C.check_schema(out, C.STATE_SCHEMA)

    # t = K1+1100: YES prints before: K1-3000 BUY 0.50, K1-1800 BUY 0.51, K1-1700 SELL 0.52.
    a = _row(out, 0)
    assert a["last_price"] == pytest.approx(0.52)
    assert a["secs_since_print"] == pytest.approx(2800.0)
    assert a["chg_60s"] == pytest.approx(0.0)
    assert a["chg_300s"] == pytest.approx(0.0)
    assert a["prints_60s"] == 0 and a["prints_300s"] == 0
    assert a["secs_since_kickoff"] == pytest.approx(1100.0)
    assert a["pre_match"] is False

    # t = K1+1210: the 0.55 BUY at K1+1100 is visible; the 0.70 BUY at K1+1210 is not.
    b = _row(out, 1)
    assert b["last_price"] == pytest.approx(0.55)
    assert b["secs_since_print"] == pytest.approx(110.0)
    assert b["chg_60s"] == pytest.approx(0.0)  # ref: last print < K1+1150 is 0.55
    assert b["chg_300s"] == pytest.approx(0.55 - 0.52)  # ref: last print < K1+910 is 0.52
    assert b["prints_60s"] == 0
    assert b["taker_buy_usd_300s"] == pytest.approx(9.9)  # 0.55 * 18
    assert b["taker_sell_usd_300s"] == pytest.approx(0.0)
    assert b["prints_300s"] == 1
    assert b["secs_since_kickoff"] == pytest.approx(1210.0)


def test_pre_match_fixture_row_is_negative_kickoff_offset():
    tok = C.token_key("c_home", "YES")
    grid = _grid([(tok, F.M1, F.K1 - 120, "2026-02")])
    out = _run([], grid, matches=_matches([(F.M1, F.K1)]))
    r = _row(out, 0)
    assert r["secs_since_kickoff"] == pytest.approx(-120.0)
    assert r["pre_match"] is True
