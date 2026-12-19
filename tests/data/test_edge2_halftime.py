"""edge2 halftime tests (atom-owned; extend, do not delete the import smoke test)."""

import math

import polars as pl
import pytest

from backend.data.challenge.edge2 import contracts as K
from backend.data.challenge.edge2 import halftime
from backend.data.challenge.edge2.contracts import Inputs

MONTH = "2025-03"
HT = 47.0  # halftime event minute
SH = 62.0  # second_half event minute


def _snaps(mk, leg, series, token="YES", cid=None):
    """series: (minute, price) pairs for one token of one leg of one match."""
    cid = cid or f"cid-{mk}-{leg}-{token}"
    return [
        {"match_key": mk, "condition_id": cid, "token": token, "leg": leg, "month": MONTH,
         "minute": float(m), "price": float(p), "outcome": 0.0, "home_score": 0, "away_score": 0}
        for m, p in series
    ]


def _events(mk, goals, ht=HT, sh=SH, include_pair=True):
    """goals: (minute, is_home) pairs. Kickoff row first, as in the frozen EVENT contract."""
    rows = [(0.0, "kickoff", None)]
    rows += [(float(m), "goal", bool(h)) for m, h in goals]
    if include_pair:
        rows += [(ht, "halftime", None), (sh, "second_half", None)]
    return [
        {"match_key": mk, "event_ts_s": 1_700_000_000 + i * 60, "minute": float(m), "kind": kind,
         "is_home": h, "home_score": None, "away_score": None}
        for i, (m, kind, h) in enumerate(rows)
    ]


def _inputs(events=None, snaps=None):
    ev_rows = [r for group in (events or []) for r in group]
    sn_rows = [r for group in (snaps or []) for r in group]
    return Inputs(
        entries=pl.DataFrame(schema=K.ENTRY_SCHEMA),
        tokens=pl.DataFrame(schema=K.TOKEN_SCHEMA),
        snapshots=pl.DataFrame(sn_rows, schema=K.SNAPSHOT_SCHEMA) if sn_rows
        else pl.DataFrame(schema=K.SNAPSHOT_SCHEMA),
        events=pl.DataFrame(ev_rows, schema=K.EVENT_SCHEMA) if ev_rows else pl.DataFrame(schema=K.EVENT_SCHEMA),
    )


def _drift_map(inp):
    skips = {r: 0 for r in halftime.SKIP_REASONS}
    out = halftime._drifts(inp, skips)
    return {mk: d for mk, d in zip(out["match_key"].to_list(), out["drift"].to_list())}, skips


def test_halftime_imports():
    assert halftime.__doc__


def test_drift_uses_minutes_just_after_halftime_and_before_second_half():
    # Home goal at 45.5 is on the cusp (42..47). p1 = first snapshot >= 48 -> 0.42 (not the 47.0
    # snapshot); p2 = last snapshot <= 61 -> 0.55 (not the 62.0 snapshot). drift = 0.13.
    home = [(40, 0.50), (47, 0.40), (48, 0.42), (60, 0.50), (61, 0.55), (62, 0.60), (63, 0.90)]
    # Away goal at 44.0, away leg: p1 = 0.30 at 48, p2 = 0.37 at 61. drift = 0.07.
    away = [(40, 0.20), (47, 0.28), (48, 0.30), (61, 0.37), (62, 0.45)]
    inp = _inputs(
        events=[_events("A", [(45.5, True)]), _events("B", [(44.0, False)])],
        snaps=[_snaps("A", "home", home), _snaps("B", "away", away)],
    )
    drifts, skips = _drift_map(inp)
    assert drifts["A"] == pytest.approx(0.13)
    assert drifts["B"] == pytest.approx(0.07)
    assert all(v == 0 for v in skips.values())


def test_goals_outside_the_cusp_are_ignored():
    series = [(40, 0.5), (48, 0.6), (61, 0.7)]
    inp = _inputs(
        events=[
            _events("low", [(30.0, True), (41.9, True)]),  # 47-5 = 42: 41.9 is too early
            _events("late", [(47.5, True)]),  # after halftime
            _events("edge_lo", [(42.0, True)]),  # boundary included
            _events("edge_hi", [(47.0, True)]),  # boundary included
        ],
        snaps=[_snaps(mk, "home", series) for mk in ("low", "late", "edge_lo", "edge_hi")],
    )
    drifts, skips = _drift_map(inp)
    assert set(drifts) == {"edge_lo", "edge_hi"}
    assert skips["no_cusp_goal"] == 2
    assert drifts["edge_lo"] == pytest.approx(0.1)


def test_last_cusp_goal_selects_the_leg():
    home = [(40, 0.5), (48, 0.40), (61, 0.50)]  # drift +0.10 if home were used
    away = [(40, 0.5), (48, 0.20), (61, 0.35)]  # drift +0.15 for the away leg
    inp = _inputs(
        events=[_events("F", [(42.0, True), (46.0, False)])],  # last cusp goal is the away goal
        snaps=[_snaps("F", "home", home), _snaps("F", "away", away)],
    )
    drifts, _ = _drift_map(inp)
    assert drifts["F"] == pytest.approx(0.15)


def test_no_yes_token_or_no_second_half_price_skips_the_match():
    inp = _inputs(
        events=[
            _events("G", [(45.0, True)]),  # only pre-halftime snapshots -> no p1
            _events("H", [(45.0, True)]),  # snapshots only at/after second_half -> no p2
            _events("I", [(45.0, True)]),  # NO-token snapshots only -> YES missing
            _events("J", [(45.0, True)]),  # one snapshot in [48, 61] -> p1 minute == p2 minute
        ],
        snaps=[
            _snaps("G", "home", [(40, 0.5), (47, 0.4)]),
            _snaps("H", "home", [(62, 0.6), (63, 0.7)]),
            _snaps("I", "home", [(48, 0.4), (61, 0.5)], token="NO"),
            _snaps("J", "home", [(50, 0.4)]),
        ],
    )
    drifts, skips = _drift_map(inp)
    assert drifts == {}
    assert skips["missing_price"] == 3
    assert skips["bad_order"] == 1


def test_aggregate_is_mean_of_match_drifts_with_match_clustered_se():
    inp = _inputs(
        events=[_events("A", [(45.5, True)]), _events("B", [(44.0, False)])],
        snaps=[
            _snaps("A", "home", [(48, 0.42), (61, 0.55)]),  # drift 0.13
            _snaps("B", "away", [(48, 0.30), (61, 0.37)]),  # drift 0.07
        ],
    )
    out = halftime._estimate(None, inp, {})
    assert out.schema == pl.Schema(K.ESTIMATE_SCHEMA)
    row = out.row(0, named=True)
    assert row["method"] == "halftime_drift" and row["timing"] == "halftime" and row["price_band"] == "all"
    assert row["estimand"] == "halftime_drift_scorer_yes"
    assert (row["n_entries"], row["n_matches"]) == (2, 2)
    sd = math.sqrt(((0.13 - 0.10) ** 2 + (0.07 - 0.10) ** 2) / 1)
    assert row["edge"] == pytest.approx(0.10)
    assert row["se"] == pytest.approx(sd / math.sqrt(2))
    assert row["ci_lo"] == pytest.approx(0.10 - 1.96 * sd / math.sqrt(2))
    assert row["p_value"] == pytest.approx(0.5 * math.erfc((0.10 / (sd / math.sqrt(2))) / math.sqrt(2)))
    assert row["clv"] is None and row["calib"] is None


def test_insufficient_matches_give_one_null_row():
    one = _inputs(
        events=[_events("A", [(45.5, True)])],
        snaps=[_snaps("A", "home", [(48, 0.42), (61, 0.55)])],
    )
    out = halftime._estimate(None, one, {})
    assert out.schema == pl.Schema(K.ESTIMATE_SCHEMA) and out.height == 1
    row = out.row(0, named=True)
    assert row["edge"] is None and row["se"] is None and row["p_value"] is None
    assert (row["n_entries"], row["n_matches"]) == (1, 1)
    assert "insufficient" in row["note"]

    none = halftime._estimate(None, _inputs(), {})
    assert none.height == 1 and none.row(0, named=True)["edge"] is None
    assert "insufficient" in none.row(0, named=True)["note"]


def test_2026_months_are_refused():
    inp = Inputs(
        entries=pl.DataFrame(schema=K.ENTRY_SCHEMA),
        tokens=pl.DataFrame(schema=K.TOKEN_SCHEMA),
        snapshots=pl.DataFrame(_snaps("A", "home", [(48, 0.4)]), schema=K.SNAPSHOT_SCHEMA).with_columns(
            pl.lit("2026-01").alias("month")
        ),
        events=pl.DataFrame(_events("A", [(45.0, True)]), schema=K.EVENT_SCHEMA),
    )
    with pytest.raises(ValueError):
        halftime._estimate(None, inp, {})
