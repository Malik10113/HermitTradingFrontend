"""edge2 round-4 popular-side sentiment tests (atom-owned; keep the import smoke test).

Synthetic entry frames only: nothing here reads the network, the sibling repo or var/."""

from __future__ import annotations

import datetime as dt
import math

import polars as pl

from backend.data.challenge.edge2 import sentiment
from backend.data.challenge.edge2.contracts import (
    ENTRY_SCHEMA,
    ESTIMATE_SCHEMA,
    SNAPSHOT_SCHEMA,
    TOKEN_SCHEMA,
    Inputs,
)

KICKOFF = dt.datetime(2025, 3, 1, 12, 0, tzinfo=dt.UTC)
SUPPORT_START = dt.datetime(2025, 3, 1, 9, 0, tzinfo=dt.UTC)


def test_sentiment_imports():
    assert sentiment.__doc__
    assert [m.name for m in sentiment.METHODS] == ["popular_side"]
    assert all(m.phase == "pre_match" for m in sentiment.METHODS)


def _at(hh: int, mm: int, ss: int = 0) -> dt.datetime:
    return dt.datetime(2025, 3, 1, hh, mm, ss, tzinfo=dt.UTC)


def _row(match: str, leg: str, token: str, ts: dt.datetime, *, price: float = 0.40,
         outcome: float = 1.0, kickoff: float | None = 0.50) -> dict:
    minute = (ts - KICKOFF).total_seconds() / 60.0
    row = {c: None for c in ENTRY_SCHEMA}
    row.update({
        "match_key": match, "condition_id": f"{match}-{leg}", "token": token, "leg": leg,
        "league": "EPL", "ts": ts, "month": "2025-03",
        "phase": "pre_match" if minute < 0 else "in_play", "minute": minute,
        "price": price, "outcome": outcome, "fee": 0.05 * price * (1.0 - price),
        "kickoff_price": kickoff,
    })
    return row


def _support(match: str, leg: str, token: str, n: int, offset_s: int = 0) -> list[dict]:
    """n taker buys before any test entry (price 0.02: outside the C3 grid, counted as flow)."""
    return [_row(match, leg, token, SUPPORT_START + dt.timedelta(seconds=offset_s + i), price=0.02)
            for i in range(n)]


def _inputs(rows: list[dict]) -> Inputs:
    return Inputs(
        entries=pl.DataFrame(rows, schema=ENTRY_SCHEMA),
        tokens=pl.DataFrame(schema=TOKEN_SCHEMA),
        snapshots=pl.DataFrame(schema=SNAPSHOT_SCHEMA),
    )


def _scenario(match: str, n_own: int, n_other: int, *, leg: str = "home",
              outcome: float = 1.0) -> list[dict]:
    """Support for ``leg`` (YES buys on it) and for the opposite leg, then the entry itself: a YES
    buy on ``leg`` at 11:30 at price 0.40 (in the 0.35-0.50 band, pre-match, minute -30)."""
    opp = "away" if leg == "home" else "home"
    rows = _support(match, leg, "YES", n_own) + _support(match, opp, "YES", n_other)
    rows.append(_row(match, leg, "YES", _at(11, 30), outcome=outcome))
    return rows


def _entry_rows(out: pl.DataFrame, ts: dt.datetime = _at(11, 30)) -> pl.DataFrame:
    return out.filter(pl.col("ts") == ts)


def _popular(rows: list[dict]) -> pl.DataFrame:
    return sentiment._popular_rows(_inputs(rows))


def test_fit_returns_none():
    assert sentiment._fit(_inputs([]), {}) is None


def test_counts_exclude_the_entry_later_and_same_time_prints_and_include_opponent_no():
    match = "epl-a-b-2025-03-01"
    rows = [
        _row(match, "home", "YES", _at(11, 0), price=0.02),   # counted: own
        _row(match, "home", "YES", _at(11, 30), price=0.02),  # same ts as the entry: excluded
        _row(match, "home", "YES", _at(11, 45), price=0.02),  # later: excluded
        _row(match, "away", "NO", _at(11, 15), price=0.02),   # NO on away backs home: own
        _row(match, "away", "YES", _at(11, 20), price=0.02),  # YES on away: other
        _row(match, "home", "NO", _at(11, 10), price=0.02),   # NO on home backs away: other
        _row(match, "draw", "YES", _at(11, 5), price=0.02),   # draw: no fans, excluded
        _row(match, "home", "YES", _at(11, 30)),              # the entry
    ]
    out = _popular(rows)
    e = _entry_rows(out)
    assert e.height == 1
    assert e["n_own"][0] == 2 and e["n_other"][0] == 2  # not 3 (self/later), not 4 (draw)
    assert "draw" not in out["leg"].to_list()


def test_away_entry_counts_the_home_no_as_its_own_support():
    match = "epl-a-b-2025-03-01"
    rows = [
        _row(match, "home", "NO", _at(11, 10), price=0.02),   # NO on home backs away: own
        _row(match, "home", "YES", _at(11, 20), price=0.02),  # YES on home: other
        _row(match, "away", "YES", _at(11, 30)),
    ]
    e = _entry_rows(_popular(rows))
    assert e["n_own"][0] == 1 and e["n_other"][0] == 1


def test_thin_below_twenty_and_not_thin_at_twenty():
    thin = _entry_rows(_popular(_scenario("m1", 10, 9)))
    assert thin["bucket"][0] == "thin" and thin["timing"][0] == "pre|popularity=thin"
    at_twenty = _entry_rows(_popular(_scenario("m2", 10, 10)))
    assert at_twenty["bucket"][0] == "neutral"  # share 0.5, so not thin


def test_bucket_boundaries_are_strict_at_sixty_and_forty_percent():
    cases = {
        (12, 8): "neutral",     # share exactly 0.6: not popular
        (13, 7): "popular",     # 0.65
        (8, 12): "neutral",     # share exactly 0.4: not unpopular
        (7, 13): "unpopular",   # 0.35
        (20, 0): "popular",
        (0, 20): "unpopular",
    }
    for i, ((own, other), want) in enumerate(cases.items()):
        got = _entry_rows(_popular(_scenario(f"b{i}", own, other)))["bucket"][0]
        assert got == want, (own, other, got)


def test_no_token_entries_are_no_token_and_not_popularity_buckets():
    match = "epl-a-b-2025-03-01"
    rows = _scenario(match, 13, 7)
    rows.append(_row(match, "home", "NO", _at(11, 32)))  # NO-token entry on home
    out = _popular(rows)
    no = out.filter(pl.col("token") == "NO")
    assert no.height == 1
    assert no["bucket"][0] == "no_token" and no["timing"][0] == "pre|popularity=no_token"
    assert set(out.filter(pl.col("token") == "YES")["bucket"].to_list()) == {"popular"}


def test_draw_entries_are_excluded_and_draw_support_does_not_count():
    match = "epl-a-b-2025-03-01"
    rows = _scenario(match, 13, 7) + [_row(match, "draw", "YES", _at(11, 35))]
    out = _popular(rows)
    assert set(out["leg"].to_list()) <= {"home", "away"}
    assert _entry_rows(out)["bucket"][0] == "popular"


def test_only_pre_match_minute_le_minus_one_is_used():
    match = "epl-a-b-2025-03-01"
    rows = _scenario(match, 13, 7) + [
        _row(match, "home", "YES", _at(11, 59, 30)),  # minute -0.5: excluded
        _row(match, "home", "YES", _at(12, 10)),      # in-play: excluded
    ]
    out = _popular(rows)
    assert sorted(out["minute"].to_list()) == [-30.0]


def test_estimate_realised_and_clv_identity_by_bucket():
    rows = _scenario("m1", 13, 7, outcome=1.0) + _scenario("m2", 13, 7, outcome=0.0)
    out = sentiment._estimate(None, _inputs(rows), {})
    assert out.schema == pl.Schema(ESTIMATE_SCHEMA)
    timing = "pre|popularity=popular"
    real = out.filter((pl.col("estimand") == "popular_side_realised")
                      & (pl.col("timing") == timing) & (pl.col("price_band") == "0.35-0.50"))
    assert real.height == 1
    assert real["n_entries"][0] == 2 and real["n_matches"][0] == 2
    # per share: 1 - 0.40 - 0.012 = 0.588 and 0 - 0.40 - 0.012 = -0.412; mean 0.088, se 0.5
    assert math.isclose(real["edge"][0], 0.088, abs_tol=1e-9)
    assert math.isclose(real["se"][0], 0.5, abs_tol=1e-9)
    clv = out.filter((pl.col("estimand") == "popular_side_clv_identity")
                     & (pl.col("timing") == timing))
    # kickoff 0.50 - 0.40 - 0.012 = 0.088 for both matches: no spread, so se = 0
    assert clv.height == 1 and math.isclose(clv["edge"][0], 0.088, abs_tol=1e-9)
    assert clv["se"][0] == 0.0


def test_empty_input_gives_typed_empty_estimates():
    out = sentiment._estimate(None, _inputs([]), {})
    assert out.height == 0 and out.columns == list(ESTIMATE_SCHEMA)
