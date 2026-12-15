"""Tests for the §4.4 distortion model (edge v2).  Synthetic fixtures only; no network, no var/."""

from __future__ import annotations

import json

import numpy as np
import polars as pl
import pytest

from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge import distortion as D
from tests.data import edge_v2_fixtures as F

KAPPA = {"quiet": 120.0, "news": 600.0, "crowd": 30.0}
GAMMA = 5e-5
RHO = 60.0


@pytest.fixture(scope="module")
def train() -> pl.DataFrame:
    return F.synthetic_picture(KAPPA, GAMMA, RHO, n_events=2000, seed=1)


@pytest.fixture(scope="module")
def fit(train: pl.DataFrame) -> D.DistortionFit:
    return D.fit_distortion(train)


def test_fit_recovers_kappa_within_factor_two(fit: D.DistortionFit) -> None:
    for m, planted in KAPPA.items():
        ratio = fit.kappa_s[m] / planted
        assert 0.5 <= ratio <= 2.0, f"{m}: fitted {fit.kappa_s[m]:.1f} vs planted {planted}"
    assert set(fit.kappa_s) == set(C.MOMENT_TYPES)


def test_fit_gamma_sign_and_scale(fit: D.DistortionFit) -> None:
    # The fixture plants gamma in probability units; the fit works in log-odds, where the
    # ripple is scaled by 1/(p(1-p)) (about 4 to 6 on average).  So only the sign and a loose
    # order-of-magnitude bound are asserted.
    assert fit.gamma > 0.0
    assert 1.0 <= fit.gamma / GAMMA <= 30.0
    assert fit.rho_s > 0.0 and fit.sigma > 0.0 and fit.prior_sd >= 0.0
    assert fit.n_train == 2000 * len(C.PICTURE_DELAYS_S)


def test_predict_schema_and_bounds(fit: D.DistortionFit) -> None:
    hold = F.synthetic_picture(KAPPA, GAMMA, RHO, n_events=500, seed=2)
    pred = D.predict_gap(fit, hold)
    C.check_schema(pred, C.DISTORTION_SCHEMA)
    assert pred.height == hold.height
    assert pred["pred_gap_mean"].null_count() == 0
    assert pred["pit"].null_count() == 0
    assert pred.filter(pl.col("pred_gap_lo90") > pl.col("pred_gap_hi90")).height == 0
    absorption = pred["absorption"].to_numpy()
    assert np.all((absorption > 0.0) & (absorption < 1.0))


def test_pit_is_approximately_uniform(fit: D.DistortionFit) -> None:
    hold = F.synthetic_picture(KAPPA, GAMMA, RHO, n_events=2000, seed=3)
    pit = D.predict_gap(fit, hold)["pit"].drop_nulls().to_numpy()
    assert pit.size == hold.height
    shares = np.histogram(pit, bins=10, range=(0.0, 1.0))[0] / pit.size
    assert np.all((shares >= 0.05) & (shares <= 0.15)), shares


def test_null_outcome_gives_null_pit(fit: D.DistortionFit) -> None:
    hold = F.synthetic_picture(KAPPA, GAMMA, RHO, n_events=50, seed=4)
    hold = (
        hold.with_row_index("_i")
        .with_columns(
            pl.when(pl.col("_i") % 5 == 0).then(None).otherwise(pl.col("y")).cast(pl.Float64).alias("y")
        )
        .drop("_i")
    )
    pred = D.predict_gap(fit, hold)
    y_null = hold["y"].is_null().to_list()
    pit_null = pred["pit"].is_null().to_list()
    assert y_null == pit_null
    assert any(y_null) and not all(y_null)


def test_null_price_at_gives_null_prediction(fit: D.DistortionFit) -> None:
    hold = F.synthetic_picture(KAPPA, GAMMA, RHO, n_events=20, seed=6)
    hold = hold.with_row_index("_i").with_columns(
        pl.when(pl.col("_i") == 0).then(None).otherwise(pl.col("price_at")).cast(pl.Float64).alias("price_at")
    ).drop("_i")
    pred = D.predict_gap(fit, hold)
    assert pred["pred_gap_mean"][0] is None
    assert pred["pit"][0] is None
    assert pred["absorption"][0] is not None


def test_predict_is_deterministic(fit: D.DistortionFit) -> None:
    hold = F.synthetic_picture(KAPPA, GAMMA, RHO, n_events=100, seed=7)
    assert D.predict_gap(fit, hold).equals(D.predict_gap(fit, hold))


def test_calibration_report_is_json_and_keyed(fit: D.DistortionFit) -> None:
    hold = F.synthetic_picture(KAPPA, GAMMA, RHO, n_events=1000, seed=5)
    pred = D.predict_gap(fit, hold)
    rep = D.calibration_report(pred, hold)
    json.dumps(rep, allow_nan=False)  # raises on NaN / non-serialisable values
    assert {"overall", "by_moment_type", "by_phase", "clocknews_missing_share", "phase_available"} <= rep.keys()
    assert set(rep["by_moment_type"]) == set(C.MOMENT_TYPES)
    assert rep["overall"]["n_rows"] == hold.height
    assert len(rep["overall"]["bins"]) == 10
    assert len(rep["overall"]["pit_hist_counts"]) == 10
    assert sum(rep["overall"]["pit_hist_counts"]) == hold.height
    assert rep["clocknews_missing_share"] == 1.0
    assert rep["phase_available"] is False and rep["by_phase"] == {}


def test_fit_rejects_missing_columns(train: pl.DataFrame) -> None:
    with pytest.raises(KeyError):
        D.fit_distortion(train.drop("size_usd"))
