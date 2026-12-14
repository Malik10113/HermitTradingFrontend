"""Tests for edge baselines (A7).  Synthetic inputs only; no network, no var/, no sibling repo."""

from __future__ import annotations

import numpy as np
import polars as pl
import pytest

from backend.data.copy_trade.edge import baselines as B
from backend.data.copy_trade.edge import contracts as C


# ---------------------------------------------------------------------------
# price_band
# ---------------------------------------------------------------------------


def test_price_band_edges_default_width():
    prices = [0.0, 0.05, 0.15, 0.04999, 0.999, 1.0]
    out = pl.DataFrame({"p": prices}).select(B.price_band(pl.col("p"))).to_series().to_list()
    # 0.05 -> 1, 0.999 -> 19 (top band), 0.15 -> 3 (exact edge survives float division),
    # 1.0 is clipped to the top band 19.
    assert out == [0, 1, 3, 0, 19, 19]


def test_price_band_custom_width():
    out = pl.DataFrame({"p": [0.15, 0.999, 0.1]}).select(B.price_band(pl.col("p"), 0.1)).to_series().to_list()
    assert out == [1, 9, 1]


def test_price_band_rejects_bad_width():
    with pytest.raises(ValueError):
        B.price_band(pl.col("p"), 0.0)


# ---------------------------------------------------------------------------
# matched_random_entries
# ---------------------------------------------------------------------------

T = "c1:YES"


def _cand(rows):
    return pl.DataFrame(
        rows,
        schema={"token_key": pl.Utf8, "match_key": pl.Utf8, "ts_s": pl.Int64, "phase": pl.Utf8, "price": pl.Float64},
        orient="row",
    )


def test_matched_known_answer():
    candidates = _cand(
        [
            (T, "M1", 100, "in_play", 0.52),   # band 10
            (T, "M1", 200, "in_play", 0.53),   # band 10
            (T, "M1", 300, "in_play", 0.61),   # band 12
            (T, "M1", 400, "pre_match", 0.52), # band 10, other phase
        ]
    )
    acted = _cand(
        [
            (T, "M1", 100, "in_play", 0.51),   # band 10; same-ts 100 excluded -> only 200 left
            (T, "M1", 150, "pre_match", 0.52), # band 10 pre -> only 400
            (T, "M1", 250, "in_play", 0.60),   # band 12 -> only 300
            (T, "M1", 300, "in_play", 0.60),   # band 12; only candidate has same ts -> kept
            (T, "M1", 500, "in_play", 0.90),   # band 18 -> none, dropped
            ("c9:NO", "M9", 100, "in_play", 0.50),  # no candidate on this token, dropped
        ]
    )
    out = B.matched_random_entries(acted, candidates)
    assert out.columns == ["token_key", "match_key", "ts_s", "phase", "price", "source_ts_s"]
    got = list(zip(out["ts_s"].to_list(), out["source_ts_s"].to_list(), out["phase"].to_list()))
    assert got == [(200, 100, "in_play"), (400, 150, "pre_match"), (300, 250, "in_play"), (300, 300, "in_play")]
    assert out["price"].to_list() == [0.53, 0.52, 0.61, 0.61]
    assert len(acted) - len(out) == 2


def test_matched_never_mismatches_phase_band_token_and_excludes_same_ts():
    rng = np.random.default_rng(1)
    cand_ts = np.arange(1000, dtype=np.int64)
    candidates = pl.DataFrame(
        {
            "token_key": [T] * 1000 + ["c2:NO"] * 1000,
            "match_key": ["M1"] * 1000 + ["M2"] * 1000,
            "ts_s": np.concatenate([cand_ts, cand_ts]),
            "phase": (["in_play"] * 500 + ["pre_match"] * 500) * 2,
            "price": np.concatenate([rng.uniform(0.01, 0.99, 1000), rng.uniform(0.01, 0.99, 1000)]),
        }
    )
    # Unique acted timestamps per token so each acted row joins back 1:1.
    ts_t = rng.permutation(1000)[:200].astype(np.int64)
    ts_n = rng.permutation(1000)[:200].astype(np.int64)
    acted = pl.DataFrame(
        {
            "token_key": [T] * 200 + ["c2:NO"] * 200,
            "match_key": ["M1"] * 200 + ["M2"] * 200,
            "ts_s": np.concatenate([ts_t, ts_n]),
            "phase": ["in_play"] * 200 + ["pre_match"] * 200,
            "price": rng.uniform(0.01, 0.99, 400),
        }
    )
    out = B.matched_random_entries(acted, candidates, seed=99)
    assert out.height == 400  # every acted row has a candidate
    joined = out.join(
        acted.select("token_key", "ts_s", "phase", "price").rename({"ts_s": "source_ts_s", "phase": "phase_a", "price": "price_a"}),
        on=["token_key", "source_ts_s"],
        how="inner",
    )
    assert joined.height == out.height
    assert (joined["phase"] == joined["phase_a"]).all()
    assert (
        joined.select(B.price_band(pl.col("price")).alias("b")).to_series()
        == joined.select(B.price_band(pl.col("price_a")).alias("b")).to_series()
    ).all()
    # Ample alternatives per group: the same-timestamp candidate is always excluded.
    assert (out["ts_s"] != out["source_ts_s"]).all()


def test_matched_band_identical_to_acted_band():
    candidates = _cand([(T, "M1", 10, "in_play", 0.149), (T, "M1", 20, "in_play", 0.151), (T, "M1", 30, "in_play", 0.151)])
    acted = _cand([(T, "M1", 5, "in_play", 0.155)])  # band 3: 0.149 is band 2, 0.151 is band 3
    out = B.matched_random_entries(acted, candidates)
    assert out["ts_s"].to_list() in ([20], [30])
    assert out.select(B.price_band(pl.col("price"))).item() == 3


def test_matched_reproducible_and_seed_sensitive():
    rng = np.random.default_rng(5)
    n = 300
    candidates = pl.DataFrame(
        {
            "token_key": [T] * n,
            "match_key": ["M1"] * n,
            "ts_s": np.arange(n, dtype=np.int64),
            "phase": ["in_play"] * n,
            "price": rng.uniform(0.5, 0.55, n),
        }
    )
    acted = pl.DataFrame(
        {
            "token_key": [T] * 50,
            "match_key": ["M1"] * 50,
            "ts_s": np.arange(50, dtype=np.int64) * 3 + 1000,
            "phase": ["in_play"] * 50,
            "price": [0.52] * 50,
        }
    )
    a = B.matched_random_entries(acted, candidates, seed=7)
    b = B.matched_random_entries(acted, candidates, seed=7)
    c = B.matched_random_entries(acted, candidates, seed=8)
    assert a.equals(b)
    assert not a.equals(c)


def test_matched_empty_inputs_return_schema():
    empty = _cand([])
    out = B.matched_random_entries(empty, empty)
    assert out.height == 0
    assert out.columns == ["token_key", "match_key", "ts_s", "phase", "price", "source_ts_s"]


# ---------------------------------------------------------------------------
# IRLS core
# ---------------------------------------------------------------------------


def test_fit_logistic_kkt_holds_at_solution():
    rng = np.random.default_rng(3)
    n = 500
    X = rng.normal(size=(n, 2))
    off = rng.normal(scale=0.3, size=n)
    w = rng.uniform(0.5, 2.0, n)
    p = 1 / (1 + np.exp(-(off + 0.5 + X @ np.array([1.0, -2.0]))))
    y = (rng.random(n) < p).astype(float)
    beta = B._fit_logistic(X, y, w, off, c=1.0)
    Z = np.column_stack([np.ones(n), X])
    pen = np.array([0.0, 1.0, 1.0])
    mu = 1 / (1 + np.exp(-(off + Z @ beta)))
    grad = -(Z.T @ (w * (y - mu))) + pen * beta
    assert np.max(np.abs(grad)) < 1e-6


def test_fit_logistic_separable_recovers_sign():
    rng = np.random.default_rng(11)
    m = rng.uniform(0.05, 0.95, 400)
    y = (m > 0.5).astype(float)
    beta = B._fit_logistic(B._logit(m)[:, None], y, np.ones_like(m), np.zeros_like(m), c=1.0)
    assert np.all(np.isfinite(beta))
    assert beta[1] > 0.0


def test_fit_logistic_single_class_raises():
    X = np.linspace(0, 1, 10)[:, None]
    with pytest.raises(ValueError):
        B._fit_logistic(X, np.ones(10), np.ones(10), np.zeros(10))


def test_fit_logistic_rejects_bad_input():
    with pytest.raises(ValueError):
        B._fit_logistic(np.zeros((0, 1)), np.zeros(0), np.zeros(0), np.zeros(0))


# ---------------------------------------------------------------------------
# Price level and momentum: known answers on calibrated synthetic data
# ---------------------------------------------------------------------------


def _calibrated(n: int = 20_000, seed: int = 7) -> tuple[pl.DataFrame, np.ndarray]:
    rng = np.random.default_rng(seed)
    m = rng.uniform(0.05, 0.95, n)
    # Truth: logit(q) = logit(m) exactly, i.e. intercept 0, slope 1 on the offset scale.
    y = (rng.random(n) < m).astype(float)
    chg60 = rng.normal(size=n)
    chg300 = rng.normal(size=n)
    frame = pl.DataFrame(
        {"m": m, "y": y, "weight": np.ones(n), "chg_60s": chg60, "chg_300s": chg300}
    )
    return frame, m


def test_price_level_calibrated_slope_near_one():
    frame, _ = _calibrated()
    model = B.fit_price_level(frame)
    assert model["kind"] == "price_level"
    assert set(model) == {"coef", "kind"}
    b0, b1 = model["coef"]
    assert abs(b0) < 0.05
    assert abs(b1 - 1.0) < 0.05


def test_price_level_predict_is_sigmoid_of_linear_predictor():
    model = {"coef": [0.0, 1.0], "kind": "price_level"}
    frame = pl.DataFrame({"m": [0.25, None, 0.5]})
    q = B.predict_price_level(model, frame).to_list()
    assert q[0] == pytest.approx(0.25, abs=1e-12)
    assert q[1] is None
    assert q[2] == pytest.approx(0.5, abs=1e-12)


def test_price_level_separable_sign_and_monotone_prediction():
    rng = np.random.default_rng(2)
    m = rng.uniform(0.05, 0.95, 2000)
    y = (m > 0.5).astype(float)
    flip = rng.random(2000) < 0.02  # separable-ish
    y = np.where(flip, 1.0 - y, y)
    frame = pl.DataFrame({"m": m, "y": y, "weight": np.ones(2000)})
    model = B.fit_price_level(frame)
    assert model["coef"][1] > 0.0
    q = B.predict_price_level(model, pl.DataFrame({"m": [0.1, 0.9]})).to_list()
    assert q[0] < 0.5 < q[1]


def test_momentum_calibrated_coefficients_near_zero():
    frame, _ = _calibrated()
    model = B.fit_momentum(frame)
    assert model["kind"] == "momentum"
    assert all(abs(v) < 0.05 for v in model["coef"])


def test_momentum_known_medians_means_scales_and_null_imputation():
    # chg_60s observed [1, 2, 3] and one null -> median 2.0; imputed [1,2,3,2]:
    # mean 2.0, population sd sqrt(0.5).  chg_300s all null -> median 0.0 (fallback), sd -> 1.0.
    train = pl.DataFrame(
        {
            "m": [0.4, 0.5, 0.6, 0.7],
            "y": [0.0, 1.0, 0.0, 1.0],
            "weight": [1.0, 1.0, 1.0, 1.0],
            "chg_60s": [1.0, 2.0, 3.0, None],
            "chg_300s": [None, None, None, None],
        },
        schema_overrides={"chg_300s": pl.Float64},
    )
    model = B.fit_momentum(train)
    assert model["features"] == ["chg_60s", "chg_300s"]
    assert model["medians"] == pytest.approx([2.0, 0.0])
    assert model["means"] == pytest.approx([2.0, 0.0])
    assert model["scales"][0] == pytest.approx(0.5 ** 0.5)
    assert model["scales"][1] == 1.0
    assert model["median_fallback"] == [False, True]
    assert model["scale_fallback"] == [False, True]
    # All four training rows kept: the null feature row is imputed, not dropped.
    assert len(model["coef"]) == 3


def test_momentum_predict_uses_stored_medians_for_nulls():
    frame, _ = _calibrated(n=3000, seed=4)
    model = B.fit_momentum(frame)
    query = pl.DataFrame({"m": [0.3, 0.6], "chg_60s": [None, 0.5], "chg_300s": [0.2, None]})
    filled = query.with_columns(
        pl.col("chg_60s").fill_null(model["medians"][0]),
        pl.col("chg_300s").fill_null(model["medians"][1]),
    )
    assert B.predict_momentum(model, query).to_list() == pytest.approx(
        B.predict_momentum(model, filled).to_list(), abs=1e-12
    )


def test_momentum_predict_null_price_is_null():
    model = B.fit_momentum(pl.DataFrame({"m": [0.4, 0.6], "y": [0.0, 1.0], "weight": [1.0, 1.0], "chg_60s": [0.0, 1.0], "chg_300s": [0.0, 1.0]}))
    q = B.predict_momentum(model, pl.DataFrame({"m": [None], "chg_60s": [0.0], "chg_300s": [0.0]})).to_list()
    assert q == [None]


def test_fit_missing_columns_raise():
    with pytest.raises(KeyError):
        B.fit_price_level(pl.DataFrame({"m": [0.4], "y": [1.0]}))  # weight column absent
    with pytest.raises(KeyError):
        B.fit_momentum(pl.DataFrame({"m": [0.4], "y": [1.0], "weight": [1.0]}))  # chg columns absent


# ---------------------------------------------------------------------------
# copy_all_decisions
# ---------------------------------------------------------------------------


def test_copy_all_one_row_per_token_at_earliest_ts():
    buys = pl.DataFrame(
        {
            "wallet": ["w1", "w2", "w1", "w3", "w3"],
            "token_key": ["c_b:YES", "c_a:YES", "c_a:YES", "c_b:YES", "c_b:YES"],
            "match_key": ["M2", "M1", "M1", "M2", "M2"],
            "ts_s": [300, 200, 100, 50, 50],
            "price": [0.5, 0.4, 0.45, 0.3, 0.31],
            "usd": [1.0, 1.0, 1.0, 1.0, 1.0],
            "weight": [0.1, 0.2, 0.2, 0.1, 0.1],
            "month": ["2026-02"] * 5,
        }
    )
    out = B.copy_all_decisions(buys)
    assert out.columns == ["token_key", "match_key", "ts_s"]
    assert out.rows() == [("c_a:YES", "M1", 100), ("c_b:YES", "M2", 50)]


def test_copy_all_empty():
    empty = pl.DataFrame(schema={"token_key": pl.Utf8, "match_key": pl.Utf8, "ts_s": pl.Int64})
    assert B.copy_all_decisions(empty).height == 0
