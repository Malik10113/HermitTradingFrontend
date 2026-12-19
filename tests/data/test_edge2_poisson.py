"""edge2 poisson tests (atom-owned; extend, do not delete the import smoke test)."""

import datetime as dt
import math
import time

import numpy as np
import polars as pl
import pytest

from backend.data.challenge.edge2 import poisson
from backend.data.challenge.edge2.contracts import (
    ENTRY_SCHEMA,
    ESTIMATE_SCHEMA,
    EVENT_SCHEMA,
    SNAPSHOT_SCHEMA,
    TOKEN_SCHEMA,
    Inputs,
)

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


# --- game clock (F3-004) -------------------------------------------------------------------------

HT, SH = 46.0, 61.0  # halftime at 46', second half starts 15 wallclock minutes later


def test_game_minute_before_break_is_unchanged():
    assert poisson.game_minute(30.0, HT, SH) == 30.0
    assert poisson.game_minute(46.0, HT, SH) == 46.0


def test_game_minute_clock_is_frozen_during_break():
    assert poisson.game_minute(50.0, HT, SH) == HT
    assert poisson.game_minute(60.0, HT, SH) == HT
    assert poisson.game_minute(61.0, HT, SH) == HT  # second_half boundary is continuous


def test_game_minute_after_break_is_shifted_by_break_length():
    assert poisson.game_minute(70.0, HT, SH) == pytest.approx(55.0)
    assert poisson.game_minute(95.0, HT, SH) == pytest.approx(80.0)


def test_breaks_need_both_rows_and_ordered_minutes():
    ev = [
        {"match_key": "ok", "event_ts_s": 1, "minute": 46.0, "kind": "halftime", "is_home": None,
         "home_score": 0, "away_score": 0},
        {"match_key": "ok", "event_ts_s": 2, "minute": 61.0, "kind": "second_half", "is_home": None,
         "home_score": 0, "away_score": 0},
        {"match_key": "half_only", "event_ts_s": 3, "minute": 46.0, "kind": "halftime",
         "is_home": None, "home_score": 0, "away_score": 0},
        {"match_key": "inverted", "event_ts_s": 4, "minute": 60.0, "kind": "halftime",
         "is_home": None, "home_score": 0, "away_score": 0},
        {"match_key": "inverted", "event_ts_s": 5, "minute": 50.0, "kind": "second_half",
         "is_home": None, "home_score": 0, "away_score": 0},
    ]
    frame = pl.DataFrame(ev, schema=EVENT_SCHEMA)
    assert poisson._breaks(frame) == {"ok": (46.0, 61.0)}
    assert poisson._breaks(None) == {}


# --- model frame ----------------------------------------------------------------------------------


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


def _events(keys, ht: float = HT, sh: float = SH) -> pl.DataFrame:
    rows = []
    for mk in keys:
        for kind, minute in (("kickoff", 0.0), ("halftime", ht), ("second_half", sh)):
            rows.append({"match_key": mk, "event_ts_s": 0, "minute": minute, "kind": kind,
                         "is_home": None, "home_score": 0, "away_score": 0})
    return pl.DataFrame(rows, schema=EVENT_SCHEMA)


def _inputs(entries: list[dict], token_rows: list[dict], events: pl.DataFrame | None = None
            ) -> Inputs:
    return Inputs(
        entries=pl.DataFrame(entries, schema=ENTRY_SCHEMA),
        tokens=pl.DataFrame(token_rows, schema=TOKEN_SCHEMA),
        snapshots=pl.DataFrame(schema=SNAPSHOT_SCHEMA),
        events=events,
    )


def test_no_token_price_is_one_minus_yes_price():
    yes = _entry(match_key="m1", token="YES", leg="home", price=0.55, fee=0.05 * 0.55 * 0.45)
    no = _entry(match_key="m1", token="NO", leg="home", price=0.45, fee=0.05 * 0.45 * 0.55, outcome=1.0)
    inp = _inputs([yes, no], _tokens("m1", KICK), _events(["m1"]))
    frame = poisson._model_frame(inp)
    m = frame.sort("token")["m"].to_list()  # NO, YES
    assert m[0] == pytest.approx(1.0 - m[1], abs=1e-12)
    assert frame["model_ok"].all()


def test_model_uses_game_clock_not_wallclock():
    lh, la = poisson._kickoff_intensities(pl.DataFrame(_tokens("m1", KICK), schema=TOKEN_SCHEMA))["m1"]
    rows = [
        _entry(match_key="m1", token="YES", leg="home", price=0.5, minute=50.0, home_score=1,
               away_score=0),  # half-time break: clock frozen at 46'
        _entry(match_key="m1", token="YES", leg="home", price=0.5, minute=46.0, home_score=1,
               away_score=0),
        _entry(match_key="m1", token="YES", leg="home", price=0.5, minute=70.0, home_score=1,
               away_score=0),  # after the break: 70 - 15 = 55 game minutes
    ]
    frame = poisson._model_frame(_inputs(rows, _tokens("m1", KICK), _events(["m1"])))
    got = frame.sort("minute")["m"].to_list()
    want = [poisson.fair_prices(lh, la, g, 1, 0)[0] for g in (46.0, 46.0, 55.0)]
    assert got == pytest.approx(want, abs=1e-12)


def test_missing_halftime_events_are_skipped_and_counted():
    rows = [_entry(match_key=mk, token="YES", leg="home", price=0.5, outcome=1.0, fee=0.0125,
                   minute=40.0) for mk in ("noev", "half_only")]
    token_rows = _tokens("noev", KICK) + _tokens("half_only", KICK)
    half_only = pl.DataFrame([{"match_key": "half_only", "event_ts_s": 0, "minute": HT,
                               "kind": "halftime", "is_home": None, "home_score": 0,
                               "away_score": 0}], schema=EVENT_SCHEMA)
    frame_none = poisson._model_frame(_inputs(rows, token_rows, None))
    assert not frame_none["model_ok"].any()
    assert frame_none["no_halftime"].all()
    assert frame_none["m"].null_count() == frame_none.height  # never a plausible guess

    frame_half = poisson._model_frame(_inputs(rows, token_rows, half_only))
    assert not frame_half["model_ok"].any() and frame_half["no_halftime"].all()

    state = poisson._fit(_inputs(rows, token_rows, None), {"calibrator": _shift(0.0, 0.0)})
    assert state["calibrator"] is None
    assert state["no_halftime_train"] == 2
    out = poisson._estimate(state, _inputs(rows, token_rows, None),
                            {"calibrator": _shift(0.0, 0.0)})
    assert out["n_entries"].to_list() == [0, 0]
    assert all("no_halftime_events=2" in n for n in out["note"].to_list())


# --- estimation -----------------------------------------------------------------------------------


def _shift(c: float, se: float):
    class _Shift:
        kind = "shift"

        def predict(self, p):
            return np.asarray(p, dtype=float) + c

        def bias(self, p):
            p = np.asarray(p, dtype=float)
            return np.full(p.shape, c), np.full(p.shape, se)

    return lambda p, y, g: _Shift()


class _Threshold:
    """Maps model prices >= 0.5 to 0.9 and the rest to 0.1; no parameter uncertainty."""

    kind = "threshold"

    def predict(self, p):
        return np.where(np.asarray(p, dtype=float) >= 0.5, 0.9, 0.1)

    def bias(self, p):
        p = np.asarray(p, dtype=float)
        return self.predict(p) - p, np.zeros(p.shape)


def _season(*, flip: bool = False, seed: int = 20261219):
    """12 matches x (minute 20 and 50) home YES entries, plus a draw-kickoff-less match and a
    null-score row, all with a valid halftime / second_half pair except where noted."""
    rng = np.random.default_rng(seed)
    token_rows, entries = [], []
    for i in range(12):
        mk = f"m{i}"
        token_rows += _tokens(mk, KICK)
        for minute in (20.0, 50.0):
            hs, as_ = (1, 0) if minute == 20.0 else (0, 0)
            outcome = float(rng.integers(0, 2))
            if flip:
                outcome = 1.0 - outcome
            entries.append(_entry(match_key=mk, token="YES", leg="home", price=0.50, outcome=outcome,
                                  fee=0.05 * 0.25, minute=minute, home_score=hs, away_score=as_))
    token_rows += [r for r in _tokens("nodraw", KICK) if r["leg"] != "draw"]
    entries.append(_entry(match_key="nodraw", token="YES", leg="home", price=0.5, outcome=1.0,
                          fee=0.0125, minute=30.0, home_score=0, away_score=0))
    entries.append(_entry(match_key="m0", token="YES", leg="away", price=0.23, outcome=0.0,
                          fee=0.0, minute=30.0, home_score=None, away_score=None))
    keys = [f"m{i}" for i in range(12)] + ["nodraw"]
    return _inputs(entries, token_rows, _events(keys))


def _by_estimand(out: pl.DataFrame, est: str) -> pl.DataFrame:
    return out.filter(pl.col("estimand") == est).sort("price_band", "timing")


def test_predicted_and_selected_rows_exist_per_cell():
    inp = _season()
    cal = _shift(0.02, 0.005)
    state = poisson._fit(inp, {"calibrator": cal})
    out = poisson._estimate(state, inp, {"calibrator": cal})
    assert out.schema == ESTIMATE_SCHEMA
    assert set(out["estimand"]) == {poisson.ESTIMAND_PREDICTED, poisson.ESTIMAND_SELECTED}
    pred, sel = _by_estimand(out, poisson.ESTIMAND_PREDICTED), _by_estimand(out, poisson.ESTIMAND_SELECTED)
    assert pred.height == sel.height > 0
    assert pred.select("price_band", "timing").rows() == sel.select("price_band", "timing").rows()
    assert pred["p_value"].null_count() == pred.height  # informational: never enters BH
    assert pred["clv"].null_count() == pred.height and sel["clv"].null_count() == sel.height
    valid = pred.filter(pl.col("n_entries") > 0)
    assert all("predicted; not an outcome test" in n for n in valid["note"].to_list())
    assert valid["calib"].to_list() == pytest.approx(valid["edge"].to_list(), abs=1e-12)
    assert int(pred["n_entries"].sum()) == 24  # 12 matches x 2 in-play entries; skips excluded
    empty = pred.filter(pl.col("n_entries") == 0)  # the cell holding only the skipped away row
    assert empty.height == 1 and "no_valid_entries" in empty["note"][0]


def test_predicted_edge_is_model_edge_and_ignores_outcomes():
    cal = _shift(0.02, 0.005)
    # seed 2: wins are not split 50/50, so flipping outcomes must move the realised rows
    a, b = _season(seed=2), _season(flip=True, seed=2)
    out_a = poisson._estimate(poisson._fit(a, {"calibrator": cal}), a, {"calibrator": cal})
    out_b = poisson._estimate(poisson._fit(b, {"calibrator": cal}), b, {"calibrator": cal})
    pa = _by_estimand(out_a, poisson.ESTIMAND_PREDICTED)
    pb = _by_estimand(out_b, poisson.ESTIMAND_PREDICTED)
    assert pa["edge"].to_list() == pb["edge"].to_list()  # bit-identical: outcomes never read
    assert pa["se"].to_list() == pb["se"].to_list()
    sa = _by_estimand(out_a, poisson.ESTIMAND_SELECTED)
    sb = _by_estimand(out_b, poisson.ESTIMAND_SELECTED)
    assert sa["edge"].to_list() != sb["edge"].to_list()  # the realised rows do move with outcomes


def test_selected_realised_is_outcome_minus_price_minus_fee_over_positive_entries():
    inp = _season()
    cal = _shift(0.0, 0.0)  # q = m: sign of the model edge is the sign of m - price - fee
    state = poisson._fit(inp, {"calibrator": cal})
    out = poisson._estimate(state, inp, {"calibrator": cal, "weight": "fill"})
    sel = _by_estimand(out, poisson.ESTIMAND_SELECTED)
    frame = poisson._model_frame(inp).filter(pl.col("model_ok"))
    # minute 20 (home 1-0, m ~ 0.79) has positive model edge; minute 50 (0-0, m ~ 0.40) has none
    positive = sel.filter(pl.col("n_entries") > 0)
    assert positive.height == 1
    zero = sel.filter((pl.col("n_entries") == 0) & (pl.col("price_band") == "0.50-0.65"))
    assert zero.height == 1 and "no_positive_predicted_edge" in zero["note"][0]
    for row in positive.iter_rows(named=True):
        cell = frame.filter((pl.col("timing") == row["timing"])
                            & (pl.col("price_band") == row["price_band"]))
        e_hat = cell["m"].to_numpy() - cell["price"].to_numpy() - cell["fee"].to_numpy()
        keep = e_hat > 0
        realised = cell["outcome"].to_numpy() - cell["price"].to_numpy() - cell["fee"].to_numpy()
        assert row["n_entries"] == int(keep.sum())
        assert row["edge"] == pytest.approx(float(realised[keep].mean()), abs=1e-12)


def test_selected_excludes_entries_with_nonpositive_predicted_edge():
    token_rows, entries = [], []
    for i in range(6):
        mk = f"h{i}"
        token_rows += _tokens(mk, KICK)
        entries.append(_entry(match_key=mk, token="YES", leg="home", price=0.40, outcome=0.0,
                              fee=0.012, minute=40.0, home_score=1, away_score=0))  # m ~ 0.79
    for i in range(6):
        mk = f"a{i}"
        token_rows += _tokens(mk, KICK)
        entries.append(_entry(match_key=mk, token="YES", leg="home", price=0.40, outcome=1.0,
                              fee=0.012, minute=40.0, home_score=0, away_score=1))  # m ~ 0.14
    keys = [f"h{i}" for i in range(6)] + [f"a{i}" for i in range(6)]
    inp = _inputs(entries, token_rows, _events(keys))
    cal = lambda p, y, g: _Threshold()  # noqa: E731
    state = poisson._fit(inp, {"calibrator": cal})
    out = poisson._estimate(state, inp, {"calibrator": cal})
    pred = _by_estimand(out, poisson.ESTIMAND_PREDICTED)
    sel = _by_estimand(out, poisson.ESTIMAND_SELECTED)
    assert pred["n_entries"].sum() == 12
    assert sel["n_entries"].sum() == 6  # only the home-led entries have predicted edge > 0
    row = sel.row(0, named=True)
    # home-led outcomes are 0 (realised -0.412 each); away-led outcomes of 1.0 must not leak in
    assert row["edge"] == pytest.approx(-0.4 - 0.012, abs=1e-12)
    assert row["n_matches"] == 6


def test_single_match_cell_has_no_variance():
    inp = _inputs(
        [_entry(match_key="solo", token="YES", leg="home", price=0.40, outcome=1.0, fee=0.012,
                minute=40.0, home_score=1, away_score=0)],
        _tokens("solo", KICK), _events(["solo"]))
    cal = lambda p, y, g: _Threshold()  # noqa: E731
    out = poisson._estimate(poisson._fit(inp, {"calibrator": cal}), inp, {"calibrator": cal})
    assert out["se"].null_count() == out.height  # no variance for one match, either estimand
    sel = _by_estimand(out, poisson.ESTIMAND_SELECTED)
    assert sel.row(0, named=True)["edge"] == pytest.approx(1.0 - 0.40 - 0.012, abs=1e-12)
    assert "single_match_cell" in sel.row(0, named=True)["note"]


def test_end_to_end_skips_are_counted_and_schema_is_exact():
    inp = _season()
    cal = _shift(0.02, 0.005)
    state = poisson._fit(inp, {"calibrator": cal})
    assert state["skipped_train"] == 2
    assert state["no_halftime_train"] == 0
    out = poisson._estimate(state, inp, {"calibrator": cal})
    assert out.schema == ESTIMATE_SCHEMA
    assert all("skipped_entries=" in n and "no_halftime_events=" in n for n in out["note"].to_list())
    assert int(out.filter(pl.col("estimand") == poisson.ESTIMAND_PREDICTED)["n_entries"].sum()) == 24


def test_missing_calibrator_is_rejected():
    inp = _inputs([], [])
    with pytest.raises(ValueError):
        poisson._fit(inp, {})


def test_weight_must_be_match_or_fill():
    inp = _inputs([], [])
    with pytest.raises(ValueError):
        poisson._estimate({"calibrator": None}, inp, {"weight": "row"})
