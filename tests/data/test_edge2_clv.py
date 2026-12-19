"""edge2 clv tests (atom-owned; extend, do not delete the import smoke test)."""

import math

import numpy as np
import polars as pl
import pytest

from backend.data.challenge.edge2 import clv
from backend.data.challenge.edge2.common import PRE_LABELS, PRICE_LABELS
from backend.data.challenge.edge2.contracts import ENTRY_SCHEMA, SNAPSHOT_SCHEMA, TOKEN_SCHEMA, Inputs


def test_clv_imports():
    assert clv.__doc__


# ---- synthetic fixtures -------------------------------------------------------------------------

class _StubCal:
    def __init__(self, bias_v: float, se_v: float):
        self.kind = "stub"
        self._b = bias_v
        self._s = se_v

    def predict(self, p):
        return np.asarray(p, dtype=float) + self._b

    def bias(self, p):
        p = np.asarray(p, dtype=float)
        return np.full(p.shape, self._b), np.full(p.shape, self._s)


def _factory(bias_v: float, se_v: float, seen: list | None = None):
    def make(p, y, groups):
        if seen is not None:
            seen.append((np.asarray(p), np.asarray(y), np.asarray(groups)))
        return _StubCal(bias_v, se_v)

    return make


def _entry(**kw) -> dict:
    row = {c: None for c in ENTRY_SCHEMA}
    row.update(match_key="m0", token="YES", leg="home", league="EPL", month="2025-01",
               phase="pre_match", minute=-30.0, price=0.40, outcome=1.0, fee=0.0,
               kickoff_price=0.50, price_band=PRICE_LABELS[3], timing=PRE_LABELS[1])
    row.update(kw)
    return row


def _entries(rows: list[dict]) -> pl.DataFrame:
    return pl.DataFrame([_entry(**r) for r in rows], schema=ENTRY_SCHEMA)


def _token(**kw) -> dict:
    row = {c: None for c in TOKEN_SCHEMA}
    row.update(match_key="tr", token="YES", leg="home", league="EPL", month="2025-01",
               kickoff_price=0.5, outcome=1.0)
    row.update(kw)
    return row


def _tokens(rows: list[dict]) -> pl.DataFrame:
    return pl.DataFrame([_token(**r) for r in rows], schema=TOKEN_SCHEMA)


def _empty_snapshots() -> pl.DataFrame:
    return pl.DataFrame(schema=SNAPSHOT_SCHEMA)


def _run(rows: list[dict], factory, *, weight: str = "match", train: list[dict] | None = None) -> pl.DataFrame:
    train = train if train is not None else [_token()]
    state = clv._fit(
        Inputs(entries=_entries([]), tokens=_tokens(train), snapshots=_empty_snapshots()),
        {"calibrator": factory},
    )
    test = Inputs(entries=_entries(rows), tokens=_tokens([]), snapshots=_empty_snapshots())
    return clv._estimate(state, test, {"calibrator": factory, "weight": weight})


# Three pre-match entries in one (price_band, timing) cell, one per match.
# clv = kickoff - price - fee: 0.50-0.40-0.01 = 0.09, 0.60-0.45-0.01 = 0.14, 0.55-0.40-0.02 = 0.13.
THREE = [
    dict(match_key="a", price=0.40, kickoff_price=0.50, fee=0.01),
    dict(match_key="b", price=0.45, kickoff_price=0.60, fee=0.01),
    dict(match_key="c", price=0.40, kickoff_price=0.55, fee=0.02),
]
# Sample variance of (0.09, 0.14, 0.13) is 0.0007 (ddof=1); se of the mean over k=3 is sqrt(0.0007 / 3).
CLV_MEAN = 0.12
CLV_VAR_OF_MEAN = 0.0007 / 3


# ---- tests --------------------------------------------------------------------------------------

def test_stub_bias_and_se_compose():
    out = _run(THREE, _factory(0.01, 0.002))
    assert out.height == 1
    r = out.row(0, named=True)
    assert r["method"] == "clv_pooled"
    assert r["estimand"] == "clv_plus_calibration"
    assert r["n_entries"] == 3
    assert r["n_matches"] == 3
    assert r["clv"] == pytest.approx(CLV_MEAN, abs=1e-12)
    assert r["calib"] == pytest.approx(0.01, abs=1e-12)
    assert r["edge"] == pytest.approx(CLV_MEAN + 0.01, abs=1e-12)
    assert r["se"] == pytest.approx(math.sqrt(CLV_VAR_OF_MEAN + 0.002**2), abs=1e-12)
    assert r["note"] == "calibrator=stub;n_train_tokens=1"


def test_identity_stub_edge_is_clv_mean():
    out = _run(THREE, _factory(0.0, 0.0))
    r = out.row(0, named=True)
    assert r["edge"] == pytest.approx(CLV_MEAN, abs=1e-12)
    assert r["clv"] == pytest.approx(CLV_MEAN, abs=1e-12)
    assert r["calib"] == pytest.approx(0.0, abs=1e-12)
    assert r["se"] == pytest.approx(math.sqrt(CLV_VAR_OF_MEAN), abs=1e-12)


def test_in_play_and_null_or_boundary_kickoff_excluded():
    excluded = [
        # in-play: same cell, huge clv, must still be dropped by the phase filter
        dict(match_key="x1", phase="in_play", price=0.40, kickoff_price=0.90, fee=0.0),
        dict(match_key="x2", kickoff_price=None),
        dict(match_key="x3", kickoff_price=0.01),  # boundary: strictly greater than 0.01
        dict(match_key="x4", kickoff_price=0.99),  # boundary: strictly less than 0.99
        dict(match_key="x5", kickoff_price=0.995),
    ]
    out = _run(THREE + excluded, _factory(0.01, 0.002))
    r = out.row(0, named=True)
    assert r["n_entries"] == 3
    assert r["n_matches"] == 3
    assert r["clv"] == pytest.approx(CLV_MEAN, abs=1e-12)
    assert r["edge"] == pytest.approx(CLV_MEAN + 0.01, abs=1e-12)


def test_fit_uses_only_interior_kickoffs_with_known_outcome():
    seen: list = []
    train = [
        _token(match_key="m0", kickoff_price=0.01, outcome=1.0),   # excluded: boundary
        _token(match_key="m0", kickoff_price=0.99, outcome=0.0),   # excluded: boundary
        _token(match_key="m1", kickoff_price=0.30, outcome=0.0),   # kept
        _token(match_key="m3", kickoff_price=0.50, outcome=None),  # excluded: null outcome
        _token(match_key="m4", kickoff_price=None, outcome=1.0),   # excluded: null kickoff
        _token(match_key="m2", kickoff_price=0.50, outcome=1.0),   # kept
    ]
    state = clv._fit(
        Inputs(entries=_entries([]), tokens=_tokens(train), snapshots=_empty_snapshots()),
        {"calibrator": _factory(0.0, 0.0, seen)},
    )
    assert len(seen) == 1
    p, y, groups = seen[0]
    assert list(p) == [0.30, 0.50]
    assert list(y) == [0.0, 1.0]
    assert list(groups) == ["m1", "m2"]
    assert state["n_tokens"] == 2
    assert state["n_matches"] == 2


def test_missing_calibrator_cfg_raises_key_error():
    inputs = Inputs(entries=_entries([]), tokens=_tokens([_token()]), snapshots=_empty_snapshots())
    with pytest.raises(KeyError):
        clv._fit(inputs, {})


def test_fill_and_match_weighting_differ_on_unbalanced_fixture():
    # Same price band and timing. Match a: three rows with clv +0.10. Match b: one row with clv -0.10.
    # match-weighted mean = (0.10 + -0.10) / 2 = 0.00; fill-weighted mean = (0.30 - 0.10) / 4 = 0.05.
    rows = [
        dict(match_key="a", price=0.40, kickoff_price=0.50),
        dict(match_key="a", price=0.40, kickoff_price=0.50),
        dict(match_key="a", price=0.40, kickoff_price=0.50),
        dict(match_key="b", price=0.40, kickoff_price=0.30),
    ]
    match = _run(rows, _factory(0.0, 0.0), weight="match").row(0, named=True)
    fill = _run(rows, _factory(0.0, 0.0), weight="fill").row(0, named=True)
    assert match["edge"] == pytest.approx(0.0, abs=1e-12)
    assert fill["edge"] == pytest.approx(0.05, abs=1e-12)
    assert match["n_matches"] == fill["n_matches"] == 2
    assert match["n_entries"] == fill["n_entries"] == 4
    assert abs(match["edge"] - fill["edge"]) > 0.04


class _VaryingCal:
    """Calibrator whose bias and bias se both vary with the price it is asked about."""

    kind = "varying"

    def predict(self, p):
        return np.asarray(p, dtype=float) + self.bias(p)[0]

    def bias(self, p):
        p = np.asarray(p, dtype=float)
        return 0.1 * p, 0.01 + 0.02 * p


def test_varying_bias_se():
    out = _run(THREE, lambda p, y, g: _VaryingCal())
    r = out.row(0, named=True)
    kp = np.array([0.50, 0.60, 0.55])
    clv_v = np.array([0.09, 0.14, 0.13])  # kickoff - price - fee for THREE
    bias = 0.1 * kp
    calib_se = 0.01 + 0.02 * kp
    v = clv_v + bias
    samp_se = v.std(ddof=1) / math.sqrt(len(v))  # cluster se of v, one entry per match
    expected_se = math.sqrt(samp_se**2 + calib_se.mean() ** 2)
    assert r["se"] == pytest.approx(expected_se, abs=1e-12)
    assert r["edge"] == pytest.approx(v.mean(), abs=1e-12)
    assert r["clv"] == pytest.approx(clv_v.mean(), abs=1e-12)
    assert r["calib"] == pytest.approx(bias.mean(), abs=1e-12)
    # The old rule (se of clv alone) would give a different value on this fixture.
    old_se = math.sqrt((clv_v.std(ddof=1) / math.sqrt(3)) ** 2 + calib_se.mean() ** 2)
    assert abs(r["se"] - old_se) > 1e-5


def test_excludes_test_month():
    factory = _factory(0.0, 0.0)
    leaked = Inputs(entries=_entries([]), tokens=_tokens([_token(month="2025-03")]),
                    snapshots=_empty_snapshots())
    with pytest.raises(ValueError, match="include the test month"):
        clv._fit(leaked, {"calibrator": factory, "test_month": "2025-03"})
    clean = Inputs(entries=_entries([]), tokens=_tokens([_token(month="2025-02")]),
                   snapshots=_empty_snapshots())
    state = clv._fit(clean, {"calibrator": factory, "test_month": "2025-03"})
    assert state["n_tokens"] == 1


# ---- F5-CAL: YES-only fit, mirror bias on NO tokens ---------------------------------------------

def test_fit_uses_yes_rows_only_and_drops_mirror_no_rows():
    seen: list = []
    train = [
        _token(match_key="m1", token="YES", kickoff_price=0.30, outcome=0.0),
        _token(match_key="m1", token="NO", kickoff_price=0.70, outcome=1.0),  # mirror: excluded
        _token(match_key="m2", token="YES", kickoff_price=0.50, outcome=1.0),
        _token(match_key="m2", token="NO", kickoff_price=0.50, outcome=0.0),  # mirror: excluded
    ]
    state = clv._fit(Inputs(entries=_entries([]), tokens=_tokens(train), snapshots=_empty_snapshots()),
                     {"calibrator": _factory(0.0, 0.0, seen)})
    p, y, groups = seen[0]
    assert list(p) == [0.30, 0.50]
    assert list(y) == [0.0, 1.0]
    assert list(groups) == ["m1", "m2"]
    assert state["n_tokens"] == 2 and state["n_matches"] == 2


def test_calibration_term_on_no_token_is_the_mirror_of_the_yes_map():
    # _VaryingCal: bias(p) = 0.1 p. YES at 0.60 -> +0.06. NO at 0.40 (= 1 - 0.60) -> fair price is
    # 1 - g(0.60), so bias = -(0.1 * 0.60) = -0.06 (a naive bias(0.40) = +0.04 would be wrong).
    yes = _run([dict(match_key="a", token="YES", price=0.40, kickoff_price=0.60, fee=0.0)],
               lambda p, y, g: _VaryingCal()).row(0, named=True)
    no = _run([dict(match_key="b", token="NO", price=0.40, kickoff_price=0.40, fee=0.0)],
              lambda p, y, g: _VaryingCal()).row(0, named=True)
    assert yes["calib"] == pytest.approx(0.06, abs=1e-12)
    assert no["calib"] == pytest.approx(-0.06, abs=1e-12)
    assert no["clv"] == pytest.approx(0.0, abs=1e-12)
    assert no["edge"] == pytest.approx(-0.06, abs=1e-12)
