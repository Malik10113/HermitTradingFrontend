"""edge2 inplay tests (atom-owned; extend, do not delete the import smoke test)."""

import datetime as dt
import math

import numpy as np
import polars as pl
import pytest

from backend.data.challenge.edge2 import common as C
from backend.data.challenge.edge2 import contracts as K
from backend.data.challenge.edge2 import inplay
from backend.data.challenge.edge2.contracts import Inputs


def test_inplay_imports():
    assert inplay.__doc__


class StubCal:
    """Constant-bias calibrator: predict(p) = p + c, bias se = SE for every row."""

    kind = "stub_mean"
    SE = 0.01

    def __init__(self, c: float):
        self.c = c

    def predict(self, p):
        return np.asarray(p, dtype=float) + self.c

    def bias(self, p):
        p = np.asarray(p, dtype=float)
        return np.full(p.shape, self.c), np.full(p.shape, self.SE)


def stub_factory(p, y, groups):
    """Bias = mean(outcome) - mean(price) on the calibrator's own training rows."""
    return StubCal(float(np.mean(y) - np.mean(p)))


class VaryingCal:
    """Bias varies with the reference price: bias(p) = 0.2 * (p - 0.5), bias se(p) = 0.1 * p."""

    kind = "stub_vary"

    def predict(self, p):
        return np.asarray(p, dtype=float) + 0.2 * (np.asarray(p, dtype=float) - 0.5)

    def bias(self, p):
        p = np.asarray(p, dtype=float)
        return 0.2 * (p - 0.5), 0.1 * p


def vary_factory(p, y, groups):
    return VaryingCal()


UTC = dt.timezone.utc


def _entry(**kw):
    base = dict(
        match_key="m", condition_id="c", token="YES", leg="home", league="L",
        ts=dt.datetime(2025, 1, 1, 20, tzinfo=UTC), month="2025-01", phase="in_play",
        minute=28.0, price=0.45, outcome=1.0, fee=0.0, kickoff_price=None,
        ref_price_2=None, ref_price_5=None, ref_price_10=None,
        home_score=None, away_score=None, price_band=None, timing=None,
    )
    base.update(kw)
    return base


def _entries(rows):
    return pl.DataFrame(rows, schema=K.ENTRY_SCHEMA)


def _snap(match_key, minute, price, outcome):
    return dict(match_key=match_key, condition_id="c", token="YES", leg="home", month="2025-01",
                minute=minute, price=price, outcome=outcome, home_score=None, away_score=None)


def _snaps(rows):
    return pl.DataFrame(rows, schema=K.SNAPSHOT_SCHEMA)


def _inputs(entries, snaps):
    return Inputs(entries=entries, tokens=pl.DataFrame(schema=K.TOKEN_SCHEMA), snapshots=snaps)


def _bucket_rows(minute, n_matches, n_wins, prefix):
    """n_matches matches at one minute, price 0.5; the first n_wins settle at outcome 1."""
    return [_snap(f"{prefix}{i}", minute, 0.5, 1.0 if i < n_wins else 0.0) for i in range(n_matches)]


def _training_snaps():
    # bucket (0,30]: 60 matches, mean outcome 0.25 -> bias -0.25
    # bucket (30,60]: 60 matches, mean outcome 0.70 -> bias +0.20
    # bucket (60,inf): 60 matches, mean outcome 0.75 -> bias +0.25
    rows = (_bucket_rows(10.0, 60, 15, "a")
            + _bucket_rows(40.0, 60, 42, "b")
            + _bucket_rows(90.0, 60, 45, "c"))
    return _snaps(rows)


def _cfg(h=5):
    return {"calibrator": stub_factory, "horizon_min": h}


def _row_for(out, timing):
    rows = out.filter(pl.col("timing") == timing).to_dicts()
    assert len(rows) == 1, out
    return rows[0]


def test_bucket_selection_uses_minute_plus_h():
    state = inplay._fit(_inputs(_entries([]), _training_snaps()), _cfg())
    assert state["fallback"] == []
    assert state["kind"] == "stub_mean"
    assert state["buckets"]["inplay:0-30"].c == pytest.approx(-0.25)
    assert state["buckets"]["inplay:30-60"].c == pytest.approx(0.20)
    assert state["buckets"]["inplay:60+"].c == pytest.approx(0.25)

    # Both entries sit at minute 28 (timing inplay:0-30). With h=5 the reference lies at minute 33,
    # bucket (30,60]; with h=2 it lies at minute 30, bucket (0,30].
    entries = _entries([
        _entry(match_key="x1", minute=28.0, price=0.45, fee=0.0, ref_price_2=0.50, ref_price_5=0.50),
        _entry(match_key="x2", minute=28.0, price=0.45, fee=0.0125, ref_price_2=0.60,
               ref_price_5=0.60),
    ])
    inp = _inputs(entries, _training_snaps())

    out5 = inplay._estimate(state, inp, _cfg(h=5))
    r5 = _row_for(out5, "inplay:0-30")
    assert r5["estimand"] == "markout_5m_plus_calibration"
    assert r5["n_entries"] == 2 and r5["n_matches"] == 2
    assert r5["calib"] == pytest.approx(0.20)  # bucket (30,60], not (0,30]
    clv = [0.50 - 0.45 - 0.0, 0.60 - 0.45 - 0.0125]
    assert r5["clv"] == pytest.approx(np.mean(clv))
    assert r5["edge"] == pytest.approx(np.mean(clv) + 0.20)
    se_clv = np.std(clv, ddof=1) / math.sqrt(2)
    assert r5["se"] == pytest.approx(math.sqrt(se_clv**2 + StubCal.SE**2))
    assert "calibrator=stub_mean" in r5["note"] and "h=5m" in r5["note"]
    assert "fallback_buckets=none" in r5["note"]

    out2 = inplay._estimate(state, inp, _cfg(h=2))
    r2 = _row_for(out2, "inplay:0-30")
    assert r2["estimand"] == "markout_2m_plus_calibration"
    assert r2["calib"] == pytest.approx(-0.25)  # 28 + 2 = 30 lands in (0,30]


def test_pre_match_and_null_or_extreme_refs_are_excluded():
    entries = _entries([
        _entry(match_key="ok1", minute=20.0, ref_price_5=0.50),
        _entry(match_key="ok2", minute=20.0, ref_price_5=0.40, price=0.35),
        _entry(match_key="pre", phase="pre_match", minute=-5.0, ref_price_5=0.50),
        _entry(match_key="nullref", minute=20.0, ref_price_5=None),
        _entry(match_key="nanref", minute=20.0, ref_price_5=float("nan")),
        _entry(match_key="low", minute=20.0, ref_price_5=0.005),
        _entry(match_key="high", minute=20.0, ref_price_5=0.995),
    ])
    out = inplay._estimate(inplay._fit(_inputs(_entries([]), _training_snaps()), _cfg()),
                           _inputs(entries, _training_snaps()), _cfg(h=5))
    assert int(out["n_entries"].sum()) == 2
    assert int(out["n_matches"].sum()) == 2
    assert out["estimand"].unique().to_list() == ["markout_5m_plus_calibration"]


def test_only_pre_match_or_no_refs_gives_empty_frame():
    entries = _entries([_entry(phase="pre_match", minute=-5.0, ref_price_5=0.5)])
    state = inplay._fit(_inputs(_entries([]), _training_snaps()), _cfg())
    out = inplay._estimate(state, _inputs(entries, _training_snaps()), _cfg(h=5))
    assert out.height == 0 and out.columns == list(K.ESTIMATE_SCHEMA)


@pytest.mark.parametrize("bad", [7, 0, "5", None, 3.0])
def test_invalid_horizon_raises(bad):
    cfg = {"calibrator": stub_factory, "horizon_min": bad}
    with pytest.raises(ValueError):
        inplay._fit(_inputs(_entries([]), _training_snaps()), cfg)
    state = inplay._fit(_inputs(_entries([]), _training_snaps()), _cfg())
    with pytest.raises(ValueError):
        inplay._estimate(state, _inputs(_entries([_entry(ref_price_5=0.5)]), _snaps([])), cfg)


def test_default_horizon_is_five_and_calibrator_is_required():
    state = inplay._fit(_inputs(_entries([]), _training_snaps()), {"calibrator": stub_factory})
    entries = _entries([_entry(match_key="d1", minute=28.0, ref_price_5=0.5),
                        _entry(match_key="d2", minute=28.0, ref_price_5=0.5)])
    out = inplay._estimate(state, _inputs(entries, _training_snaps()), {"calibrator": stub_factory})
    assert out["estimand"][0] == "markout_5m_plus_calibration"
    with pytest.raises(ValueError):
        inplay._fit(_inputs(_entries([]), _training_snaps()), {"horizon_min": 5})


def test_fallback_to_pooled_when_bucket_has_too_few_matches():
    # bucket (0,30]: only 10 matches (all outcome 1) -> falls back to the pooled calibrator.
    snaps = _snaps(_bucket_rows(10.0, 10, 10, "s") + _bucket_rows(40.0, 60, 42, "b")
                   + _bucket_rows(90.0, 60, 45, "c"))
    state = inplay._fit(_inputs(_entries([]), snaps), _cfg())
    assert state["fallback"] == ["inplay:0-30"]
    assert state["matches"]["inplay:0-30"] == 10
    assert state["buckets"]["inplay:0-30"] is None
    pooled_bias = float(snaps["outcome"].mean() - snaps["price"].mean())
    assert state["pooled"].c == pytest.approx(pooled_bias)

    entries = _entries([
        _entry(match_key="f1", minute=10.0, ref_price_5=0.50),  # 10 + 5 = 15 -> fallback bucket
        _entry(match_key="f2", minute=10.0, ref_price_5=0.50),
        _entry(match_key="g1", minute=40.0, ref_price_5=0.50),  # 45 -> bucket (30,60], fitted
        _entry(match_key="g2", minute=40.0, ref_price_5=0.50),
    ])
    out = inplay._estimate(state, _inputs(entries, snaps), _cfg(h=5))
    fb = _row_for(out, "inplay:0-30")
    assert fb["calib"] == pytest.approx(pooled_bias)
    assert "fallback_buckets=inplay:0-30" in fb["note"]
    fitted = _row_for(out, "inplay:30-60")
    assert fitted["calib"] == pytest.approx(0.20)
    assert "fallback_buckets=inplay:0-30" in fitted["note"]


def test_snapshots_outside_price_band_or_minute_zero_do_not_train():
    snaps = _training_snaps()
    noise = _snaps([
        _snap("z1", 10.0, 0.0, 1.0),    # price at the 0.01 floor: excluded
        _snap("z2", 10.0, 1.0, 0.0),    # price at 1: excluded
        _snap("z3", 0.0, 0.5, 0.0),     # minute 0 is in no bucket (bucket is (0, 30])
    ])
    base = inplay._fit(_inputs(_entries([]), snaps), _cfg())
    more = inplay._fit(_inputs(_entries([]), pl.concat([snaps, noise])), _cfg())
    assert more["buckets"]["inplay:0-30"].c == pytest.approx(base["buckets"]["inplay:0-30"].c)
    assert more["matches"] == base["matches"]


def test_entries_without_calibrator_rows_are_not_reported_as_numbers():
    # A calibrator missing for every bucket (no training snapshots) yields no estimate rows.
    state = inplay._fit(_inputs(_entries([]), _snaps([])), _cfg())
    assert state["pooled"] is None and state["fallback"] == list(C.INPLAY_LABELS)
    entries = _entries([_entry(match_key="n1", minute=28.0, ref_price_5=0.5),
                        _entry(match_key="n2", minute=28.0, ref_price_5=0.5)])
    out = inplay._estimate(state, _inputs(entries, _snaps([])), _cfg(h=5))
    assert out.height == 0


def test_se_adds_sampling_of_clv_plus_calib_with_calibration_parameter_term_by_hand():
    # Varying calibrator: two matches, both at minute 28 (bucket (0,30]); ref at h=5 is in (30,60].
    # clv = ref - price - fee = [0.50 - 0.45, 0.70 - 0.45] = [0.05, 0.25]
    # calib = 0.2 * (ref - 0.5) = [0.00, 0.04]; calib_se = 0.1 * ref = [0.05, 0.07]
    # v = clv + calib = [0.05, 0.29]; match weight: mean 0.17, se_sampling = sd(v) / sqrt(2) = 0.12
    # se_par = mean(calib_se) = 0.06; se = sqrt(0.12^2 + 0.06^2) = sqrt(0.018)
    state = inplay._fit(_inputs(_entries([]), _training_snaps()), {"calibrator": vary_factory})
    entries = _entries([
        _entry(match_key="v1", minute=28.0, price=0.45, fee=0.0, ref_price_5=0.50),
        _entry(match_key="v2", minute=28.0, price=0.45, fee=0.0, ref_price_5=0.70),
    ])
    out = inplay._estimate(state, _inputs(entries, _training_snaps()),
                           {"calibrator": vary_factory, "horizon_min": 5})
    r = _row_for(out, "inplay:0-30")
    v = np.array([0.05, 0.29])
    assert r["clv"] == pytest.approx(0.15)
    assert r["calib"] == pytest.approx(0.02)
    assert r["edge"] == pytest.approx(v.mean())
    assert r["edge"] == pytest.approx(r["clv"] + r["calib"])
    assert r["se"] == pytest.approx(math.sqrt(0.018), abs=1e-12)
    # the old formula sqrt(se_clv^2 + mean(calib_se)^2) = sqrt(0.01 + 0.0036) would be wrong here
    assert r["se"] != pytest.approx(math.sqrt(0.01 + 0.06**2))


# ---- F5-CAL: YES-only calibration fit, mirror bias on NO entries --------------------------------

def test_no_snapshots_do_not_train_the_calibrator():
    base_snaps = _training_snaps()
    mirror = _snaps([{**_snap(f"n{i}", 10.0, 0.5, 1.0), "token": "NO"} for i in range(40)])
    base = inplay._fit(_inputs(_entries([]), base_snaps), _cfg())
    more = inplay._fit(_inputs(_entries([]), pl.concat([base_snaps, mirror])), _cfg())
    assert more["buckets"]["inplay:0-30"].c == pytest.approx(base["buckets"]["inplay:0-30"].c)
    assert more["matches"] == base["matches"]


def test_no_entry_gets_the_mirror_calibration_term():
    # VaryingCal: bias(p) = 0.2 (p - 0.5). YES ref 0.70 -> +0.04. NO ref 0.30 (= 1 - 0.70) -> fair
    # 1 - g(0.70), so bias = -(0.2 * 0.20) = -0.04. Both rows sit in the (30,60] bucket at h = 5.
    state = inplay._fit(_inputs(_entries([]), _training_snaps()), {"calibrator": vary_factory})
    entries = _entries([
        _entry(match_key="y1", token="YES", minute=28.0, price=0.45, fee=0.0, ref_price_5=0.70),
        _entry(match_key="n1", token="NO", minute=28.0, price=0.45, fee=0.0, ref_price_5=0.30),
    ])
    out = inplay._estimate(state, _inputs(entries, _training_snaps()),
                           {"calibrator": vary_factory, "horizon_min": 5})
    r = _row_for(out, "inplay:0-30")
    assert r["calib"] == pytest.approx(0.0, abs=1e-12)
    assert r["clv"] == pytest.approx(((0.70 - 0.45) + (0.30 - 0.45)) / 2, abs=1e-12)
    assert r["n_entries"] == 2
