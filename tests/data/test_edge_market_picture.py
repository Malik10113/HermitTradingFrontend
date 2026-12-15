"""Tests for the market picture (roadmap §4.2–4.3, DESIGN_V2 §2).

Synthetic frames only: tokens, spine prints, books and ESPN events are inline, and the
book quotes and micro lookups are injected through ``quotes_fn`` / ``micro_fn``.  The
lag test writes a small parquet under ``tmp_path``.  Nothing reads ``var/``, the network
or the sibling repo.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import polars as pl
import pytest

from backend.data.copy_trade.edge import book as B
from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge import market_picture as MP
from backend.data.copy_trade.edge import match_events as ME

MONTH = "2026-01"
KICKOFF = 1_767_225_600 + 3600  # 2026-01-01T01:00:00Z
MATCH = "M1"
T_PRE = KICKOFF - 600  # ten minutes before kickoff
T_PLAY = KICKOFF + 1800  # minute 30, 0-0
BOOK_TS = -10**9  # snapshot time used when a token is quoted "forever"

HOME_YES, HOME_NO = "M1_home_yes", "M1_home_no"
DRAW_YES, AWAY_YES = "M1_draw_yes", "M1_away_yes"


def _tokens() -> pl.DataFrame:
    rows = [
        (HOME_YES, "YES", "home"),
        (HOME_NO, "NO", "home"),
        (DRAW_YES, "YES", "draw"),
        (AWAY_YES, "YES", "away"),
    ]
    return pl.DataFrame(
        [
            {
                "token_key": tk,
                "condition_id": "c1",
                "token_symbol": sym,
                "match_key": MATCH,
                "leg": leg,
                "league": "EPL",
                "y": None,
                "resolved": False,
                "resolved_ts_s": None,
            }
            for tk, sym, leg in rows
        ],
        schema=C.TOKENS_SCHEMA,
    )


def _spine(prints: list[tuple[str, int, float, int]]) -> pl.DataFrame:
    """prints: (token_key, ts_s, price, log_index) taker fills."""

    rows = []
    for tk, ts, price, li in prints:
        rows.append(
            {
                "wallet": "w1",
                "role": "taker",
                "side": "BUY",
                "condition_id": "c1",
                "token_symbol": "YES" if tk.endswith("yes") else "NO",
                "token_key": tk,
                "match_key": MATCH,
                "leg": "home",
                "league": "EPL",
                "ts_s": ts,
                "log_index": li,
                "tx_fingerprint": 1,
                "price": price,
                "shares": 10.0,
                "usd": 10.0 * price,
                "y": None,
                "month": MONTH,
            }
        )
    return pl.DataFrame(rows, schema=C.SPINE_SCHEMA)


def _books(snaps: dict[str, list[tuple[int, float, float]]]):
    """snaps: token_key -> [(snapshot_ts_s, bid, ask)], ascending.  Returns (quotes_fn, micro_fn)."""

    def latest(tk: str, ts: int):
        best = None
        for snap_ts, bid, ask in snaps.get(tk, []):
            if snap_ts <= ts:
                best = (snap_ts, bid, ask)
        return best

    def quotes_fn(qq: pl.DataFrame) -> pl.DataFrame:
        rows = []
        for tk, ts in qq.select("token_key", "ts_s").iter_rows():
            hit = latest(tk, ts)
            if hit is None:
                rows.append(_quote(tk, ts, None))
            else:
                snap_ts, bid, ask = hit
                rows.append(_quote(tk, ts, (snap_ts, bid, ask)))
        return pl.DataFrame(rows, schema=C.BOOK_QUOTE_SCHEMA)

    def micro_fn(qq: pl.DataFrame) -> pl.DataFrame:
        rows = []
        for tk, ts in qq.select("token_key", "ts_s").iter_rows():
            hit = latest(tk, ts)
            rows.append(_micro(tk, ts, hit))
        return pl.DataFrame(rows, schema=B.BOOK_MICRO_SCHEMA)

    return quotes_fn, micro_fn


def _quote(tk: str, ts: int, hit: Any) -> dict[str, Any]:
    if hit is None:
        return {
            "token_key": tk, "ts_s": ts, "book_ts_ms": None, "book_age_s": None, "best_bid": None,
            "best_ask": None, "mid": None, "spread": None, "bid_depth_usd": None, "ask_depth_usd": None,
            "tick_size": None, "book_null_reason": "no_snapshot",
        }
    snap_ts, bid, ask = hit
    return {
        "token_key": tk, "ts_s": ts, "book_ts_ms": snap_ts * 1000, "book_age_s": float(ts - snap_ts),
        "best_bid": bid, "best_ask": ask, "mid": (bid + ask) / 2.0, "spread": ask - bid,
        "bid_depth_usd": 50.0, "ask_depth_usd": 50.0, "tick_size": 0.001, "book_null_reason": None,
    }


def _micro(tk: str, ts: int, hit: Any) -> dict[str, Any]:
    if hit is None:
        return {
            "token_key": tk, "ts_s": ts, "book_ts_ms": None, "book_age_s": None, "bid": None, "ask": None,
            "bid_size": None, "ask_size": None, "micro_minus_mid": None, "ofi": None, "ask_depth_usd": None,
            "book_null_reason": "no_snapshot",
        }
    snap_ts, bid, ask = hit
    return {
        "token_key": tk, "ts_s": ts, "book_ts_ms": snap_ts * 1000, "book_age_s": float(ts - snap_ts),
        "bid": bid, "ask": ask, "bid_size": 10.0, "ask_size": 10.0, "micro_minus_mid": 0.0,
        "ofi": None, "ask_depth_usd": 50.0, "book_null_reason": None,
    }


def _events(rows: list[dict[str, Any]]) -> pl.DataFrame:
    base = {
        "month": MONTH, "wallet": "w1", "match_key": MATCH, "league": "EPL", "entry_price": 0.5,
        "size_usd": 10.0, "p_skilled": 0.9, "own_edge_shrunk": 0.1, "is_skilled": True, "is_placebo": False,
        "phase": "in_play", "secs_to_kickoff": -1800, "goal_diff": 0, "price_band": "mid", "y": 1.0,
    }
    return pl.DataFrame([{**base, **r} for r in rows], schema=C.SKILL_EVENT_SCHEMA)


def _match_events(goals: list[tuple[int, bool, int, int]]) -> pl.DataFrame:
    """goals: (visible_ts_s, is_home, home_score_after, away_score_after) for kind goal."""

    rows = []
    for seq, (vis, is_home, hs, aws) in enumerate(goals):
        rows.append(
            {
                "match_key": MATCH,
                "event_ts_s": vis,
                "visible_ts_s": vis,
                "kind": "goal",
                "is_home": is_home,
                "home_score": hs,
                "away_score": aws,
            }
        )
    return pl.DataFrame(rows, schema=C.MATCH_EVENTS_SCHEMA)


def _legs_snaps(ts: int, home: float = 0.5, draw: float = 0.25, away: float = 0.25) -> dict[str, list]:
    """Fresh leg books (half-spread 0.005) from ``ts`` on."""

    def book(p: float) -> tuple[int, float, float]:
        return (ts, p - 0.005, p + 0.005)

    return {
        HOME_YES: [book(home)],
        DRAW_YES: [book(draw)],
        AWAY_YES: [book(away)],
    }


def _run(events: pl.DataFrame, *, snaps, prints, match_events, lag_s: int = 0):
    quotes_fn, micro_fn = _books(snaps)
    return MP.build_picture_month(
        events,
        MONTH,
        lag_s=lag_s,
        tokens=_tokens(),
        spine=_spine(prints),
        match_events=match_events,
        covered=pl.DataFrame({"match_key": [MATCH]}),
        quotes_fn=quotes_fn,
        micro_fn=micro_fn,
    )


def _row(df: pl.DataFrame, label: str) -> dict[str, Any]:
    hit = df.filter(pl.col("delay_label") == label)
    assert hit.height == 1, f"expected one {label!r} row, got {hit.height}"
    return hit.row(0, named=True)


# ---------------------------------------------------------------------------
# moment_type
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("n", "ratio", "expected"),
    [
        (0, None, "quiet"),
        (0, float("nan"), "quiet"),
        (0, C.CROWD_INTENSITY_RATIO - 1e-9, "quiet"),
        (0, C.CROWD_INTENSITY_RATIO, "crowd"),
        (0, 12.0, "crowd"),
        (1, None, "news"),
        (2, 0.0, "news"),
        (1, 50.0, "news"),
    ],
)
def test_moment_type_cases(n: int, ratio: float | None, expected: str) -> None:
    got = MP.moment_type(n, ratio)
    assert got == expected
    assert got in C.MOMENT_TYPES


def test_moment_type_never_crowd_without_intensity() -> None:
    assert MP.moment_type(0, None) == "quiet"


# ---------------------------------------------------------------------------
# build_picture_month
# ---------------------------------------------------------------------------


def _pre_match_fixture():
    ev = _events(
        [
            {
                "event_id": "e-yes", "token_key": HOME_YES, "t0_s": T_PRE, "phase": "pre_match",
                "secs_to_kickoff": KICKOFF - T_PRE, "y": 1.0,
            },
            {
                "event_id": "e-no", "token_key": HOME_NO, "t0_s": T_PRE, "phase": "pre_match",
                "secs_to_kickoff": KICKOFF - T_PRE, "y": 0.0,
            },
        ]
    )
    snaps = {**_legs_snaps(T_PRE - 30), HOME_NO: [(T_PRE - 30, 0.49, 0.51)]}
    prints = [
        (HOME_YES, T_PRE - 30, 0.50, 1),
        (HOME_YES, KICKOFF + 5, 0.56, 2),
    ]
    return ev, snaps, prints


def test_schema_and_row_layout_pre_match() -> None:
    ev, snaps, prints = _pre_match_fixture()
    out = _run(ev, snaps=snaps, prints=prints, match_events=_match_events([]))
    C.check_schema(out, C.PICTURE_SCHEMA)
    labels = out.filter(pl.col("event_id") == "e-yes")["delay_label"].to_list()
    assert labels == ["1", "5", "15", "30", "60", "300", "900", "kickoff"]
    kick = _row(out.filter(pl.col("event_id") == "e-yes"), "kickoff")
    assert kick["delay_s"] == KICKOFF - T_PRE
    assert kick["t_s"] == KICKOFF


def test_pre_match_clock_drift_is_exactly_zero_and_no_news() -> None:
    ev, snaps, prints = _pre_match_fixture()
    out = _run(ev, snaps=snaps, prints=prints, match_events=_match_events([]))
    pre_kickoff = out.filter(pl.col("t_s") <= KICKOFF)
    assert pre_kickoff.height > 0
    for row in pre_kickoff.iter_rows(named=True):
        if row["fair_before"] is None:
            continue
        assert row["clock_drift"] == 0.0, row  # no play clock before kickoff
        assert row["news_jump"] == 0.0, row
    # Rows whose window crosses kickoff do drift (the play clock starts), and have no news.
    crossing = out.filter(pl.col("t_s") > KICKOFF).filter(pl.col("fair_before").is_not_null())
    assert crossing.height > 0
    assert all(r["news_jump"] == 0.0 for r in crossing.iter_rows(named=True))
    assert any(r["clock_drift"] != 0.0 for r in crossing.iter_rows(named=True))


def test_identity_holds_where_non_null() -> None:
    ev, snaps, prints = _pre_match_fixture()
    out = _run(ev, snaps=snaps, prints=prints, match_events=_match_events([]))
    checked = 0
    for r in out.iter_rows(named=True):
        parts = [r["clock_drift"], r["news_jump"], r["footprint"], r["residual"]]
        if r["price_before"] is None or r["price_at"] is None or any(p is None for p in parts):
            continue
        move = r["price_at"] - r["price_before"]
        assert move == pytest.approx(sum(parts), abs=1e-12)
        checked += 1
    assert checked > 0


def test_no_token_is_complement_of_yes_leg() -> None:
    """A NO event is priced on the token scale 1 - YES leg price; drift and move flip sign."""

    ev = _events([
        {"event_id": "e-yes", "token_key": HOME_YES, "t0_s": T_PLAY, "secs_to_kickoff": -1800, "y": 1.0},
        {"event_id": "e-no", "token_key": HOME_NO, "t0_s": T_PLAY, "secs_to_kickoff": -1800, "y": 0.0},
    ])
    snaps = {**_legs_snaps(T_PLAY - 30), HOME_NO: [(T_PLAY - 30, 0.49, 0.51)]}
    prints = [(HOME_YES, T_PLAY - 30, 0.50, 1), (HOME_YES, T_PLAY + 100, 0.55, 2)]
    out = _run(ev, snaps=snaps, prints=prints, match_events=_match_events([]))
    for label in ("1", "300"):
        y = _row(out.filter(pl.col("event_id") == "e-yes"), label)
        n = _row(out.filter(pl.col("event_id") == "e-no"), label)
        assert y["price_before"] + n["price_before"] == pytest.approx(1.0, abs=1e-12)
        assert y["fair_before"] + n["fair_before"] == pytest.approx(1.0, abs=1e-12)
        assert y["clock_drift"] + n["clock_drift"] == pytest.approx(0.0, abs=1e-12)
        assert (y["price_at"] - y["price_before"]) + (n["price_at"] - n["price_before"]) == pytest.approx(
            0.0, abs=1e-12
        )
    assert out.filter(pl.col("event_id") == "e-yes").height == 7  # in play: no kickoff row


def test_in_play_goal_produces_positive_news_jump_for_home_yes() -> None:
    goal_t = T_PLAY + 200  # visible at lag 0 before t0+300
    ev = _events([
        {"event_id": "e-yes", "token_key": HOME_YES, "t0_s": T_PLAY, "secs_to_kickoff": -1800, "y": 1.0},
        {"event_id": "e-no", "token_key": HOME_NO, "t0_s": T_PLAY, "secs_to_kickoff": -1800, "y": 0.0},
    ])
    snaps = {**_legs_snaps(T_PLAY - 30), HOME_NO: [(T_PLAY - 30, 0.49, 0.51)]}
    prints = [(HOME_YES, T_PLAY - 30, 0.50, 1), (HOME_YES, T_PLAY + 1, 0.51, 2)]
    me = _match_events([(goal_t, True, 1, 0)])
    out = _run(ev, snaps=snaps, prints=prints, match_events=me, lag_s=0)
    yes300 = _row(out.filter(pl.col("event_id") == "e-yes"), "300")
    no300 = _row(out.filter(pl.col("event_id") == "e-no"), "300")
    assert yes300["news_jump"] is not None and yes300["news_jump"] > 0.0
    assert no300["news_jump"] is not None and no300["news_jump"] < 0.0
    assert yes300["n_news_events"] == 1
    assert yes300["moment_type"] == "news"
    # A 1-second window cannot contain the goal.
    yes1 = _row(out.filter(pl.col("event_id") == "e-yes"), "1")
    assert yes1["news_jump"] == 0.0
    assert yes1["n_news_events"] == 0


def test_goal_beyond_t_s_under_lag_gives_no_news_jump(tmp_path: Path) -> None:
    """Writes a tiny ESPN parquet and loads it through the real ``load_match_events`` with a lag."""

    goal_wall = T_PLAY + 200
    src = tmp_path / "match_events.parquet"
    pl.DataFrame(
        {
            "match_key": [MATCH],
            "sequence": [1],
            "event_type": ["goal"],
            "is_home": [True],
            "wallclock_utc": [datetime.fromtimestamp(goal_wall, tz=timezone.utc)],
        }
    ).with_columns(pl.col("wallclock_utc").cast(pl.Datetime("us", "UTC"))).write_parquet(src)
    ev = _events([{"event_id": "e-yes", "token_key": HOME_YES, "t0_s": T_PLAY, "secs_to_kickoff": -1800, "y": 1.0}])
    snaps = {**_legs_snaps(T_PLAY - 30)}
    prints = [(HOME_YES, T_PLAY - 30, 0.50, 1)]

    lagged = ME.load_match_events(src, lag_s=600)  # visible at goal_wall + 600 = t0 + 800
    out = _run(ev, snaps=snaps, prints=prints, match_events=lagged, lag_s=600)
    assert _row(out.filter(pl.col("event_id") == "e-yes"), "300")["news_jump"] == 0.0
    assert _row(out.filter(pl.col("event_id") == "e-yes"), "300")["n_news_events"] == 0
    beyond = _row(out.filter(pl.col("event_id") == "e-yes"), "900")
    assert beyond["news_jump"] > 0.0
    assert beyond["n_news_events"] == 1


def test_missing_leg_price_gives_null_fair_not_zero() -> None:
    ev = _events([{"event_id": "e1", "token_key": HOME_YES, "t0_s": T_PLAY, "secs_to_kickoff": -1800}])
    snaps = {HOME_YES: [(T_PLAY - 30, 0.49, 0.51)]}  # draw and away never quoted, no prints
    prints = [(HOME_YES, T_PLAY - 30, 0.50, 1)]
    out = _run(ev, snaps=snaps, prints=prints, match_events=_match_events([]))
    for row in out.iter_rows(named=True):
        assert row["fair_before"] is None
        assert row["fair_at"] is None
        assert row["clock_drift"] is None
        assert row["news_jump"] is None
        assert row["residual"] is None


def test_stale_book_nulls_condition_fields_fresh_book_keeps_them() -> None:
    ev = _events([{"event_id": "e1", "token_key": HOME_YES, "t0_s": T_PLAY, "secs_to_kickoff": -1800}])
    snaps = {**_legs_snaps(T_PLAY - 30), HOME_YES: [(T_PLAY - 30, 0.49, 0.51)]}
    # A taker print after the snapshot ends the quiet window: the book is stale at age 330 s.
    prints = [(HOME_YES, T_PLAY - 30, 0.50, 1), (HOME_YES, T_PLAY + 100, 0.50, 2)]
    out = _run(ev, snaps=snaps, prints=prints, match_events=_match_events([]))
    fresh = _row(out, "1")  # book age 31 s at t_s = t0 + 1: within FRESH_BOOK_S
    stale = _row(out, "300")  # book age 330 s, and a print happened after the snapshot
    assert fresh["spread"] == pytest.approx(0.02, abs=1e-12)
    assert fresh["ask_depth_usd"] == pytest.approx(50.0)
    assert fresh["micro_minus_mid"] == pytest.approx(0.0)
    assert stale["spread"] is None
    assert stale["ask_depth_usd"] is None
    assert stale["ofi"] is None
    assert stale["micro_minus_mid"] is None
    # The stale book is not used for the price either: the last print before t_s is.
    assert stale["price_source"] == "last_print"
    assert stale["price_at"] == pytest.approx(0.50, abs=1e-12)
    # book_age_s is always the snapshot age, even when the book is not used.
    assert stale["book_age_s"] == pytest.approx(330.0, abs=1e-9)


def test_gap_left_uses_settlement_and_is_null_when_unresolved() -> None:
    ev = _events([
        {"event_id": "won", "token_key": HOME_YES, "t0_s": T_PLAY, "secs_to_kickoff": -1800, "y": 1.0},
        {"event_id": "open", "token_key": HOME_YES, "t0_s": T_PLAY, "secs_to_kickoff": -1800, "y": None},
    ])
    snaps = {**_legs_snaps(T_PLAY - 30), HOME_YES: [(T_PLAY - 30, 0.49, 0.51)]}
    prints = [(HOME_YES, T_PLAY - 30, 0.50, 1)]
    out = _run(ev, snaps=snaps, prints=prints, match_events=_match_events([]))
    won = _row(out.filter(pl.col("event_id") == "won"), "1")
    open_ = _row(out.filter(pl.col("event_id") == "open"), "1")
    assert won["gap_left"] == pytest.approx(1.0 - won["price_at"], abs=1e-12)
    assert won["fair_gap"] == pytest.approx(won["fair_at"] - won["price_at"], abs=1e-12)
    assert open_["gap_left"] is None


def test_intensity_ratio_matches_definition_and_null_without_trail() -> None:
    ev = _events([{"event_id": "e1", "token_key": HOME_YES, "t0_s": T_PLAY, "secs_to_kickoff": -1800}])
    snaps = {**_legs_snaps(T_PLAY - 30), HOME_YES: [(T_PLAY - 30, 0.49, 0.51)]}
    # Prints in the 60 s before t_ref = t0+1 plus earlier ones in the trailing hour.
    t_ref = T_PLAY + 1
    last_minute = [(HOME_YES, t_ref - 1 - i, 0.50, 100 + i) for i in range(10)]
    earlier = [(HOME_YES, t_ref - 120 - 60 * i, 0.50, 200 + i) for i in range(50)]
    prints = [(HOME_YES, T_PLAY - 30, 0.50, 1), *last_minute, *earlier]
    out = _run(ev, snaps=snaps, prints=prints, match_events=_match_events([]))
    ts_all = [p[1] for p in prints]
    n60 = sum(1 for t in ts_all if t_ref - 60 <= t < t_ref)
    n3600 = sum(1 for t in ts_all if t_ref - C.INTENSITY_TRAIL_S <= t < t_ref)
    expected = n60 / (n3600 / 60.0)
    got = _row(out, "1")["intensity_ratio"]
    assert got == pytest.approx(expected, abs=1e-9)
    assert expected >= C.CROWD_INTENSITY_RATIO  # the planted burst is crowd-like
    assert _row(out, "1")["moment_type"] == "crowd"

    # Only the t0 print exists, outside the trailing window of t_s: the ratio is null, never 0.
    bare = _run(
        ev, snaps=snaps, prints=[(HOME_YES, T_PLAY - 7200, 0.50, 1)], match_events=_match_events([])
    )
    assert _row(bare, "1")["intensity_ratio"] is None
    assert _row(bare, "1")["moment_type"] == "quiet"


def test_footprint_is_own_fill_move_capped_and_sign_matched() -> None:
    ev = _events([{"event_id": "e1", "token_key": HOME_YES, "t0_s": T_PLAY, "secs_to_kickoff": -1800}])
    snaps = {**_legs_snaps(T_PLAY - 30), HOME_YES: [(T_PLAY - 30, 0.49, 0.51)]}

    # Own fill prints 0.70 at t0 (raw footprint +0.20 over the 0.50 before); the price at +300 s is
    # the last print 0.55, so the move is +0.05 and the footprint is capped to it.
    capped = [(HOME_YES, T_PLAY - 30, 0.50, 1), (HOME_YES, T_PLAY, 0.70, 2), (HOME_YES, T_PLAY + 100, 0.55, 3)]
    r = _row(_run(ev, snaps=snaps, prints=capped, match_events=_match_events([])), "300")
    assert r["price_before"] == pytest.approx(0.50, abs=1e-12)
    assert r["price_at"] == pytest.approx(0.55, abs=1e-12)
    assert r["footprint"] == pytest.approx(0.05, abs=1e-12)

    # Own fill prints 0.45 (raw −0.05) while the move is +0.05: signs differ, footprint is 0.
    opposite = [(HOME_YES, T_PLAY - 30, 0.50, 1), (HOME_YES, T_PLAY, 0.45, 2), (HOME_YES, T_PLAY + 100, 0.55, 3)]
    r2 = _row(_run(ev, snaps=snaps, prints=opposite, match_events=_match_events([])), "300")
    assert r2["footprint"] == 0.0

    # Zero move at delay 1 (book unchanged): footprint is 0, residual carries the rest.
    r3 = _row(_run(ev, snaps=snaps, prints=capped, match_events=_match_events([])), "1")
    assert r3["footprint"] == 0.0
    assert r3["residual"] is not None
    assert r3["residual"] == pytest.approx(
        (r3["price_at"] - r3["price_before"]) - r3["clock_drift"] - r3["news_jump"], abs=1e-12
    )


# ---------------------------------------------------------------------------
# Quiet-book rule (owner 2026-12-15): a snapshot older than FRESH_BOOK_S is still the live book
# while no taker print on the token happened after it, up to BOOK_QUIET_MAX_S.
# ---------------------------------------------------------------------------


def _quiet_run(*, later_print: bool):
    """One in-play event; the HOME_YES snapshot is 330 s old at delay 300 in both variants."""

    ev = _events([{"event_id": "e1", "token_key": HOME_YES, "t0_s": T_PLAY, "secs_to_kickoff": -1800}])
    snaps = {**_legs_snaps(T_PLAY - 30), HOME_YES: [(T_PLAY - 30, 0.49, 0.51)]}
    prints = [(HOME_YES, T_PLAY - 30, 0.50, 1)]
    if later_print:
        prints.append((HOME_YES, T_PLAY + 100, 0.55, 2))
    return _run(ev, snaps=snaps, prints=prints, match_events=_match_events([]))


def test_quiet_and_stale_books_at_the_same_age_differ() -> None:
    quiet = _row(_quiet_run(later_print=False), "300")
    stale = _row(_quiet_run(later_print=True), "300")
    # Same snapshot age in both variants; only the print after the snapshot differs.
    assert quiet["book_age_s"] == pytest.approx(330.0, abs=1e-9)
    assert stale["book_age_s"] == pytest.approx(330.0, abs=1e-9)
    # Quiet: the book mid prices the token and the condition fields are live.
    assert quiet["price_source"] == "book_mid_quiet"
    assert quiet["price_at"] == pytest.approx(0.50, abs=1e-12)
    assert quiet["spread"] == pytest.approx(0.02, abs=1e-12)
    assert quiet["ask_depth_usd"] == pytest.approx(50.0)
    assert quiet["micro_minus_mid"] == pytest.approx(0.0)
    # Stale: the last print prices the token and the condition fields are null.
    assert stale["price_source"] == "last_print"
    assert stale["price_at"] == pytest.approx(0.55, abs=1e-12)
    assert stale["spread"] is None
    assert stale["ask_depth_usd"] is None
    assert stale["micro_minus_mid"] is None


def test_fresh_book_is_labelled_book_mid() -> None:
    fresh = _row(_quiet_run(later_print=False), "1")  # age 31 s
    assert fresh["price_source"] == "book_mid"
    assert fresh["price_at"] == pytest.approx(0.50, abs=1e-12)
    assert fresh["spread"] == pytest.approx(0.02, abs=1e-12)


@pytest.mark.parametrize(
    ("age_s", "source"),
    [(C.BOOK_QUIET_MAX_S, "book_mid_quiet"), (C.BOOK_QUIET_MAX_S + 1, "last_print")],
)
def test_quiet_window_is_inclusive_at_book_quiet_max(age_s: int, source: str) -> None:
    ev = _events([{"event_id": "e1", "token_key": HOME_YES, "t0_s": T_PLAY, "secs_to_kickoff": -1800}])
    snap_ts = T_PLAY + 300 - age_s
    snaps = {HOME_YES: [(snap_ts, 0.49, 0.51)]}
    prints = [(HOME_YES, snap_ts, 0.50, 1)]  # the last print is the snapshot's own trade: no later print
    out = _run(ev, snaps=snaps, prints=prints, match_events=_match_events([]))
    r = _row(out, "300")
    assert r["book_age_s"] == pytest.approx(float(age_s), abs=1e-9)
    assert r["price_source"] == source
    assert r["price_at"] == pytest.approx(0.50, abs=1e-12)


def test_no_book_and_no_print_gives_source_none_and_null_price() -> None:
    ev = _events([{"event_id": "e1", "token_key": HOME_YES, "t0_s": T_PLAY, "secs_to_kickoff": -1800}])
    out = _run(ev, snaps={}, prints=[], match_events=_match_events([]))
    r = _row(out, "300")
    assert r["price_source"] == "none"
    assert r["price_at"] is None
    assert r["book_age_s"] is None
    assert r["spread"] is None
