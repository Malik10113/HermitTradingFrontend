"""edge2 poisson tests (atom-owned; extend, do not delete the import smoke test)."""

import datetime as dt
import math
import time

import numpy as np
import polars as pl
import pytest

from backend.data.challenge.edge2 import poisson
from backend.data.challenge.edge2.contracts import ENTRY_SCHEMA, ESTIMATE_SCHEMA, SNAPSHOT_SCHEMA, TOKEN_SCHEMA, Inputs

UTC = dt.timezone.utc


def test_poisson_imports():
    assert poisson.__doc__


def test_method_spec():
    m = poisson.METHOD
    assert (m.name, m.phase, m.needs) == ("poisson_cv", "in_play", ("events",))


def _brute_1x2(lh: float, la: float) -> tuple[float, float, float]:
    """Independent full-match 1X2 for Poisson goals truncated at 10, renormalised (test oracle)."""
    def pmf(mu):
        return [math.exp(-mu) * mu**k / math.factorial(k) for k in range(11)]
    ph, pa = pmf(lh), pmf(la)
    h = dr = a = 0.0
    for x in range(11):
        for y in range(11):
            p = ph[x] * pa[y]
            if x > y:
                h += p
            elif x == y:
                dr += p
            else:
                a += p
    tot = h + dr + a
    return h / tot, dr / tot, a / tot


def test_implied_intensities_recovers_known_rates():
    probs = _brute_1x2(1.6, 1.1)
    lh, la = poisson.implied_intensities(*probs)
    assert abs(lh - 1.6) <= 0.01 and abs(la - 1.1) <= 0.01


def test_implied_intensities_normalises_and_is_fast_after_first_call():
    poisson.implied_intensities(0.5, 0.3, 0.2)  # first call builds the grid
    start = time.perf_counter()
    for p in ((0.46, 0.28, 0.26), (0.31, 0.30, 0.39), (0.55, 0.25, 0.20)):
        poisson.implied_intensities(*p)
    per_call = (time.perf_counter() - start) / 3
    assert per_call < 0.05
    a = poisson.implied_intensities(0.5, 0.3, 0.2)
    b = poisson.implied_intensities(5.0, 3.0, 2.0)  # same proportions, different scale
    assert a == b
    with pytest.raises(ValueError):
        poisson.implied_intensities(0.0, 0.0, 0.0)


def test_fair_prices_minute_zero_is_full_match():
    for lh, la in ((1.6, 1.1), (0.7, 2.3)):
        got = poisson.fair_prices(lh, la, 0.0, 0, 0)
        want = _brute_1x2(lh, la)
        assert all(abs(g - w) < 1e-9 for g, w in zip(got, want))


def test_fair_prices_end_of_match_is_current_result():
    assert poisson.fair_prices(1.6, 1.1, 95.0, 1, 0) == (1.0, 0.0, 0.0)
    assert poisson.fair_prices(1.6, 1.1, 120.0, 1, 1) == (0.0, 1.0, 0.0)
    assert poisson.fair_prices(1.6, 1.1, 95.0, 0, 2) == (0.0, 0.0, 1.0)


def test_late_home_lead_raises_p_home():
    level = poisson.fair_prices(1.6, 1.1, 80.0, 0, 0)[0]
    led = poisson.fair_prices(1.6, 1.1, 80.0, 1, 0)[0]
    assert led > level
    probs = poisson.fair_prices(1.6, 1.1, 37.0, 2, 1)
    assert abs(sum(probs) - 1.0) < 1e-12


def _entry(**kw):
    base = {c: None for c in ENTRY_SCHEMA}
    base.update({"condition_id": "c", "league": "L", "ts": dt.datetime(2025, 1, 1, tzinfo=UTC),
                 "month": "2025-01", "phase": "in_play", "minute": 30.0, "fee": 0.0,
                 "outcome": 0.0, "home_score": 0, "away_score": 0})
    base.update(kw)
    return base


def _tokens(mk: str, probs: dict[str, float]) -> list[dict]:
    rows = []
    for leg, p in probs.items():
        for tok, kp in (("YES", p), ("NO", 1.0 - p)):
            rows.append({"match_key": mk, "condition_id": "c", "token": tok, "leg": leg,
                         "league": "L", "month": "2025-01", "kickoff_price": kp, "outcome": None})
    return rows


KICK = {"home": 0.50, "draw": 0.27, "away": 0.23}


def _inputs(entries: list[dict], token_rows: list[dict]) -> Inputs:
    return Inputs(
        entries=pl.DataFrame(entries, schema=ENTRY_SCHEMA),
        tokens=pl.DataFrame(token_rows, schema=TOKEN_SCHEMA),
        snapshots=pl.DataFrame(schema=SNAPSHOT_SCHEMA),
    )


def test_no_token_price_is_one_minus_yes_price():
    yes = _entry(match_key="m1", token="YES", leg="home", price=0.55, fee=0.05 * 0.55 * 0.45)
    no = _entry(match_key="m1", token="NO", leg="home", price=0.45, fee=0.05 * 0.45 * 0.55, outcome=1.0)
    frame = poisson._model_frame(_inputs([yes, no], _tokens("m1", KICK)))
    m = frame.sort("token")["m"].to_list()  # NO, YES
    assert m[0] == pytest.approx(1.0 - m[1], abs=1e-12)
    assert frame["model_ok"].all()


def _shift(c: float, se: float):
    class _Shift:
        kind = "shift"

        def predict(self, p):
            return np.asarray(p, dtype=float) + c

        def bias(self, p):
            p = np.asarray(p, dtype=float)
            return np.full(p.shape, c), np.full(p.shape, se)

    return lambda p, y, g: _Shift()


def test_power_tuned_lambda_bounded_and_leans_to_b_when_b_is_noiseless():
    rng = np.random.default_rng(20261219)  # explicit fixture seed
    a = rng.normal(0.0, 0.2, size=40)
    b = np.full(40, 0.01)  # no noise relative to a
    n = np.ones(40)
    res = poisson._combine(a, b, n, np.zeros(40), 0.0, "match")
    assert 0.0 <= res["lam"] <= 1.0
    assert res["lam"] == pytest.approx(1.0)
    assert res["edge"] == pytest.approx(0.01)


def test_power_tuned_leans_to_a_when_b_is_noisy():
    rng = np.random.default_rng(7)
    a = rng.normal(0.0, 0.05, size=60)
    b = rng.normal(0.0, 1.0, size=60)  # model correction far noisier than the outcome edge
    res = poisson._combine(a, b, np.ones(60), np.zeros(60), 0.0, "match")
    assert res["lam"] < 0.05
    assert res["edge"] == pytest.approx(float(a.mean()), abs=0.02)


def test_power_tuned_lambda_in_unit_interval_for_random_cells():
    rng = np.random.default_rng(12345)
    for _ in range(50):
        k = int(rng.integers(2, 30))
        a = rng.normal(0, 0.3, k)
        b = a * rng.uniform(-1, 1) + rng.normal(0, 0.3, k)
        res = poisson._combine(a, b, rng.integers(1, 5, k).astype(float), np.zeros(k),
                               float(abs(rng.normal(0, 0.05))), "fill")
        assert 0.0 <= res["lam"] <= 1.0
        assert math.isfinite(res["se"]) and res["se"] >= 0.0


def test_single_match_cell_has_no_variance():
    res = poisson._combine(np.array([0.1]), np.array([0.2]), np.array([3.0]), np.array([0.0]), 0.01,
                           "match")
    assert res["lam"] == 0.0 and math.isnan(res["se"]) and res["edge"] == pytest.approx(0.1)


def test_end_to_end_skips_are_counted_and_schema_is_exact():
    rng = np.random.default_rng(20261219)
    token_rows, entries = [], []
    for i in range(12):
        mk = f"m{i}"
        token_rows += _tokens(mk, KICK)
        for minute in (20.0, 50.0):
            hs, as_ = (1, 0) if minute == 20.0 else (0, 0)
            outcome = float(rng.integers(0, 2))
            entries.append(_entry(match_key=mk, token="YES", leg="home", price=0.50, outcome=outcome,
                                  fee=0.05 * 0.25, minute=minute, home_score=hs, away_score=as_))
    # skipped: match without a draw kickoff price, and a null score
    token_rows += [r for r in _tokens("nodraw", KICK) if r["leg"] != "draw"]
    entries.append(_entry(match_key="nodraw", token="YES", leg="home", price=0.5, outcome=1.0,
                          fee=0.0125, minute=30.0, home_score=0, away_score=0))
    entries.append(_entry(match_key="m0", token="YES", leg="away", price=0.23, outcome=0.0,
                          fee=0.0, minute=30.0, home_score=None, away_score=None))
    inp = _inputs(entries, token_rows)
    state = poisson._fit(inp, {"calibrator": _shift(0.02, 0.005)})
    assert state["skipped_train"] == 2
    out = poisson._estimate(state, inp, {"calibrator": _shift(0.02, 0.005)})
    assert out.schema == ESTIMATE_SCHEMA
    assert set(out["estimand"]) == {poisson.ESTIMAND}
    assert int(out["n_entries"].sum()) == 24
    assert all("skipped_entries=" in n for n in out["note"].to_list())
    shipped = out.filter(pl.col("n_entries") > 0)
    assert shipped["calib"].to_list() == pytest.approx([0.02] * shipped.height, abs=1e-9)


def test_missing_calibrator_is_rejected():
    inp = _inputs([], [])
    with pytest.raises(ValueError):
        poisson._fit(inp, {})


def test_weight_must_be_match_or_fill():
    inp = _inputs([], [])
    with pytest.raises(ValueError):
        poisson._estimate({"calibrator": None}, inp, {"weight": "row"})
