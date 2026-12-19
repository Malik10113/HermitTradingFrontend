"""Frozen edge2 contracts and shared helpers."""

import datetime as dt
import math

import numpy as np
import polars as pl
import pytest

from backend.data.challenge.edge2 import common as C
from backend.data.challenge.edge2 import contracts as K


def _entries():
    return pl.DataFrame({
        "match_key": ["a", "a", "a", "b", "c", "c"],
        "price": [0.30, 0.31, 0.04, 0.70, 0.30, 0.96],
        "phase": ["pre_match", "pre_match", "pre_match", "in_play", "in_play", "pre_match"],
        "minute": [-20.0, -2000.0, -5.0, 35.0, 5.0, -1.0],
        "outcome": [1.0, 1.0, 0.0, 0.0, 0.0, 1.0],
        "fee": [0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
    })


def test_assign_cells_matches_c3_labels_and_drops_out_of_grid():
    out = C.assign_cells(_entries())
    assert out.height == 4
    assert out["price_band"].to_list() == ["0.25-0.35", "0.25-0.35", "0.65-0.75", "0.25-0.35"]
    assert out["timing"].to_list() == ["pre:15-60", "pre:1440+", "inplay:30-60", "inplay:0-30"]


def test_cluster_mean_match_vs_fill():
    df = pl.DataFrame({"match_key": ["a"] * 9 + ["b"], "x": [1.0] * 9 + [0.0]})
    m, se, n, k = C.cluster_mean(df, "x", weight="match")
    assert (m, n, k) == (0.5, 10, 2) and math.isclose(se, 0.5)
    f, fse, _, _ = C.cluster_mean(df, "x", weight="fill")
    # sandwich: residual sums 9*(1-0.9)=0.9 and -0.9; sqrt((0.81*2)*2/1)/10 = 0.18
    assert math.isclose(f, 0.9) and math.isclose(fse, 0.18)
    with pytest.raises(ValueError):
        C.cluster_mean(df, "x", weight="nope")


def test_check_months_rejects_2026():
    assert C.check_months(["2025-02", "2025-01"]) == ["2025-01", "2025-02"]
    with pytest.raises(ValueError):
        C.check_months(["2025-12", "2026-01"])


def test_bh_and_estimates_frame():
    assert C.bh_flags([0.001, 0.2, None, 0.04], 0.10) == [True, False, False, True]
    fr = C.estimates_frame([{"method": "m", "estimand": "e", "price_band": "x", "timing": "t",
                             "n_entries": 3, "n_matches": 2, "edge": 0.02, "se": 0.01}])
    assert fr.schema == pl.Schema(K.ESTIMATE_SCHEMA)
    assert math.isclose(fr["ci_lo"][0], 0.02 - 0.0196) and fr["p_value"][0] < 0.05
    assert C.empty_estimates().height == 0


def test_inputs_restrict_and_history_before():
    tok = pl.DataFrame({"match_key": ["a", "b"], "month": ["2025-01", "2025-02"]})
    ent = pl.DataFrame({"match_key": ["a", "b"], "month": ["2025-01", "2025-02"]})
    ev = pl.DataFrame({"match_key": ["a", "b"], "minute": [1.0, 2.0]})
    hist = pl.DataFrame({"kickoff_date": [dt.date(2024, 12, 31), dt.date(2025, 2, 1)]})
    inp = K.Inputs(entries=ent, tokens=tok, snapshots=ent, events=ev, outside_history=hist)
    assert inp.months() == ["2025-01", "2025-02"]
    r = inp.restrict({"2025-02"})
    assert r.tokens["match_key"].to_list() == ["b"] and r.events["match_key"].to_list() == ["b"]
    assert inp.history_before("2025-02").height == 1


def test_logit_expit_roundtrip():
    p = np.array([0.1, 0.5, 0.9])
    assert np.allclose(C.expit(C.logit(p)), p)


def test_method_stubs_expose_specs():
    from backend.data.challenge.edge2 import clv, halftime, inplay, outside, poisson, surprise, weighting

    names = [m.METHOD.name for m in (clv, halftime, inplay, outside, poisson, surprise)]
    names += [s.name for s in weighting.METHODS]
    assert len(set(names)) == len(names) == 8


def test_assign_cells_drops_null_minute_unknown_phase_and_wrong_sign():
    df = pl.DataFrame({"price": [0.3] * 4, "phase": ["pre_match", "unknown", "pre_match", "in_play"],
                       "minute": [None, -5.0, 3.0, -1.0]}, schema_overrides={"minute": pl.Float64})
    assert C.assign_cells(df).height == 0


def test_assign_cells_half_open_edges():
    df = pl.DataFrame({"price": [0.15, 0.35, 0.95 - 1e-9], "phase": ["pre_match"] * 3,
                       "minute": [-15.0, -60.0, -1440.0]})
    out = C.assign_cells(df)
    assert out["price_band"].to_list() == ["0.15-0.25", "0.35-0.50", "0.85-0.95"]
    assert out["timing"].to_list() == ["pre:15-60", "pre:60-360", "pre:1440+"]


def test_estimates_frame_nan_becomes_null():
    fr = C.estimates_frame([{"method": "m", "estimand": "e", "price_band": "x", "timing": "t",
                             "n_entries": 1, "n_matches": 1, "edge": 0.1, "se": float("nan")}])
    assert fr["se"][0] is None and fr["ci_lo"][0] is None and fr["p_value"][0] is None


def test_entry_schema_round3_flow_columns_are_float64_and_last():
    assert list(K.ENTRY_SCHEMA)[-2:] == ["ofi_30", "trend_60"]
    assert K.ENTRY_SCHEMA["ofi_30"] == pl.Float64
    assert K.ENTRY_SCHEMA["trend_60"] == pl.Float64
