"""edge2 outside tests (atom-owned; extend, do not delete the import smoke test)."""

import datetime as dt
import math


import numpy as np
import polars as pl
import pytest

from backend.data.challenge.edge2 import outside
from backend.data.challenge.edge2.common import empty_estimates
from backend.data.challenge.edge2.contracts import (
    ENTRY_SCHEMA,
    OUTSIDE_HISTORY_SCHEMA,
    OUTSIDE_SCHEMA,
    SNAPSHOT_SCHEMA,
    TOKEN_SCHEMA,
    ESTIMATE_SCHEMA,
    Inputs,
)


def test_outside_imports():
    assert outside.__doc__


class _ConstantBiasCalibrator:
    """Test double for a fitted calibrator: predicts p + 0.02 with se 0.01. Not the code under test."""

    kind = "constant_bias"

    def predict(self, p):
        return np.asarray(p, dtype=float) + 0.02

    def bias(self, p):
        p = np.asarray(p, dtype=float)
        return np.full(p.shape, 0.02), np.full(p.shape, 0.01)


def _factory(p, y, groups):
    assert len(p) == len(y) == len(groups)
    return _ConstantBiasCalibrator()


def _history(rows):
    """rows: (source, odds_h, odds_d, odds_a, result, stale, kickoff_date)."""
    data = {k: [] for k in OUTSIDE_HISTORY_SCHEMA}
    data["league"], data["season"] = [], []
    for i, (src, oh, od, oa, res, stale, kd) in enumerate(rows):
        data["league"].append("EPL")
        data["season"].append("2024/25")
        data["kickoff_date"].append(kd)
        data["source"].append(src)
        data["odds_home"].append(oh)
        data["odds_draw"].append(od)
        data["odds_away"].append(oa)
        data["result"].append(res)
        data["stale"].append(stale)
    return pl.DataFrame(data, schema=OUTSIDE_HISTORY_SCHEMA)


def _history_rows(n, source="pinnacle", month_date=dt.date(2024, 12, 1), stale=False, result="H"):
    rows = []
    for i in range(n):
        res = ["H", "D", "A"][i % 3] if result is None else result
        rows.append((source, 2.0, 3.5, 4.0, res, stale, month_date))
    return rows


def _outside(match_keys, source="pinnacle", odds=(2.0, 3.5, 4.0), stale=False):
    return pl.DataFrame({
        "match_key": match_keys, "source": [source] * len(match_keys),
        "odds_home": [odds[0]] * len(match_keys), "odds_draw": [odds[1]] * len(match_keys),
        "odds_away": [odds[2]] * len(match_keys), "stale": [stale] * len(match_keys),
        "kickoff_date": [dt.date(2025, 3, 1)] * len(match_keys),
    }, schema=OUTSIDE_SCHEMA)


def _entries(rows):
    """rows: dicts with match_key, token, leg, price, outcome, fee, minute, phase."""
    base = {k: None for k in ENTRY_SCHEMA}
    frame_rows = []
    for r in rows:
        d = dict(base)
        d.update({"condition_id": "c", "league": "EPL", "month": "2025-03",
                  "ts": dt.datetime(2025, 3, 1, 12, tzinfo=dt.timezone.utc),
                  "phase": "pre_match", "minute": -120.0, "fee": 0.0, "outcome": 0.0})
        d.update(r)
        frame_rows.append(d)
    return pl.DataFrame(frame_rows, schema=ENTRY_SCHEMA)


def _inputs(entries, outside_frame=None, history=None):
    return Inputs(
        entries=entries,
        tokens=pl.DataFrame(schema=TOKEN_SCHEMA),
        snapshots=pl.DataFrame(schema=SNAPSHOT_SCHEMA),
        outside=outside_frame,
        outside_history=history,
    )


def _cfg(**kw):
    cfg = {"outside_source": "pinnacle", "calibrator": _factory, "test_month": "2025-03"}
    cfg.update(kw)
    return cfg


def test_devig_textbook_sums_to_one_for_each_method():
    for method in ("multiplicative", "shin", "power"):
        p = outside.devig(np.array([2.0]), np.array([3.5]), np.array([4.0]), method)
        assert p.shape == (1, 3)
        assert p.sum(axis=1)[0] == pytest.approx(1.0, abs=1e-9)


def test_devig_multiplicative_matches_hand_value():
    p = outside.devig(np.array([2.0]), np.array([3.5]), np.array([4.0]), "multiplicative")[0]
    assert p == pytest.approx([0.48275862, 0.27586207, 0.24137931], abs=1e-8)


def test_shin_moves_mass_from_longshot_to_favourite():
    args = (np.array([2.0]), np.array([3.5]), np.array([4.0]))
    mult = outside.devig(*args, "multiplicative")[0]
    shin = outside.devig(*args, "shin")[0]
    assert shin[0] > mult[0]  # favourite (home, shortest odds) gains
    assert shin[2] < mult[2]  # longshot (away, longest odds) loses
    assert shin[0] == pytest.approx(0.48673363, abs=1e-6)


def test_power_moves_in_the_same_direction_as_shin_on_this_example():
    # Observed on the textbook row: power is more favourite-tilted than Shin (not between Shin and
    # multiplicative), so only the direction against multiplicative is asserted.
    args = (np.array([2.0]), np.array([3.5]), np.array([4.0]))
    mult = outside.devig(*args, "multiplicative")[0]
    power = outside.devig(*args, "power")[0]
    assert power[0] > mult[0]
    assert power[2] < mult[2]


def test_no_overround_row_is_multiplicative_under_every_method():
    args = (np.array([2.2]), np.array([3.6]), np.array([4.5]))  # 1/o sums to 0.9545 < 1
    mult = outside.devig(*args, "multiplicative")
    for method in ("shin", "power"):
        assert np.allclose(outside.devig(*args, method), mult)


def test_missing_and_non_positive_odds_give_nan_rows():
    home = np.array([2.0, np.nan, 0.0])
    draw = np.array([3.5, 3.5, 3.5])
    away = np.array([4.0, 4.0, 4.0])
    p = outside.devig(home, draw, away, "shin")
    assert p.shape == (3, 3)
    assert p[0].sum() == pytest.approx(1.0, abs=1e-9)
    assert np.isnan(p[1]).all()
    assert np.isnan(p[2]).all()


def test_unknown_devig_method_raises():
    with pytest.raises(ValueError):
        outside.devig(np.array([2.0]), np.array([3.5]), np.array([4.0]), "bogus")


def test_history_before_cut_excludes_test_month_rows():
    # 200 usable history rows dated 2024-12 plus 50 dated in the test month 2025-03 must not count.
    hist = _history(_history_rows(200, month_date=dt.date(2024, 12, 1))
                    + _history_rows(50, month_date=dt.date(2025, 3, 5)))
    state = outside._fit(_inputs(_entries([]), history=hist), _cfg())
    assert state["n_history_matches"] == 200
    assert state["usable"] is True


def test_stale_and_other_source_history_rows_are_ignored():
    hist = _history(_history_rows(150) + _history_rows(100, stale=True)
                    + _history_rows(100, source="betfair_exchange"))
    state = outside._fit(_inputs(_entries([]), history=hist), _cfg())
    assert state["n_history_matches"] == 150
    assert state["usable"] is False


def test_fewer_than_200_history_matches_is_unusable_and_estimates_empty():
    hist = _history(_history_rows(199))
    entries = _entries([{"match_key": "m1", "token": "YES", "leg": "home", "price": 0.4,
                         "fee": 0.01}])
    inputs = _inputs(entries, _outside(["m1"]), hist)
    state = outside._fit(inputs, _cfg())
    assert state["usable"] is False
    est = outside._estimate(state, inputs, _cfg())
    assert est.height == 0
    assert est.schema == pl.DataFrame(schema=ESTIMATE_SCHEMA).schema


def _usable_state(n_hist=200):
    hist = _history(_history_rows(n_hist))
    return outside._fit(_inputs(_entries([]), history=hist), _cfg())


def test_no_token_inversion_and_yes_token_clv():
    state = _usable_state()
    entries = _entries([
        {"match_key": "m1", "token": "YES", "leg": "home", "price": 0.40, "fee": 0.01},
        {"match_key": "m1", "token": "NO", "leg": "home", "price": 0.55, "fee": 0.01},
    ])
    inputs = _inputs(entries, _outside(["m1"]))
    est = outside._estimate(state, inputs, _cfg(weight="fill"))
    # q(home) from shin devig of 2.0/3.5/4.0 is 0.48673363 for the YES row (q = that value).
    q = 0.48673363
    yes_clv = q - 0.40 - 0.01
    no_clv = (1 - q) - 0.55 - 0.01
    # The two rows share the same cell only when prices fall in the same band; check per-row via
    # the cell means of the two single-row cells.
    clvs = sorted(est["clv"].to_list())
    assert clvs[0] == pytest.approx(min(yes_clv, no_clv), abs=1e-6)
    assert clvs[1] == pytest.approx(max(yes_clv, no_clv), abs=1e-6)


def test_estimate_rows_carry_decomposition_and_source_estimand():
    state = _usable_state()
    entries = _entries([
        {"match_key": f"m{i}", "token": "YES", "leg": "home", "price": 0.40, "fee": 0.01}
        for i in range(4)
    ])
    inputs = _inputs(entries, _outside([f"m{i}" for i in range(4)]))
    est = outside._estimate(state, inputs, _cfg())
    assert est.height == 1
    row = est.row(0, named=True)
    assert row["estimand"] == "outside_pinnacle_clv_plus_calibration"
    assert row["method"] == "outside_close"
    assert row["n_entries"] == 4 and row["n_matches"] == 4
    assert row["calib"] == pytest.approx(0.02, abs=1e-12)  # YES token: +bias
    assert row["edge"] == pytest.approx(row["clv"] + row["calib"], abs=1e-12)
    assert "n_history_matches=200" in row["note"]
    assert "dropped_no_outside_close=0" in row["note"]
    assert "devig=shin" in row["note"]


def test_no_token_gets_negated_calibration_term():
    state = _usable_state()
    entries = _entries([
        {"match_key": f"m{i}", "token": "NO", "leg": "home", "price": 0.55, "fee": 0.01}
        for i in range(4)
    ])
    est = outside._estimate(state, _inputs(entries, _outside([f"m{i}" for i in range(4)])), _cfg())
    assert est.row(0, named=True)["calib"] == pytest.approx(-0.02, abs=1e-12)


def test_entries_without_outside_close_are_counted_as_dropped():
    state = _usable_state()
    entries = _entries([
        {"match_key": "m1", "token": "YES", "leg": "home", "price": 0.40, "fee": 0.01},
        {"match_key": "m2", "token": "YES", "leg": "home", "price": 0.40, "fee": 0.01},
        {"match_key": "m3", "token": "YES", "leg": "home", "price": 0.40, "fee": 0.01},
    ])
    est = outside._estimate(state, _inputs(entries, _outside(["m1", "m2"], stale=False)), _cfg())
    assert est.height == 1
    assert est.row(0, named=True)["n_matches"] == 2
    assert "dropped_no_outside_close=1" in est.row(0, named=True)["note"]


def test_stale_outside_close_is_ignored_in_estimate():
    state = _usable_state()
    entries = _entries([
        {"match_key": "m1", "token": "YES", "leg": "home", "price": 0.40, "fee": 0.01},
    ])
    est = outside._estimate(state, _inputs(entries, _outside(["m1"], stale=True)), _cfg())
    assert est.height == 0


def test_pre_match_only_and_missing_outside_gives_empty():
    state = _usable_state()
    entries = _entries([
        {"match_key": "m1", "token": "YES", "leg": "home", "price": 0.40, "fee": 0.01,
         "phase": "in_play", "minute": 30.0},
    ])
    assert outside._estimate(state, _inputs(entries, _outside(["m1"])), _cfg()).height == 0
    assert outside._estimate(state, _inputs(entries, None), _cfg()).height == 0


def test_unusable_state_returns_empty_estimates_schema():
    est = outside._estimate({"usable": False}, _inputs(_entries([]), None), _cfg())
    assert est.equals(empty_estimates())


def test_missing_outside_source_is_rejected():
    with pytest.raises(ValueError):
        outside._fit(_inputs(_entries([]), history=_history([])),
                     {"calibrator": _factory, "test_month": "2025-03"})


class _VaryingCal:
    """Calibrator whose bias and bias se both vary with the leg probability it is asked about."""

    kind = "varying"

    def predict(self, q):
        return np.asarray(q, dtype=float) + self.bias(q)[0]

    def bias(self, q):
        q = np.asarray(q, dtype=float)
        return 0.1 * q, 0.01 + 0.02 * q


def test_nan_quote_falls_through():
    state = _usable_state()
    entries = _entries([
        {"match_key": "m1", "token": "YES", "leg": "home", "price": 0.40, "fee": 0.01},
        {"match_key": "m2", "token": "YES", "leg": "home", "price": 0.40, "fee": 0.01},
    ])
    outs = pl.DataFrame({
        "match_key": ["m1", "m1", "m2"], "source": ["pinnacle"] * 3,
        "odds_home": [float("nan"), 2.0, 2.0], "odds_draw": [3.5] * 3, "odds_away": [4.0] * 3,
        "stale": [False] * 3, "kickoff_date": [dt.date(2025, 3, 1)] * 3,
    }, schema=OUTSIDE_SCHEMA)
    est = outside._estimate(state, _inputs(entries, outs), _cfg())
    row = est.row(0, named=True)
    assert row["n_matches"] == 2
    assert row["n_entries"] == 2
    assert "dropped_no_outside_close=0" in row["note"]
    assert "duplicate_outside_quotes=0" in row["note"]


def test_duplicate_valid_quotes_are_counted_and_first_by_odds_is_used():
    state = _usable_state()
    entries = _entries([
        {"match_key": "m1", "token": "YES", "leg": "home", "price": 0.40, "fee": 0.01},
    ])
    outs = pl.DataFrame({
        "match_key": ["m1", "m1"], "source": ["pinnacle"] * 2,
        "odds_home": [2.4, 2.0], "odds_draw": [3.5, 3.5], "odds_away": [4.0, 4.0],
        "stale": [False] * 2, "kickoff_date": [dt.date(2025, 3, 1)] * 2,
    }, schema=OUTSIDE_SCHEMA)
    est = outside._estimate(state, _inputs(entries, outs), _cfg(weight="fill"))
    row = est.row(0, named=True)
    assert "duplicate_outside_quotes=1" in row["note"]
    # Sorted by odds_home ascending, so the 2.0 quote is chosen: q = 0.48673363 (shin); cfg is shin.
    assert row["clv"] == pytest.approx(0.48673363 - 0.41, abs=1e-6)


def test_varying_bias_se():
    hist = _history(_history_rows(200))
    state = outside._fit(_inputs(_entries([]), history=hist),
                         _cfg(devig="multiplicative", calibrator=lambda p, y, g: _VaryingCal()))
    odds = [(2.0, 3.5, 4.0), (2.5, 3.4, 3.0), (3.0, 3.3, 2.6), (1.9, 3.6, 4.5)]
    keys = [f"m{i}" for i in range(len(odds))]
    outs = pl.DataFrame({
        "match_key": keys, "source": ["pinnacle"] * 4,
        "odds_home": [o[0] for o in odds], "odds_draw": [o[1] for o in odds],
        "odds_away": [o[2] for o in odds], "stale": [False] * 4,
        "kickoff_date": [dt.date(2025, 3, 1)] * 4,
    }, schema=OUTSIDE_SCHEMA)
    entries = _entries([
        {"match_key": k, "token": "YES", "leg": "home", "price": 0.40, "fee": 0.01} for k in keys
    ])
    est = outside._estimate(state, _inputs(entries, outs), _cfg(devig="multiplicative",
                                                               calibrator=lambda p, y, g: _VaryingCal()))
    row = est.row(0, named=True)
    # Multiplicative devig: q_home = (1/odds_home) / sum(1/odds).
    q = np.array([(1.0 / o[0]) / sum(1.0 / x for x in o) for o in odds])
    v = (q - 0.41) + 0.1 * q  # clv + calib, calib = +bias for YES
    samp_se = v.std(ddof=1) / math.sqrt(len(v))
    par_se = (0.01 + 0.02 * q).mean()
    assert row["n_matches"] == 4
    assert row["edge"] == pytest.approx(v.mean(), abs=1e-12)
    assert row["se"] == pytest.approx(math.sqrt(samp_se**2 + par_se**2), abs=1e-12)
