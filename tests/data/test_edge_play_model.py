"""Tests for the edge play model (C1, plan §3.2).  Synthetic inputs only; no network, no var/, no sibling repo.

Known-answer numbers are computed by hand in the comments.  The retry test replaces
``baselines._fit_logistic`` (a dependency, not the unit under test) to force the
non-convergence branch; every other test runs the real numpy IRLS fit.
"""

from __future__ import annotations

import json
import math
import statistics

import numpy as np
import polars as pl
import pytest

from backend.data.copy_trade.edge import play_model as P


def _hand_model(features, coef, *, indicators=(), medians=None, means=None, sds=None):
    """A model dict with explicit parameters (identity transforms unless given)."""

    names = list(features)
    return {
        "features": names,
        "indicators": list(indicators),
        "medians": medians or {f: 0.0 for f in names},
        "means": means or {f: 0.0 for f in names},
        "sds": sds or {f: 1.0 for f in names},
        "coef": list(coef),
        "c": 1.0,
        "n_train": 0,
        "base_rate": 0.5,
        "all_null": [],
    }


# ---------------------------------------------------------------------------
# diagnostics: weighted AUC
# ---------------------------------------------------------------------------


def _auc_for(p, y, w):
    """AUC for predictions exactly ``p``: the identity model feeds logit(p) through the sigmoid."""

    model = _hand_model(["x"], [0.0, 1.0])
    frame = pl.DataFrame(
        {"x": [math.log(v / (1.0 - v)) for v in p], "label": y, "weight": w},
        schema_overrides={"label": pl.Int8},
    )
    return P.diagnostics(model, frame)["auc"]


def test_auc_perfect_separation_and_reversed():
    assert _auc_for([0.1, 0.2, 0.7, 0.9], [0, 0, 1, 1], [1, 1, 1, 1]) == pytest.approx(1.0)
    assert _auc_for([0.1, 0.2, 0.7, 0.9], [1, 1, 0, 0], [1, 1, 1, 1]) == pytest.approx(0.0)


def test_auc_all_tied_is_one_half():
    assert _auc_for([0.4, 0.4, 0.4, 0.4], [0, 1, 0, 1], [1, 1, 1, 1]) == pytest.approx(0.5)


def test_auc_unweighted_hand_case_without_ties():
    # positives 0.3, 0.7; negatives 0.1, 0.5.  Pairs won: (0.3>0.1), (0.7>0.1), (0.7>0.5); lost: (0.3<0.5).
    assert _auc_for([0.1, 0.3, 0.5, 0.7], [0, 1, 0, 1], [1, 1, 1, 1]) == pytest.approx(3 / 4)


def test_auc_weighted_with_ties_hand_case():
    # p=[0.2,0.2,0.6,0.9], y=[0,1,1,0], w=[1,2,3,4].
    # positive weights: 2 at 0.2, 3 at 0.6.  negative weights: 1 at 0.2, 4 at 0.9.
    # pair weights: (0.2+,0.2-) tie -> 0.5*2*1 = 1; (0.2+,0.9-) lost -> 0;
    #               (0.6+,0.2-) won -> 3*1 = 3;      (0.6+,0.9-) lost -> 0.
    # AUC = (1 + 3) / (W_pos * W_neg) = 4 / (5 * 5) = 0.16
    assert _auc_for([0.2, 0.2, 0.6, 0.9], [0, 1, 1, 0], [1, 2, 3, 4]) == pytest.approx(0.16)


def test_auc_is_none_without_both_classes():
    assert _auc_for([0.2, 0.6], [1, 1], [1, 1]) is None
    assert _auc_for([0.2, 0.6], [0, 0], [1, 1]) is None


def test_auc_zero_weight_rows_do_not_count():
    # the zero-weight positive at 0.99 would otherwise win every pair
    assert _auc_for([0.1, 0.7, 0.99], [0, 1, 1], [1, 1, 0]) == pytest.approx(1.0)


# ---------------------------------------------------------------------------
# diagnostics: log-loss, base rate, mean prediction
# ---------------------------------------------------------------------------


def test_log_loss_base_rate_and_mean_pred_by_hand():
    # predictions p = [0.5, 0.25] (logits 0 and ln(1/3)); y = [1, 0]; w = [1, 3]
    # log-loss = (1*(-ln 0.5) + 3*(-ln 0.75)) / 4
    # base rate = 1/4 ; mean prediction = (1*0.5 + 3*0.25) / 4 = 0.3125
    model = _hand_model(["x"], [0.0, 1.0])
    test = pl.DataFrame({"x": [0.0, math.log(1 / 3)], "label": [1, 0], "weight": [1.0, 3.0]})
    out = P.diagnostics(model, test)
    expected_ll = (-math.log(0.5) + 3 * (-math.log(0.75))) / 4
    assert out["log_loss"] == pytest.approx(expected_ll, rel=1e-12)
    assert out["base_rate"] == pytest.approx(0.25)
    assert out["mean_pred"] == pytest.approx(0.3125)
    assert out["weight_sum"] == pytest.approx(4.0)
    assert out["n_rows"] == 2


def test_diagnostics_are_json_serialisable():
    model = _hand_model(["x"], [0.0, 1.0])
    test = pl.DataFrame({"x": [0.0, 1.0, -1.0], "label": [1, 0, 0], "weight": [1.0, 2.0, 1.0]})
    out = P.diagnostics(model, test)
    assert json.loads(json.dumps(out)) == out


def test_calibration_has_ten_equal_weight_bins_with_known_contents():
    # ten rows, unit weight, predictions 0.05, 0.15, ..., 0.95 and labels alternating.
    # Each row is alone in its bin; bin k holds exactly row k.
    preds = [0.05 + 0.1 * k for k in range(10)]
    labels = [k % 2 for k in range(10)]
    model = _hand_model(["x"], [0.0, 1.0])
    test = pl.DataFrame(
        {"x": [math.log(p / (1 - p)) for p in preds], "label": labels, "weight": [1.0] * 10}
    )
    bins = P.diagnostics(model, test)["calibration"]
    assert [b["bin"] for b in bins] == list(range(10))
    for k, b in enumerate(bins):
        assert b["n_rows"] == 1
        assert b["weight"] == pytest.approx(1.0)
        assert b["mean_pred"] == pytest.approx(preds[k])
        assert b["obs_rate"] == pytest.approx(labels[k])
        assert b["p_min"] == pytest.approx(preds[k])
        assert b["p_max"] == pytest.approx(preds[k])


def test_calibration_empty_bins_carry_none_not_zero():
    model = _hand_model(["x"], [0.0, 1.0])
    test = pl.DataFrame({"x": [0.0, 0.0], "label": [1, 0], "weight": [1.0, 1.0]})
    bins = P.diagnostics(model, test)["calibration"]
    assert len(bins) == 10
    # both rows tie at 0.5: they share one group whose midpoint is 0.5 -> bin 5
    assert bins[5]["n_rows"] == 2
    assert bins[5]["obs_rate"] == pytest.approx(0.5)
    empty = bins[0]
    assert empty["n_rows"] == 0 and empty["mean_pred"] is None and empty["obs_rate"] is None


def test_labels_absent_raise():
    model = _hand_model(["x"], [0.0, 1.0])
    with pytest.raises(KeyError):
        P.diagnostics(model, pl.DataFrame({"x": [0.0], "weight": [1.0]}))
    with pytest.raises(ValueError):
        P.diagnostics(
            model,
            pl.DataFrame({"x": [0.0], "label": [None], "weight": [1.0]}, schema_overrides={"label": pl.Int8}),
        )
    with pytest.raises(ValueError):
        P.diagnostics(model, pl.DataFrame({"x": [0.0], "label": [2], "weight": [1.0]}))


def test_predict_missing_feature_column_raises():
    model = _hand_model(["x"], [0.0, 1.0])
    with pytest.raises(KeyError):
        P.predict_hazard(model, pl.DataFrame({"y": [1.0]}))


# ---------------------------------------------------------------------------
# fit: imputation, standardisation, indicators
# ---------------------------------------------------------------------------


def _train_with_nulls():
    return pl.DataFrame(
        {
            "label": [0, 1, 0, 1, 1],
            "weight": [1.0, 1.0, 2.0, 1.0, 0.5],
            "x": [1.0, None, 3.0, 100.0, None],
            "z": [0.5, -0.5, 0.25, -0.25, 1.0],
        }
    )


def test_median_mean_sd_come_from_training_fold_by_hand():
    model = P.fit_play_model(_train_with_nulls(), ["x", "z"], c=1.0)
    # median of non-null x = median(1, 3, 100) = 3.0
    assert model["medians"]["x"] == pytest.approx(3.0)
    # imputed x = [1, 3, 3, 100, 3]; mean = 22.0 ; population sd computed by the stdlib
    imputed = [1.0, 3.0, 3.0, 100.0, 3.0]
    assert model["means"]["x"] == pytest.approx(statistics.fmean(imputed))
    assert model["sds"]["x"] == pytest.approx(statistics.pstdev(imputed))
    assert model["medians"]["z"] == pytest.approx(statistics.median([0.5, -0.5, 0.25, -0.25, 1.0]))
    assert model["n_train"] == 5
    assert model["all_null"] == []


def test_base_rate_is_weighted():
    model = P.fit_play_model(_train_with_nulls(), ["x", "z"], c=1.0)
    # sum(w*y) = 0*1 + 1*1 + 0*2 + 1*1 + 1*0.5 = 2.5 ; sum(w) = 5.5
    assert model["base_rate"] == pytest.approx(2.5 / 5.5)


def test_model_uses_only_training_frame_medians_not_test_values():
    train = _train_with_nulls()
    model = P.fit_play_model(train, ["x"], c=1.0)
    test = pl.DataFrame({"label": [0, 1], "weight": [1.0, 1.0], "x": [None, 1e9], "z": [0.0, 0.0]})
    # the test frame's extreme value does not move the stored parameters
    assert model["medians"]["x"] == pytest.approx(3.0)
    assert model == P.fit_play_model(train, ["x"], c=1.0)
    # a null at test time is imputed with the training median (3.0); the only difference from
    # passing 3.0 explicitly is the missing-indicator term
    null_row = P.predict_hazard(model, pl.DataFrame({"x": [None], "label": [0], "weight": [1.0]}))[0]
    median_row = P.predict_hazard(model, pl.DataFrame({"x": [3.0], "label": [0], "weight": [1.0]}))[0]
    logit = lambda p: math.log(p / (1.0 - p))  # noqa: E731
    assert logit(null_row) - logit(median_row) == pytest.approx(model["coef"][-1], abs=1e-9)
    assert P.diagnostics(model, test)["n_rows"] == 2


def test_missing_indicator_columns_only_for_features_with_nulls():
    model = P.fit_play_model(_train_with_nulls(), ["x", "z"], c=1.0)
    assert model["indicators"] == ["x"]
    assert P.indicator_name("x") == "x_missing"
    # coef = [intercept, x, z, x_missing]
    assert len(model["coef"]) == 4


def test_indicator_coefficient_is_the_only_difference_for_null_rows():
    model = P.fit_play_model(_train_with_nulls(), ["x", "z"], c=1.0)
    frame = pl.DataFrame(
        {"label": [0, 0], "weight": [1.0, 1.0], "x": [None, 3.0], "z": [0.0, 0.0]}
    )
    p = P.predict_hazard(model, frame).to_numpy()
    logit = np.log(p / (1 - p))
    # both rows impute x=3.0 and z=0.0; the only difference is the indicator term
    assert logit[0] - logit[1] == pytest.approx(model["coef"][-1], abs=1e-9)


def test_all_null_feature_imputes_zero_and_is_recorded():
    train = pl.DataFrame({"label": [0, 1, 1], "weight": [1.0, 1.0, 1.0], "x": [None, None, None], "z": [1.0, 2.0, 4.0]})
    model = P.fit_play_model(train, ["x", "z"], c=1.0)
    assert model["medians"]["x"] == 0.0
    assert model["means"]["x"] == 0.0
    assert model["sds"]["x"] == 1.0
    assert model["all_null"] == ["x"]
    assert "x" in model["indicators"]
    assert np.isfinite(P.predict_hazard(model, train).to_numpy()).all()


def test_constant_feature_gets_sd_one():
    train = pl.DataFrame({"label": [0, 1, 1], "weight": [1.0, 1.0, 1.0], "x": [2.5, 2.5, 2.5]})
    model = P.fit_play_model(train, ["x"], c=1.0)
    assert model["sds"]["x"] == 1.0
    assert model["means"]["x"] == 2.5
    assert model["indicators"] == []


def test_non_finite_feature_values_are_rejected():
    train = pl.DataFrame({"label": [0, 1], "weight": [1.0, 1.0], "x": [1.0, float("nan")]})
    with pytest.raises(ValueError):
        P.fit_play_model(train, ["x"], c=1.0)


def test_fit_requires_label_weight_and_feature_columns():
    with pytest.raises(KeyError):
        P.fit_play_model(pl.DataFrame({"weight": [1.0], "x": [1.0]}), ["x"])
    with pytest.raises(KeyError):
        P.fit_play_model(pl.DataFrame({"label": [1], "x": [1.0]}), ["x"])
    with pytest.raises(KeyError):
        P.fit_play_model(pl.DataFrame({"label": [1], "weight": [1.0]}), ["x"])


def test_fit_rejects_null_label_and_non_binary_label():
    base = {"weight": [1.0, 1.0], "x": [1.0, 2.0]}
    with pytest.raises(ValueError):
        P.fit_play_model(pl.DataFrame({"label": [1, None], **base}, schema_overrides={"label": pl.Int8}), ["x"])
    with pytest.raises(ValueError):
        P.fit_play_model(pl.DataFrame({"label": [0, 2], **base}), ["x"])


def test_duplicate_features_rejected():
    with pytest.raises(ValueError):
        P.fit_play_model(_train_with_nulls(), ["x", "x"])


# ---------------------------------------------------------------------------
# fit: optimality and weights
# ---------------------------------------------------------------------------


def test_intercept_only_fit_recovers_weighted_base_rate():
    # With no features the unpenalised intercept satisfies sigmoid(b0) = weighted base rate.
    train = _train_with_nulls()
    model = P.fit_play_model(train, [], c=1.0)
    p = P.predict_hazard(model, train.select("label", "weight")).to_numpy()
    assert np.allclose(p, 2.5 / 5.5, atol=1e-7)


def test_fit_satisfies_penalised_score_equations():
    # At the optimum: sum w(y-p) = 0 (intercept) and sum w(y-p) z_j = c * b_j (slopes).
    train = pl.DataFrame(
        {
            "label": [0, 1, 0, 1, 1, 0, 1, 0],
            "weight": [1.0, 2.0, 1.0, 0.5, 1.5, 1.0, 1.0, 2.0],
            "x": [0.1, 0.9, 0.4, None, 0.8, 0.2, 0.7, 0.5],
            "z": [1.0, -1.0, 0.5, 0.0, -0.5, 1.5, -0.2, 0.3],
        }
    )
    c = 0.7
    model = P.fit_play_model(train, ["x", "z"], c=c)
    p = P.predict_hazard(model, train).to_numpy()
    y = train["label"].to_numpy().astype(float)
    w = train["weight"].to_numpy()
    X = P._design(train, model["features"], model["indicators"], model["medians"], model["means"], model["sds"])
    resid = w * (y - p)
    scores = np.concatenate([[resid.sum()], resid @ X])
    pen = np.concatenate([[0.0], np.full(X.shape[1], c)])
    assert np.allclose(scores, pen * np.asarray(model["coef"]), atol=1e-6)


def test_row_weight_moves_the_fit_in_the_weighted_direction():
    # Standardisation is unweighted (medians/means/sds count rows), so a duplicated row is
    # not equivalent to a weight-2 row here.  What must hold: a row's weight counts in the
    # likelihood.  Up-weighting the only positive at x=2 raises the base rate.
    base = {"label": [0, 1, 1, 0], "x": [0.0, 1.0, 2.0, 3.0]}
    light = pl.DataFrame({**base, "weight": [1.0, 1.0, 1.0, 1.0]})
    heavy = pl.DataFrame({**base, "weight": [1.0, 1.0, 3.0, 1.0]})
    assert P.fit_play_model(light, ["x"])["base_rate"] == pytest.approx(0.5)
    assert P.fit_play_model(heavy, ["x"])["base_rate"] == pytest.approx(4.0 / 6.0)
    assert P.fit_play_model(heavy, ["x"])["coef"] != P.fit_play_model(light, ["x"])["coef"]


def test_retry_once_with_ten_times_penalty_then_reraise(monkeypatch):
    real = P._fit_logistic
    calls = []

    def flaky(X, y, w, offset, c):
        calls.append(c)
        if len(calls) == 1:
            raise RuntimeError("no convergence")
        return real(X, y, w, offset, c)

    monkeypatch.setattr(P, "_fit_logistic", flaky)
    model = P.fit_play_model(_train_with_nulls(), ["x"], c=0.2)
    assert calls == [0.2, pytest.approx(2.0)]
    assert model["c"] == pytest.approx(2.0)

    def always(X, y, w, offset, c):
        calls.append(c)
        raise RuntimeError("no convergence")

    calls.clear()
    monkeypatch.setattr(P, "_fit_logistic", always)
    with pytest.raises(RuntimeError):
        P.fit_play_model(_train_with_nulls(), ["x"], c=0.2)
    assert len(calls) == 2  # one attempt, one retry, then re-raise

    calls.clear()
    with pytest.raises(RuntimeError):
        P.fit_play_model(_train_with_nulls(), ["x"], c=0.0)
    assert len(calls) == 1  # no penalty to strengthen at c = 0


# ---------------------------------------------------------------------------
# predict: determinism, schema, JSON round trip
# ---------------------------------------------------------------------------


def test_predict_returns_named_float_series_in_unit_interval():
    model = P.fit_play_model(_train_with_nulls(), ["x", "z"], c=1.0)
    out = P.predict_hazard(model, _train_with_nulls())
    assert isinstance(out, pl.Series)
    assert out.name == "hazard"
    assert out.dtype == pl.Float64
    assert out.len() == 5
    assert out.null_count() == 0
    assert ((out > 0) & (out < 1)).all()


def test_fit_and_predict_are_deterministic():
    train = _train_with_nulls()
    a = P.fit_play_model(train, ["x", "z"], c=1.0)
    b = P.fit_play_model(train, ["x", "z"], c=1.0)
    assert a == b
    assert P.predict_hazard(a, train).to_list() == P.predict_hazard(b, train).to_list()


def test_model_dict_json_round_trip_preserves_predictions():
    train = _train_with_nulls()
    model = P.fit_play_model(train, ["x", "z"], c=1.0)
    restored = json.loads(json.dumps(model))
    assert restored == model
    assert P.predict_hazard(restored, train).to_list() == P.predict_hazard(model, train).to_list()


def test_model_keys_and_types():
    model = P.fit_play_model(_train_with_nulls(), ["x", "z"], c=1.0)
    for key in ("features", "indicators", "medians", "means", "sds", "coef", "c", "n_train", "base_rate"):
        assert key in model
    assert model["features"] == ["x", "z"]
    assert set(model["medians"]) == {"x", "z"}
    assert all(isinstance(v, float) for v in model["coef"])


def test_builder_version_is_frozen():
    assert P.BUILDER_VERSION == "edge.play_model.v1"
