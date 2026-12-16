"""Distortion recalibration (edge v3): fitted prior-mean scale beta, wider kappa grid, edge flag.

Synthetic, seeded fixtures generated in log-odds space, so the model is exact up to the noise terms
below.  No network, no var/, no sibling repo.
"""

from __future__ import annotations

import numpy as np
import polars as pl
import pytest

from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge import distortion as D
from tests.data import edge_v2_fixtures as F

MU_KAPPA = {"quiet": 120.0, "news": 600.0, "crowd": 30.0}
GAMMA = 2e-4
RHO = 60.0


def _synth(
    kappa: dict[str, float],
    beta: float,
    *,
    n_events: int = 3000,
    seed: int = 1,
    gamma: float = GAMMA,
    rho: float = RHO,
    eps_sd: float = 0.005,
    eta_sd: float = 0.01,
) -> pl.DataFrame:
    """Picture rows with z_at = z_before + A * (beta * mu0 + eta) + gamma * g + eps.

    ``mu0`` is the skill prior mean as the fit computes it (logit of price_before + own edge, minus
    logit of price_before).  ``eta`` is a per-event prior error and ``eps`` a per-row noise term.
    """

    rng = np.random.default_rng(seed)
    n = int(n_events)
    delays = np.asarray(C.PICTURE_DELAYS_S, dtype=float)
    n_d = delays.size

    p0 = rng.uniform(0.2, 0.8, n)
    size = rng.uniform(10.0, 500.0, n)
    own = rng.uniform(0.0, 0.15, n)
    midx = rng.choice(len(C.MOMENT_TYPES), size=n, p=[0.6, 0.2, 0.2])
    z_b = np.log(p0 / (1.0 - p0))
    mu0 = np.log((p0 + own) / (1.0 - p0 - own)) - z_b
    eta = rng.normal(0.0, eta_sd, n)
    y = (rng.random(n) < p0).astype(float)

    kappa_arr = np.array([kappa[m] for m in C.MOMENT_TYPES], dtype=float)
    kappa_e = kappa_arr[midx][:, None]
    x = np.broadcast_to(delays[None, :], (n, n_d))
    a = 1.0 - np.exp(-x / kappa_e)
    g = size[:, None] * np.exp(-x / rho)
    eps = rng.normal(0.0, eps_sd, (n, n_d))
    z_a = z_b[:, None] + a * (beta * mu0[:, None] + eta[:, None]) + gamma * g + eps
    price_at = 1.0 / (1.0 + np.exp(-z_a))
    gap_left = y[:, None] - price_at

    return pl.DataFrame(
        {
            "event_id": np.repeat(np.array([f"ev{i:06d}" for i in range(n)]), n_d),
            "delay_s": x.reshape(-1).astype(np.int64),
            "moment_type": np.repeat(np.array(C.MOMENT_TYPES)[midx], n_d),
            "own_edge_shrunk": np.repeat(own, n_d),
            "size_usd": np.repeat(size, n_d),
            "price_before": np.repeat(p0, n_d),
            "price_at": price_at.reshape(-1),
            "gap_left": gap_left.reshape(-1),
            "y": np.repeat(y, n_d),
        },
        schema={
            "event_id": pl.Utf8,
            "delay_s": pl.Int64,
            "moment_type": pl.Utf8,
            "own_edge_shrunk": pl.Float64,
            "size_usd": pl.Float64,
            "price_before": pl.Float64,
            "price_at": pl.Float64,
            "gap_left": pl.Float64,
            "y": pl.Float64,
        },
    )


def test_kappa_grid_spans_contract_range_with_v2_spacing() -> None:
    assert D._KAPPA_GRID[0] == pytest.approx(1.0)
    assert D._KAPPA_GRID[-1] == pytest.approx(float(C.DISTORTION_KAPPA_MAX_S))
    steps = np.diff(np.log10(D._KAPPA_GRID))
    assert np.allclose(steps, steps[0])
    # v2 spacing was log10(3600) / 40 = 0.0889 decades; v3 must stay within 1 % of it.
    assert steps[0] == pytest.approx(np.log10(3600.0) / 40.0, rel=0.01)


def test_joint_beta_gamma_solve_matches_lstsq() -> None:
    rng = np.random.default_rng(5)
    x = rng.uniform(1.0, 900.0, 400)
    size = rng.uniform(10.0, 500.0, 400)
    mu0 = rng.normal(0.0, 0.5, 400)
    kappa_row = np.full(400, 300.0)
    obs = rng.normal(0.0, 0.05, 400) + 0.7 * mu0 * (1 - np.exp(-x / 300.0)) + 1e-4 * size * np.exp(-x / 60.0)
    r, beta, gamma, a, g = D._residual(kappa_row, 60.0, x, size, mu0, obs)
    design = np.column_stack([mu0 * a, g])
    coef = np.linalg.lstsq(design, obs, rcond=None)[0]
    assert beta == pytest.approx(coef[0], rel=1e-9)
    assert gamma == pytest.approx(coef[1], rel=1e-9)
    assert np.allclose(r, obs - design @ coef, atol=1e-12)


@pytest.mark.slow  # ~50-180 s each: full grid fit on synthetic data
def test_beta_recovered_within_0_03() -> None:
    train = _synth(MU_KAPPA, beta=0.1, seed=1)
    fit = D.fit_distortion(train)
    assert abs(fit.beta - 0.1) <= 0.03, fit.beta


@pytest.mark.slow  # ~50-180 s each: full grid fit on synthetic data
def test_beta_floored_at_zero_for_negative_effect() -> None:
    train = _synth(MU_KAPPA, beta=-0.3, seed=2)
    fit = D.fit_distortion(train)
    assert fit.beta == 0.0


@pytest.mark.slow  # ~50-180 s each: full grid fit on synthetic data
def test_kappa_7200_recovered_and_not_flagged() -> None:
    kappa = {"quiet": 7200.0, "news": 600.0, "crowd": 30.0}
    train = _synth(kappa, beta=1.0, seed=3)
    fit = D.fit_distortion(train)
    ratio = fit.kappa_s["quiet"] / 7200.0
    assert 0.5 <= ratio <= 2.0, fit.kappa_s
    assert "quiet" not in fit.kappa_at_edge
    assert fit.kappa_at_edge == ()


@pytest.mark.slow  # ~50-180 s each: full grid fit on synthetic data
def test_kappa_far_above_max_is_flagged() -> None:
    # Noise-free so that the absorption curvature, not noise, decides the kappa on the beta-kappa ridge.
    kappa = {"quiet": 1e5, "news": 600.0, "crowd": 30.0}
    train = _synth(kappa, beta=1.0, seed=4, eps_sd=0.0, eta_sd=0.0)
    fit = D.fit_distortion(train)
    assert "quiet" in fit.kappa_at_edge
    assert fit.kappa_s["quiet"] == pytest.approx(float(C.DISTORTION_KAPPA_MAX_S))
    assert "news" not in fit.kappa_at_edge and "crowd" not in fit.kappa_at_edge


def test_mu0_all_zero_keeps_beta_one() -> None:
    train = _synth(MU_KAPPA, beta=0.5, n_events=200, seed=6).with_columns(pl.lit(0.0).alias("own_edge_shrunk"))
    fit = D.fit_distortion(train)
    assert fit.beta == 1.0
    assert np.isfinite(fit.gamma) and np.isfinite(fit.sigma)


def test_default_beta_predictions_match_v2_golden() -> None:
    # Golden values from the pre-v3 predict_gap (base commit b91c375) for this fixed fit and frame.
    kappa = {"quiet": 120.0, "news": 600.0, "crowd": 30.0}
    hold = F.synthetic_picture(kappa, 5e-5, 60.0, n_events=60, seed=11)
    fit = D.DistortionFit(kappa_s=kappa, gamma=2.0, rho_s=60.0, sigma=0.05, n_train=10, prior_sd=0.02)
    assert fit.beta == 1.0 and fit.kappa_at_edge == ()
    pred = D.predict_gap(fit, hold).head(4)
    golden = [
        (-0.008321562558500167, -0.012912672314952245, -0.0036864111632566865, 0.27531880812509524, 0.008298707361124036),
        (-0.038707765569789526, -0.04272616816437594, -0.034646930310385377, 0.08706109847156975, 0.040810542890861834),
        (-0.08418693654003594, -0.08724215894772516, -0.08109504245295465, 0.5973283732190785, 0.11750309741540454),
        (-0.11131017915158084, -0.11372195284088035, -0.10886742890380877, 0.0714589106237144, 0.22119921692859512),
    ]
    got = pred.select(["pred_gap_mean", "pred_gap_lo90", "pred_gap_hi90", "pit", "absorption"]).rows()
    for row, exp in zip(got, golden, strict=True):
        assert row == pytest.approx(exp, rel=1e-9, abs=1e-12)


def test_beta_scales_the_prior_mean_in_predictions() -> None:
    kappa = {"quiet": 120.0, "news": 600.0, "crowd": 30.0}
    hold = _synth(kappa, beta=1.0, n_events=100, seed=12)
    base = dict(kappa_s=kappa, gamma=0.0, rho_s=60.0, sigma=0.05, n_train=10, prior_sd=0.02)
    p1 = D.predict_gap(D.DistortionFit(**base), hold)["pred_gap_mean"].to_numpy()
    p0 = D.predict_gap(D.DistortionFit(**base, beta=0.0), hold)["pred_gap_mean"].to_numpy()
    assert not np.allclose(p1, p0)
    assert np.all(np.isfinite(p0)) and np.all(np.isfinite(p1))
