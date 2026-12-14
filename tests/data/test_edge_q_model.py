"""Tests for the edge q model (C2).  Synthetic inputs only; no network, no var/, no sibling repo."""

from __future__ import annotations

import json
import math

import numpy as np
import polars as pl
import pytest

from backend.data.copy_trade.edge import baselines as B
from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge import q_model as Q

_REAL_FIT_LOGISTIC = B._fit_logistic


def _train(rows: list[tuple], features: tuple[str, ...] = ()) -> pl.DataFrame:
    """rows: (m, y, weight, *feature values) with None for null."""

    cols = {"m": [], "y": [], "weight": []}
    for f in features:
        cols[f] = []
    for row in rows:
        cols["m"].append(row[0])
        cols["y"].append(row[1])
        cols["weight"].append(row[2])
        for j, f in enumerate(features):
            cols[f].append(row[3 + j])
    return pl.DataFrame(cols, schema={k: pl.Float64 for k in cols})


def _synthetic(n: int, seed: int, effect: tuple[float, float] | None) -> pl.DataFrame:
    """Market price m ~ U(0.05, 0.95); y ~ Bernoulli(sigmoid(logit(m) + effect . x)).

    ``effect=None`` means the true correction is zero (q equals m).  The seed is explicit.
    """

    rng = np.random.default_rng(seed)
    m = rng.uniform(0.05, 0.95, n)
    x1 = rng.normal(size=n)
    x2 = rng.normal(size=n)
    eta = np.log(m) - np.log1p(-m)
    if effect is not None:
        eta = eta + effect[0] * x1 + effect[1] * x2
    p = 1.0 / (1.0 + np.exp(-eta))
    y = (rng.random(n) < p).astype(float)
    return pl.DataFrame(
        {"m": m, "y": y, "weight": np.ones(n), "x1": x1, "x2": x2},
    )


# ---------------------------------------------------------------------------
# Known answers
# ---------------------------------------------------------------------------


def test_offset_only_known_answer_intercept_is_log_odds_of_fraction():
    # m = 0.5 everywhere, so the offset is 0 and the intercept solves sigmoid(b0) = 3/4.
    train = _train([(0.5, 1, 1.0), (0.5, 1, 1.0), (0.5, 1, 1.0), (0.5, 0, 1.0)])
    model = Q.fit_q_model(train, [])
    assert model["coef"] == pytest.approx([math.log(3.0)], abs=1e-6)
    assert model["features"] == [] and model["indicators"] == []
    assert model["n_train"] == 4 and model["n_dropped"] == 0
    q = Q.predict_q(model, pl.DataFrame({"m": [0.5, 0.5]}))
    assert q.to_list() == pytest.approx([0.75, 0.75], abs=1e-6)


def test_offset_only_calibrated_price_is_returned_unchanged():
    # m = 0.25 and one win in four: the calibrated intercept is 0, so q equals m.
    train = _train([(0.25, 1, 1.0), (0.25, 0, 1.0), (0.25, 0, 1.0), (0.25, 0, 1.0)])
    model = Q.fit_q_model(train, [])
    assert model["coef"][0] == pytest.approx(0.0, abs=1e-6)
    q = Q.predict_q(model, pl.DataFrame({"m": [0.25]}))
    assert q.to_list() == pytest.approx([0.25], abs=1e-6)


def test_weighted_known_answer_matches_weight_ratio():
    # Weight 3 on the wins and 1 on the loss gives the same effective fraction, 3/4.
    train = _train([(0.5, 1, 3.0), (0.5, 0, 1.0)])
    model = Q.fit_q_model(train, [])
    assert model["coef"][0] == pytest.approx(math.log(3.0), abs=1e-6)


# ---------------------------------------------------------------------------
# Statistical recovery (explicit seeds)
# ---------------------------------------------------------------------------


def test_offset_model_recovers_zero_coefficients_when_q_equals_m():
    train = _synthetic(20000, seed=11, effect=None)
    model = Q.fit_q_model(train, ["x1", "x2"])
    assert model["indicators"] == []  # no nulls, so no missing indicator
    assert all(abs(v) < 0.06 for v in model["coef"]), model["coef"]


def test_true_feature_effect_recovers_sign_and_size():
    train = _synthetic(20000, seed=12, effect=(1.0, -0.5))
    model = Q.fit_q_model(train, ["x1", "x2"])
    b1, b2 = model["coef"][1], model["coef"][2]
    # x1 and x2 are standard normal, so standardised and raw coefficients agree to within sampling error.
    assert b1 > 0 and b2 < 0
    assert b1 == pytest.approx(1.0, abs=0.15)
    assert b2 == pytest.approx(-0.5, abs=0.15)
    q_hi = Q.predict_q(model, pl.DataFrame({"m": [0.5, 0.5], "x1": [2.0, -2.0], "x2": [0.0, 0.0]}))
    assert q_hi[0] > 0.5 > q_hi[1]


# ---------------------------------------------------------------------------
# Null handling, imputation and indicators
# ---------------------------------------------------------------------------


def test_null_outcome_price_and_weight_rows_are_dropped_and_counted():
    rows = [
        (0.5, 1, 1.0),
        (0.5, 1, 1.0),
        (0.5, 1, 1.0),
        (0.5, 0, 1.0),
        (None, 1, 1.0),     # null price
        (0.5, None, 1.0),   # null outcome
        (float("nan"), 0, 1.0),  # NaN price
        (0.5, 1, None),     # null weight
    ]
    model = Q.fit_q_model(_train(rows), [])
    assert model["n_train"] == 4
    assert model["n_dropped"] == 4
    assert model["coef"][0] == pytest.approx(math.log(3.0), abs=1e-6)


def test_dropped_rows_do_not_feed_the_training_median():
    base = [(0.5, 1, 1.0, 1.0), (0.5, 1, 1.0, 2.0), (0.5, 1, 1.0, 3.0), (0.5, 0, 1.0, 4.0)]
    dropped = [
        (None, 1, 1.0, 1000.0),
        (0.5, None, 1.0, 1000.0),
        (float("nan"), 0, 1.0, 1000.0),
        (0.5, 1, None, 1000.0),
    ]
    model = Q.fit_q_model(_train(base + dropped, ("f",)), ["f"])
    assert model["n_train"] == 4 and model["n_dropped"] == 4
    assert model["medians"] == pytest.approx([2.5])
    assert model["means"] == pytest.approx([2.5])
    assert model["sds"] == pytest.approx([math.sqrt(1.25)])
    assert model["indicators"] == []


def test_feature_null_gets_missing_indicator_and_median_imputation():
    rows = [
        (0.5, 1, 1.0, 1.0),
        (0.5, 0, 1.0, 2.0),
        (0.5, 1, 1.0, None),
        (0.5, 0, 1.0, 4.0),
        (0.5, 1, 1.0, 5.0),
        (0.5, 0, 1.0, 6.0),
    ]
    model = Q.fit_q_model(_train(rows, ("f",)), ["f"])
    assert model["indicators"] == ["f"]
    observed = [1.0, 2.0, 4.0, 5.0, 6.0]
    assert model["medians"] == pytest.approx([float(np.median(observed))])
    assert len(model["coef"]) == 1 + 1 + 1  # intercept, f, f__missing

    b0, b_f, b_miss = model["coef"]
    med, mean, sd = model["medians"][0], model["means"][0], model["sds"][0]
    # Null feature: imputed median, indicator 1.
    expected_null = 1.0 / (1.0 + math.exp(-(b0 + b_f * ((med - mean) / sd) + b_miss)))
    # Observed feature at the median: indicator 0.
    expected_obs = 1.0 / (1.0 + math.exp(-(b0 + b_f * ((med - mean) / sd))))
    q = Q.predict_q(model, pl.DataFrame({"m": [0.5, 0.5], "f": [None, med]}, schema={"m": pl.Float64, "f": pl.Float64}))
    assert q[0] == pytest.approx(expected_null, abs=1e-9)
    assert q[1] == pytest.approx(expected_obs, abs=1e-9)


def test_null_price_gives_null_q():
    model = Q.fit_q_model(_train([(0.5, 1, 1.0), (0.5, 1, 1.0), (0.5, 0, 1.0)]), [])
    q = Q.predict_q(model, pl.DataFrame({"m": [None, float("nan"), 0.5]}, schema={"m": pl.Float64}))
    assert q[0] is None and q[1] is None
    assert q[2] is not None


def test_all_null_training_feature_is_dropped_for_the_fold():
    # Book-style feature: null on every training row (no book data before 2026).
    # It must be dropped, with no median, no standardisation and no missing indicator.
    rows = [
        (0.5, 1, 1.0, 1.0, None),
        (0.5, 0, 1.0, 2.0, None),
        (0.5, 1, 1.0, 4.0, None),
        (0.5, 0, 1.0, 5.0, None),
    ]
    model = Q.fit_q_model(_train(rows, ("f", "spread")), ["f", "spread"])
    assert model["dropped_features"] == ["spread"]
    assert model["features"] == ["f"]
    assert model["indicators"] == []  # f has no nulls, and spread's indicator is dropped with it
    assert len(model["medians"]) == len(model["means"]) == len(model["sds"]) == 1
    assert len(model["coef"]) == 1 + 1
    json.loads(json.dumps(model))  # still JSON-serialisable


def test_predict_ignores_dropped_features_and_their_indicators():
    rows = [
        (0.5, 1, 1.0, 1.0, None),
        (0.5, 0, 1.0, None, None),   # f null -> indicator kept
        (0.5, 1, 1.0, 4.0, None),
        (0.5, 0, 1.0, 5.0, None),
    ]
    model = Q.fit_q_model(_train(rows, ("f", "spread")), ["f", "spread"])
    assert model["dropped_features"] == ["spread"]
    assert model["indicators"] == ["f"]
    # Frame without the dropped column works and needs no spread column at all.
    bare = pl.DataFrame({"m": [0.5, 0.5], "f": [2.0, None]}, schema={"m": pl.Float64, "f": pl.Float64})
    q_bare = Q.predict_q(model, bare)
    # Adding a spread column with arbitrary values must not change q.
    with_spread = bare.with_columns(pl.Series("spread", [123.0, None], dtype=pl.Float64))
    assert Q.predict_q(model, with_spread).to_list() == pytest.approx(q_bare.to_list(), abs=1e-12)
    # Still a null feature in a kept column triggers its indicator (predict uses the stored model).
    assert q_bare[1] is not None


def test_missing_columns_are_named_in_the_error():
    with pytest.raises(KeyError, match="nope"):
        Q.fit_q_model(_train([(0.5, 1, 1.0)]), ["nope"])
    model = Q.fit_q_model(_train([(0.5, 1, 1.0), (0.5, 0, 1.0)]), [])
    with pytest.raises(KeyError, match="m"):
        Q.predict_q(model, pl.DataFrame({"x": [1.0]}))


# ---------------------------------------------------------------------------
# Convergence retry
# ---------------------------------------------------------------------------


def test_non_convergence_retries_once_at_ten_times_c(monkeypatch):
    # The retry wrapper is under test; the IRLS solver is replaced by a stub that fails once.
    calls: list[float] = []

    def fail_then_real(X, y, w, off, c):
        calls.append(c)
        if len(calls) == 1:
            raise RuntimeError("no convergence")
        return _REAL_FIT_LOGISTIC(X, y, w, off, c)

    monkeypatch.setattr(B, "_fit_logistic", fail_then_real)
    train = _train([(0.5, 1, 1.0), (0.5, 1, 1.0), (0.5, 1, 1.0), (0.5, 0, 1.0)])
    model = Q.fit_q_model(train, [], c=0.5)
    assert calls == [0.5, 5.0]
    assert model["c"] == 5.0
    assert model["coef"][0] == pytest.approx(math.log(3.0), abs=1e-6)


def test_second_non_convergence_is_reraised(monkeypatch):
    calls: list[float] = []

    def always_fail(X, y, w, off, c):
        calls.append(c)
        raise RuntimeError("no convergence")

    monkeypatch.setattr(B, "_fit_logistic", always_fail)
    train = _train([(0.5, 1, 1.0), (0.5, 0, 1.0)])
    with pytest.raises(RuntimeError, match="no convergence"):
        Q.fit_q_model(train, [], c=1.0)
    assert calls == [1.0, 10.0]


# ---------------------------------------------------------------------------
# Determinism and serialisation
# ---------------------------------------------------------------------------


def test_fit_and_predict_are_deterministic_and_json_round_trip():
    train = _synthetic(3000, seed=21, effect=(0.8, 0.0))
    first = Q.fit_q_model(train, ["x1", "x2"])
    second = Q.fit_q_model(train, ["x1", "x2"])
    assert first == second
    restored = json.loads(json.dumps(first))
    assert restored == first
    frame = train.select("m", "x1", "x2").head(50)
    assert Q.predict_q(first, frame).to_list() == Q.predict_q(restored, frame).to_list()


# ---------------------------------------------------------------------------
# decide
# ---------------------------------------------------------------------------


def _dec(rows: list[dict]) -> pl.DataFrame:
    schema = {
        "token_key": pl.Utf8, "match_key": pl.Utf8, "ts_s": pl.Int64, "month": pl.Utf8,
        "q": pl.Float64, "a": pl.Float64, "fee": pl.Float64, "hazard": pl.Float64,
    }
    base = {"match_key": "m1", "month": "2026-02", "hazard": None}
    return pl.DataFrame([{**base, **r} for r in rows], schema=schema)


def _acted(out: pl.DataFrame) -> set[tuple[str, int]]:
    return {(t, s) for t, s, a in out.select("token_key", "ts_s", "acted").iter_rows() if a}


def test_first_positive_instant_per_token_only():
    frame = _dec([
        {"token_key": "A", "ts_s": 10, "q": 0.40, "a": 0.50, "fee": 0.0},   # -0.10
        {"token_key": "A", "ts_s": 20, "q": 0.60, "a": 0.50, "fee": 0.01},  # +0.09 first act
        {"token_key": "A", "ts_s": 30, "q": 0.70, "a": 0.50, "fee": 0.0},   # +0.20, not first
        {"token_key": "B", "ts_s": 5, "q": None, "a": 0.40, "fee": 0.0},    # null never acts
        {"token_key": "B", "ts_s": 15, "q": 0.50, "a": 0.40, "fee": 0.0},   # +0.10 first act
        {"token_key": "C", "ts_s": 1, "q": 0.50, "a": 0.50, "fee": 0.0},    # exactly 0: not > theta
        {"token_key": "C", "ts_s": 2, "q": 0.55, "a": 0.50, "fee": 0.0},    # +0.05 first act
    ])
    out = Q.decide(frame, model_id="test-model")
    assert _acted(out) == {("A", 20), ("B", 15), ("C", 2)}
    net = dict(((t, s), v) for t, s, v in out.select("token_key", "ts_s", "net_edge_est").iter_rows())
    assert net[("A", 20)] == pytest.approx(0.09)
    assert net[("B", 5)] is None
    assert net[("C", 1)] == pytest.approx(0.0)


def test_theta_raises_the_acting_bar():
    frame = _dec([
        {"token_key": "A", "ts_s": 1, "q": 0.55, "a": 0.50, "fee": 0.0},   # +0.05
        {"token_key": "A", "ts_s": 2, "q": 0.70, "a": 0.50, "fee": 0.0},   # +0.20
    ])
    assert _acted(Q.decide(frame, theta=0.10, model_id="m")) == {("A", 2)}


def test_hazard_gating_blocks_null_and_below_cut():
    frame = _dec([
        {"token_key": "D", "ts_s": 10, "q": 0.6, "a": 0.4, "fee": 0.0, "hazard": 0.10},  # blocked
        {"token_key": "D", "ts_s": 20, "q": 0.6, "a": 0.4, "fee": 0.0, "hazard": None},  # blocked
        {"token_key": "D", "ts_s": 30, "q": 0.6, "a": 0.4, "fee": 0.0, "hazard": 0.30},  # acts
        {"token_key": "D", "ts_s": 40, "q": 0.6, "a": 0.4, "fee": 0.0, "hazard": 0.25},  # >= cut, not first
    ])
    out = Q.decide(frame, hazard_cut=0.25, model_id="m")
    assert _acted(out) == {("D", 30)}
    net = dict(((s), v) for s, v in out.select("ts_s", "net_edge_est").iter_rows())
    assert net[10] is None and net[20] is None
    assert net[30] == pytest.approx(0.2)
    hz = dict(((s), v) for s, v in out.select("ts_s", "hazard").iter_rows())
    assert hz[10] == pytest.approx(0.10) and hz[20] is None  # hazard is recorded, not overwritten


def test_without_hazard_cut_hazard_does_not_gate():
    frame = _dec([
        {"token_key": "D", "ts_s": 10, "q": 0.6, "a": 0.4, "fee": 0.0, "hazard": 0.10},
        {"token_key": "D", "ts_s": 20, "q": 0.6, "a": 0.4, "fee": 0.0, "hazard": None},
    ])
    assert _acted(Q.decide(frame, model_id="m")) == {("D", 10)}


def test_hazard_quantile_requires_an_explicit_cut():
    frame = _dec([{"token_key": "D", "ts_s": 10, "q": 0.6, "a": 0.4, "fee": 0.0, "hazard": 0.1}])
    with pytest.raises(ValueError, match="hazard_cut"):
        Q.decide(frame, hazard_quantile=0.75, hazard_cut=None, model_id="m")
    # With a fixed cut the quantile is informational only.
    out = Q.decide(frame, hazard_quantile=0.75, hazard_cut=0.05, model_id="m")
    assert _acted(out) == {("D", 10)}


def test_null_inputs_never_act():
    frame = _dec([
        {"token_key": "E", "ts_s": 1, "q": 0.9, "a": None, "fee": 0.0},
        {"token_key": "E", "ts_s": 2, "q": 0.9, "a": 0.5, "fee": None},
        {"token_key": "E", "ts_s": 3, "q": float("nan"), "a": 0.5, "fee": 0.0},
    ])
    out = Q.decide(frame, model_id="m")
    assert _acted(out) == set()
    assert out["net_edge_est"].null_count() == 3


def test_decide_output_conforms_to_schema_sorted_and_order_invariant():
    frame = _dec([
        {"token_key": "B", "ts_s": 15, "q": 0.5, "a": 0.4, "fee": 0.0},
        {"token_key": "A", "ts_s": 20, "q": 0.6, "a": 0.5, "fee": 0.01},
        {"token_key": "A", "ts_s": 10, "q": 0.4, "a": 0.5, "fee": 0.0},
    ])
    out = Q.decide(frame, model_id="model-x")
    C.check_schema(out, C.DECISION_SCHEMA)
    assert out.select("token_key", "ts_s").rows() == [("A", 10), ("A", 20), ("B", 15)]
    assert set(out["model_id"].to_list()) == {"model-x"}
    assert Q.decide(frame.reverse(), model_id="model-x").equals(out)


def test_decide_rejects_duplicate_token_instant_and_bad_model_id():
    frame = _dec([
        {"token_key": "A", "ts_s": 10, "q": 0.6, "a": 0.5, "fee": 0.0},
        {"token_key": "A", "ts_s": 10, "q": 0.7, "a": 0.5, "fee": 0.0},
    ])
    with pytest.raises(ValueError, match="duplicate"):
        Q.decide(frame, model_id="m")
    with pytest.raises(ValueError, match="model_id"):
        Q.decide(_dec([{"token_key": "A", "ts_s": 10, "q": 0.6, "a": 0.5, "fee": 0.0}]), model_id="")
