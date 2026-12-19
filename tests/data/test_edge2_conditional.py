"""edge2 round-1 conditional tests (atom-owned; extend, do not delete the import smoke test).

Synthetic frames only: no network, no sibling repo, no var/.
"""

import datetime as dt
import math

import polars as pl
import pytest

from backend.data.challenge.edge2 import conditional
from backend.data.challenge.edge2.contracts import ENTRY_SCHEMA, ESTIMATE_SCHEMA, EVENT_SCHEMA, SNAPSHOT_SCHEMA, TOKEN_SCHEMA, Inputs

UTC = dt.timezone.utc
K0 = dt.datetime(2025, 3, 1, 15, 0, tzinfo=UTC)  # kickoff of the fixture matches


def _fee(p: float) -> float:
    return 0.05 * p * (1 - p)


def _entry(**kw) -> dict:
    base = {
        "match_key": "m1", "condition_id": "c1", "token": "YES", "leg": "home", "league": "EPL",
        "ts": K0 - dt.timedelta(minutes=30), "month": "2025-03", "phase": "pre_match", "minute": -30.0,
        "price": 0.40, "outcome": 1.0, "fee": _fee(0.40), "kickoff_price": None,
        "ref_price_2": None, "ref_price_5": None, "ref_price_10": None,
        "home_score": None, "away_score": None, "price_band": None, "timing": None,
    }
    base.update(kw)
    return base


def _entries(rows: list[dict]) -> pl.DataFrame:
    return pl.DataFrame(rows, schema=ENTRY_SCHEMA)


def _events(rows: list[dict]) -> pl.DataFrame:
    base = {"match_key": "m1", "event_ts_s": 0, "minute": 0.0, "kind": "goal", "is_home": True,
            "home_score": 0, "away_score": 0}
    return pl.DataFrame([{**base, **r} for r in rows], schema=EVENT_SCHEMA)


def _inputs(entries: pl.DataFrame, events: pl.DataFrame | None = None) -> Inputs:
    return Inputs(entries=entries, tokens=pl.DataFrame(schema=TOKEN_SCHEMA),
                  snapshots=pl.DataFrame(schema=SNAPSHOT_SCHEMA), events=events)


def _run(name: str, inputs: Inputs, **cfg) -> pl.DataFrame:
    m = next(x for x in conditional.METHODS if x.name == name)
    state = m.fit(inputs, {})
    return m.estimate(state, inputs, dict(cfg))


def _cell(out: pl.DataFrame, estimand: str, band: str, timing: str) -> dict:
    sel = out.filter((pl.col("estimand") == estimand) & (pl.col("price_band") == band)
                     & (pl.col("timing") == timing))
    assert sel.height == 1, (estimand, band, timing, out.to_dicts())
    return sel.row(0, named=True)


def test_conditional_imports():
    assert conditional.__doc__


def test_methods_unique_and_specs():
    names = [m.name for m in conditional.METHODS]
    assert len(set(names)) == len(names) == 4
    by = {m.name: m for m in conditional.METHODS}
    assert by["side_split"].phase == "both" and by["side_split"].needs == ()
    assert by["leg_split"].phase == "both" and by["leg_split"].needs == ()
    assert by["trend_fade"].phase == "pre_match" and by["trend_fade"].needs == ()
    assert by["late_favourite"].phase == "in_play" and by["late_favourite"].needs == ("events",)


def test_empty_inputs_give_empty_schema_frames():
    inp = _inputs(pl.DataFrame(schema=ENTRY_SCHEMA))
    for m in conditional.METHODS:
        out = _run(m.name, inp)
        assert out.height == 0 and out.schema == pl.Schema(ESTIMATE_SCHEMA)


# Fixture for side/leg: match A (kickoff row prices), match B.
#   A1 YES home 0.40 out 1 ko 0.45 | A2 NO away 0.30 out 0 ko 0.28
#   B1 YES home 0.60 out 0 ko None | B2 YES home 0.40 out 0 ko 0.42
def _two_match_pre() -> list[dict]:
    return [
        _entry(match_key="A", token="YES", leg="home", price=0.40, outcome=1.0, fee=_fee(0.40), kickoff_price=0.45),
        _entry(match_key="A", token="NO", leg="away", price=0.30, outcome=0.0, fee=_fee(0.30), kickoff_price=0.28),
        _entry(match_key="B", token="YES", leg="home", price=0.60, outcome=0.0, fee=_fee(0.60), kickoff_price=None),
        _entry(match_key="B", token="YES", leg="home", price=0.40, outcome=0.0, fee=_fee(0.40), kickoff_price=0.42),
    ]


def test_side_split_cells_realised_and_clv_identity():
    out = _run("side_split", _inputs(_entries(_two_match_pre())))
    assert out.height == 5  # 3 realised cells + 2 clv cells (the 0.50-0.65 cell has no kickoff price)
    assert out.schema == pl.Schema(ESTIMATE_SCHEMA)
    assert set(out["estimand"].to_list()) == {"side_split_realised", "side_split_clv_identity"}

    yes40 = _cell(out, "side_split_realised", "0.35-0.50", "pre|side=YES")
    # A1 edge = 1 - 0.40 - 0.012 = 0.588 ; B2 edge = 0 - 0.40 - 0.012 = -0.412 ; match-weighted mean
    assert yes40["n_entries"] == 2 and yes40["n_matches"] == 2
    assert yes40["edge"] == pytest.approx((0.588 + -0.412) / 2)
    clv40 = _cell(out, "side_split_clv_identity", "0.35-0.50", "pre|side=YES")
    # A1 clv = 0.45 - 0.40 - 0.012 = 0.038 ; B2 clv = 0.42 - 0.40 - 0.012 = 0.008
    assert clv40["edge"] == pytest.approx((0.038 + 0.008) / 2)
    assert clv40["n_entries"] == 2

    no30 = _cell(out, "side_split_realised", "0.25-0.35", "pre|side=NO")
    # A2 edge = 0 - 0.30 - 0.0105 = -0.3105
    assert no30["edge"] == pytest.approx(-0.3105) and no30["n_matches"] == 1
    assert no30["se"] is None  # one cluster: se undefined -> null
    assert _cell(out, "side_split_clv_identity", "0.25-0.35", "pre|side=NO")["edge"] == pytest.approx(0.28 - 0.30 - 0.0105)

    b60 = _cell(out, "side_split_realised", "0.50-0.65", "pre|side=YES")
    assert b60["edge"] == pytest.approx(0 - 0.60 - 0.012)
    assert out.filter((pl.col("estimand") == "side_split_clv_identity") & (pl.col("price_band") == "0.50-0.65")).height == 0


def test_side_split_inplay_has_realised_only_and_coarse_timing():
    rows = _two_match_pre() + [
        _entry(match_key="A", token="NO", leg="home", phase="in_play", minute=35.0, price=0.70,
               outcome=1.0, fee=_fee(0.70), kickoff_price=0.45, ts=K0 + dt.timedelta(minutes=35)),
    ]
    out = _run("side_split", _inputs(_entries(rows)))
    inplay = _cell(out, "side_split_realised", "0.65-0.75", "inplay|side=NO")
    assert inplay["edge"] == pytest.approx(1 - 0.70 - _fee(0.70))
    # no clv row for in-play: kickoff_price on an in-play row is not a pre-match identity
    assert out.filter((pl.col("timing") == "inplay|side=NO") & (pl.col("estimand") == "side_split_clv_identity")).height == 0


def test_leg_split_tags_legs_and_drops_null_leg():
    rows = [
        _entry(leg="home", price=0.40, outcome=1.0, fee=_fee(0.40)),
        _entry(match_key="B", leg="draw", price=0.30, outcome=0.0, fee=_fee(0.30)),
        _entry(match_key="C", leg=None, price=0.30, outcome=0.0, fee=_fee(0.30)),
        _entry(match_key="D", leg="away", phase="in_play", minute=70.0, price=0.80, outcome=1.0,
               fee=_fee(0.80), ts=K0 + dt.timedelta(minutes=70)),
    ]
    out = _run("leg_split", _inputs(_entries(rows)))
    assert set(out["timing"].to_list()) == {"pre|leg=home", "pre|leg=draw", "inplay|leg=away"}
    assert out.filter(pl.col("timing").str.contains("None")).height == 0
    assert _cell(out, "leg_split_realised", "0.25-0.35", "pre|leg=draw")["edge"] == pytest.approx(0 - 0.30 - _fee(0.30))


def _trend_fixture() -> list[dict]:
    # condition c1 / YES, taker prices at 12:00, 12:10, 12:20, 12:30, 12:40 (UTC, 1 Mar 2025).
    t = lambda hh, mm: dt.datetime(2025, 3, 1, hh, mm, tzinfo=UTC)  # noqa: E731
    specs = [(t(12, 0), 0.50, "a"), (t(12, 10), 0.50, "b"), (t(12, 20), 0.50, "c"),
             (t(12, 30), 0.56, "d"), (t(12, 40), 0.44, "e")]
    out = []
    for ts, p, mk in specs:
        out.append(_entry(match_key="m1", condition_id="c1", token="YES", ts=ts, price=p,
                          fee=_fee(p), month="2025-03", minute=(ts - K0).total_seconds() / 60.0,
                          outcome=0.0))
    return out


def test_trend_fade_buckets_exclude_self_and_need_three_priors():
    out = _run("trend_fade", _inputs(_entries(_trend_fixture())))
    # 12:00, 12:10, 12:20 -> fewer than 3 OTHER priors (the 12:20 entry must not count itself) -> none
    # 12:30 (0.56): priors 0.50 x3 -> trend +0.06 -> up
    # 12:40 (0.44): priors 0.50, 0.50, 0.50, 0.56 -> median 0.50 -> trend -0.06 -> down
    assert set(out["timing"].to_list()) == {"pre|trend=none", "pre|trend=up", "pre|trend=down"}
    none_50 = _cell(out, "trend_fade_realised", "0.50-0.65", "pre|trend=none")
    assert none_50["n_entries"] == 3
    up = _cell(out, "trend_fade_realised", "0.50-0.65", "pre|trend=up")
    assert up["n_entries"] == 1 and up["edge"] == pytest.approx(0 - 0.56 - _fee(0.56))
    down = _cell(out, "trend_fade_realised", "0.35-0.50", "pre|trend=down")
    assert down["edge"] == pytest.approx(0 - 0.44 - _fee(0.44))


def test_trend_fade_window_is_closed_at_sixty_minutes_and_flat_band():
    t = lambda hh, mm: dt.datetime(2025, 3, 1, hh, mm, tzinfo=UTC)  # noqa: E731
    # priors at 11:30 (exactly 60 min before 12:30: included), 11:45, 12:00 -> 3 priors at 0.50.
    # the 12:30 entry at 0.52 has trend +0.02 exactly -> "flat" (band is strict); at 0.53 -> "up".
    def rows(last_price):
        base = [(t(11, 30), 0.50), (t(11, 45), 0.50), (t(12, 0), 0.50), (t(12, 30), last_price)]
        return _entries([_entry(match_key="m2", condition_id="c2", token="NO", ts=ts, price=p,
                                fee=_fee(p), month="2025-03", minute=(ts - K0).total_seconds() / 60.0)
                         for ts, p in base])

    flat = _run("trend_fade", _inputs(rows(0.52)))
    assert _cell(flat, "trend_fade_realised", "0.50-0.65", "pre|trend=flat")["n_entries"] == 1
    up = _run("trend_fade", _inputs(rows(0.53)))
    assert _cell(up, "trend_fade_realised", "0.50-0.65", "pre|trend=up")["n_entries"] == 1


def test_trend_fade_excludes_prior_outside_sixty_minutes():
    t = lambda hh, mm: dt.datetime(2025, 3, 1, hh, mm, tzinfo=UTC)  # noqa: E731
    # 11:29 is 61 min before 12:30: outside the window, so only 2 priors -> none.
    base = [(t(11, 29), 0.50), (t(11, 45), 0.50), (t(12, 0), 0.50), (t(12, 30), 0.60)]
    ent = _entries([_entry(match_key="m3", condition_id="c3", token="YES", ts=ts, price=p,
                           fee=_fee(p), month="2025-03", minute=(ts - K0).total_seconds() / 60.0)
                    for ts, p in base])
    out = _run("trend_fade", _inputs(ent))
    assert out.filter((pl.col("timing") == "pre|trend=up") | (pl.col("timing") == "pre|trend=down")).height == 0
    # every entry has < 3 priors: 11:29 is outside the 60-min window for the 12:30 entry
    assert _cell(out, "trend_fade_realised", "0.50-0.65", "pre|trend=none")["n_entries"] == 4


def test_late_favourite_feature_boundaries():
    m1 = dict(match_key="M1", condition_id="cm1", token="YES", phase="in_play")
    m2 = dict(match_key="M2", condition_id="cm2", token="YES", phase="in_play")
    m3 = dict(match_key="M3", condition_id="cm3", token="YES", phase="in_play")
    m4 = dict(match_key="M4", condition_id="cm4", token="YES", phase="in_play")

    def ip(base, minute, price, outcome=1.0):
        return _entry(**base, minute=minute, price=price, outcome=outcome, fee=_fee(price),
                      ts=K0 + dt.timedelta(minutes=minute))

    rows = [
        ip(m1, 80.0, 0.80),                 # clean: goal at 70' is 10 min before ts
        ip(m1, 60.0, 0.80),                 # clean: minute 60 is included, nothing before it in the window
        ip(m1, 71.0, 0.80),                 # near_event: goal at 70' is 60 s before ts
        ip(m1, 75.0, 0.80),                 # near_event: goal exactly 300 s before ts (window is closed)
        ip(m1, 59.9, 0.80),                 # excluded: minute < 60
        ip(m2, 80.0, 0.80),                 # uncovered: no event rows at all
        ip(m2, 80.0, 0.95),                 # excluded: price >= 0.95
        ip(m3, 80.0, 0.75, outcome=0.0),   # clean: halftime is not a hazard event; price 0.75 included
        ip(m4, 80.0, 0.80),                 # near_event: events without a kickoff row (not covered)
    ]
    ev = _events([
        {"match_key": "M1", "event_ts_s": int((K0 + dt.timedelta(minutes=70)).timestamp()),
         "minute": 70.0, "kind": "goal", "is_home": True, "home_score": 1, "away_score": 0},
        {"match_key": "M1", "event_ts_s": int(K0.timestamp()), "minute": 0.0, "kind": "kickoff",
         "is_home": None, "home_score": 0, "away_score": 0},
        {"match_key": "M3", "event_ts_s": int(K0.timestamp()), "minute": 0.0, "kind": "kickoff",
         "is_home": None, "home_score": 0, "away_score": 0},
        {"match_key": "M3", "event_ts_s": int((K0 + dt.timedelta(minutes=45)).timestamp()), "minute": 45.0,
         "kind": "halftime", "is_home": None, "home_score": 0, "away_score": 0},
        {"match_key": "M4", "event_ts_s": int((K0 + dt.timedelta(minutes=70)).timestamp()), "minute": 70.0,
         "kind": "goal", "is_home": False, "home_score": 0, "away_score": 1},
    ])
    out = _run("late_favourite", _inputs(_entries(rows), ev))
    assert set(out["timing"].to_list()) == {
        "inplay|event_window=clean", "inplay|event_window=near_event", "inplay|event_window=uncovered"}
    clean = _cell(out, "late_favourite_realised", "0.75-0.85", "inplay|event_window=clean")
    # M1 (two entries, mean .192 each) and M3 (.75 entry): edges .8-free: 1-.8-.008=.192 ; 0-.75-.009375
    assert clean["n_entries"] == 3 and clean["n_matches"] == 2
    assert clean["edge"] == pytest.approx((0.192 + (0 - 0.75 - _fee(0.75))) / 2)
    near = _cell(out, "late_favourite_realised", "0.75-0.85", "inplay|event_window=near_event")
    assert near["n_entries"] == 3 and near["n_matches"] == 2  # M1@71, M1@75, M4@80
    unc = _cell(out, "late_favourite_realised", "0.75-0.85", "inplay|event_window=uncovered")
    assert unc["n_entries"] == 1 and unc["n_matches"] == 1
    assert out.filter(pl.col("price_band") == "0.85-0.95").height == 0


def test_late_favourite_without_events_frame_is_uncovered():
    rows = [_entry(phase="in_play", minute=80.0, price=0.80, outcome=0.0, fee=_fee(0.80),
                   ts=K0 + dt.timedelta(minutes=80))]
    out = _run("late_favourite", _inputs(_entries(rows), None))
    assert _cell(out, "late_favourite_realised", "0.75-0.85", "inplay|event_window=uncovered")["n_entries"] == 1


def test_pre_match_rows_emit_both_estimands_and_schema():
    out = _run("side_split", _inputs(_entries(_two_match_pre())))
    assert out.schema == pl.Schema(ESTIMATE_SCHEMA)
    pre_timings = out.filter(pl.col("estimand") == "side_split_clv_identity")["timing"].to_list()
    assert pre_timings and all(t.startswith("pre|") for t in pre_timings)
    for row in out.iter_rows(named=True):
        if row["se"] is not None:
            assert math.isfinite(row["se"])
