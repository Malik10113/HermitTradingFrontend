"""Tests for the point-in-time panel regression and consensus scoring.

The panel is synthetic and fully explicit: every factor value, timestamp,
settlement and fill is generated here from a seeded NumPy generator, so the
suite never touches the sibling repo, the network or ``var/``.  The planted
coefficients are known, which lets the assertions check recovery rather than
merely that the code runs.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from backend.data.factors import CORE_18_FACTORS, FACTOR_DEFINITIONS
from backend.data.factors.regression import (
    FactorRegressionError,
    fit_factor_regression,
    score_traders_and_consensus,
)

# Factors whose planted weight is non-zero in the synthetic panel, on the
# *oriented* scale (higher is better).  ``max_drawdown`` therefore enters with
# its raw value negated.
PLANTED_WEIGHTS: dict[str, float] = {
    "net_clv": 0.9,
    "markout_6h": 0.7,
    "net_roi": 0.5,
    "calibration_brier_skill": 0.45,
    "early_mover_score": 0.35,
    "relative_size": -0.5,
    "max_drawdown": 0.6,
}

LEAGUES = ("bun", "epl", "fl1", "lal")
LEGS = ("away", "draw", "home")


def _market_key(index: int) -> str:
    return f"cond-{index:03d}"


def _synthetic_panel(
    *,
    n_wallets: int = 30,
    n_dates: int = 24,
    markets_per_date: int = 4,
    start: datetime = datetime(2025, 8, 1, 12, 0, tzinfo=UTC),
    step_days: int = 15,
    noise_std: float = 0.05,
    seed: int = 11,
) -> list[dict[str, object]]:
    """Deterministic panel with a known planted signal on seven factors."""

    import numpy as np

    rng = np.random.default_rng(seed)
    wallets = [f"0xwallet{i:02d}" for i in range(n_wallets)]
    wallet_factors = {
        wallet: {fid: float(rng.normal()) for fid in CORE_18_FACTORS} for wallet in wallets
    }

    rows: list[dict[str, object]] = []
    for date_index in range(n_dates):
        observed = start + timedelta(days=step_days * date_index)
        for market_index in range(markets_per_date):
            market = _market_key(date_index * markets_per_date + market_index)
            league = LEAGUES[market_index % len(LEAGUES)]
            leg = LEGS[market_index % len(LEGS)]
            for wallet_index, wallet in enumerate(wallets):
                factors = wallet_factors[wallet]
                row: dict[str, object] = {
                    "wallet": wallet,
                    "condition_id": market,
                    "resolved_ts": (observed + timedelta(minutes=wallet_index)).isoformat(),
                    "league": league,
                    "leg": leg,
                    "token_settlement": 1.0 if wallet_index % 2 == 0 else 0.0,
                    "exec_price": 0.3 + 0.1 * market_index,
                    "time_to_kickoff_s": 3600.0 * (market_index + 1),
                    "log_market_volume": 8.0 + 0.25 * market_index,
                    "is_in_play": 1 if market_index % 2 else 0,
                }
                signal = 0.0
                for fid in CORE_18_FACTORS:
                    raw = factors[fid]
                    row[fid] = raw
                    oriented = -raw if fid == "max_drawdown" else raw
                    signal += PLANTED_WEIGHTS.get(fid, 0.0) * oriented
                outcome = signal + float(rng.normal(scale=noise_std))
                # All three forward components carry the same realised
                # outcome, so the composite target is exactly ``outcome``.
                # The ``future_`` prefix keeps them distinct from the
                # same-named trailing factors (``markout_6h``).
                row["future_clv"] = outcome
                row["future_markout_6h"] = outcome
                row["future_net_return"] = outcome
                rows.append(row)
    return rows


def _fitted(rows: list[dict[str, object]], **kwargs: object) -> dict[str, object]:
    defaults: dict[str, object] = {"l2_alpha": 0.1, "covariance": "hc1"}
    defaults.update(kwargs)
    return fit_factor_regression(rows, **defaults)


def _factor(fit: dict[str, object], factor_id: str) -> dict[str, object]:
    return next(item for item in fit["factors"] if item["factor_id"] == factor_id)


def _scoring_fit(**betas: float) -> dict[str, object]:
    return {
        "factors": [
            {
                "factor_id": fid,
                "label": next(item["label"] for item in FACTOR_DEFINITIONS if item["id"] == fid),
                "group": "skill",
                "beta": betas.get(fid, 0.0),
            }
            for fid in CORE_18_FACTORS
        ],
        "standardization": {
            "factors": {
                fid: {"mean": 0.0, "std": 1.0, "higher_is_better": True}
                for fid in CORE_18_FACTORS
            }
        },
    }


def _scoring_panel() -> list[dict[str, object]]:
    """Three wallets; only ``net_clv`` is non-zero and only it moves alpha."""

    return [
        {
            "wallet": "0xshark",
            "condition_id": "cond-a",
            "resolved_ts": "2026-06-01T12:00:00Z",
            "net_clv": 3.0,
            **{fid: 0.0 for fid in CORE_18_FACTORS if fid != "net_clv"},
        },
        {
            "wallet": "0xgrey",
            "condition_id": "cond-a",
            "resolved_ts": "2026-06-01T12:00:00Z",
            "net_clv": 2.0,
            **{fid: 0.0 for fid in CORE_18_FACTORS if fid != "net_clv"},
        },
        {
            "wallet": "0xawful",
            "condition_id": "cond-a",
            "resolved_ts": "2026-06-01T12:00:00Z",
            "net_clv": -4.0,
            **{fid: 0.0 for fid in CORE_18_FACTORS if fid != "net_clv"},
        },
    ]


def test_fit_recovers_planted_weights_and_reports_all_eighteen_factors() -> None:
    rows = _synthetic_panel()
    assert len(rows) == 30 * 24 * 4

    fit = _fitted(rows)

    assert fit["model"] == "panel_ridge"
    assert fit["split_mode"] == "calendar_walk_forward"
    assert fit["train_end_ts"] == "2026-05-31T23:59:59Z"
    assert fit["holdout_start_ts"] == "2026-06-01T00:00:00Z"

    factors = fit["factors"]
    assert [item["factor_id"] for item in factors] == list(CORE_18_FACTORS)
    assert {item["label"] for item in factors} == {item["label"] for item in FACTOR_DEFINITIONS}
    assert {item["group"] for item in factors} == {item["group"] for item in FACTOR_DEFINITIONS}

    net_clv = _factor(fit, "net_clv")
    assert net_clv["beta"] > 0.4
    assert net_clv["se"] is not None and net_clv["se"] > 0.0
    assert net_clv["t_stat"] is not None and net_clv["t_stat"] > 2.0
    assert 0.0 <= net_clv["p_value_approx"] <= 1.0

    assert _factor(fit, "markout_6h")["beta"] > 0.3
    assert _factor(fit, "net_roi")["beta"] > 0.2
    assert _factor(fit, "relative_size")["beta"] < -0.2
    # Oriented drawdown: the planted coefficient is positive once the raw
    # "bigger is worse" factor is negated.
    assert _factor(fit, "max_drawdown")["beta"] > 0.2

    total_share = sum(item["normalized_weight_pct"] for item in factors)
    assert 99.0 < total_share < 101.0

    assert {item["name"] for item in fit["controls"]} == {
        "exec_price",
        "time_to_kickoff_s",
        "log_market_volume",
        "is_in_play",
    }
    league_effects = fit["fixed_effects"]["league"]
    assert league_effects["reference"] == "bun"
    assert set(league_effects["coefficients"]) == {"epl", "fl1", "lal"}
    leg_effects = fit["fixed_effects"]["leg"]
    assert leg_effects["reference"] == "away"
    assert set(leg_effects["coefficients"]) == {"draw", "home"}

    train_metrics = fit["train_metrics"]
    assert train_metrics["n_obs"] == fit["n_train_obs"] > 1500
    assert train_metrics["n_traders"] == 30
    assert train_metrics["r2"] > 0.8
    assert train_metrics["ic_spearman"] > 0.8
    assert train_metrics["top_decile_spread"] > 0.0
    assert 0.0 <= train_metrics["hit_rate"] <= 1.0

    holdout_metrics = fit["holdout_metrics"]
    assert holdout_metrics["n_obs"] == fit["n_holdout_obs"] > 100
    assert holdout_metrics["r2"] > 0.8
    assert holdout_metrics["ic_spearman"] > 0.8

    folds = fit["walk_forward"]["folds"]
    assert len(folds) == 3
    assert all(fold["test_n"] > 0 for fold in folds)
    assert all(fold["ic_spearman"] is not None for fold in folds)


def test_rotation_of_higher_is_worse_factors_is_learned() -> None:
    """A panel where *raw* drawdown predicts y positively must fit beta < 0."""

    import numpy as np

    rng = np.random.default_rng(3)
    rows: list[dict[str, object]] = []
    for index in range(80):
        drawdown = float(rng.uniform(0.0, 0.6))
        row: dict[str, object] = {
            "wallet": f"0xwallet{index % 20:02d}",
            "condition_id": _market_key(index % 4),
            "resolved_ts": f"2025-{(index % 12) + 1:02d}-01T12:00:00Z",
            "token_settlement": 1.0,
            "max_drawdown": drawdown,
            "clv": 2.0 * drawdown,
            "markout_6h": 2.0 * drawdown,
            "net_return": 2.0 * drawdown,
        }
        for fid in CORE_18_FACTORS:
            if fid != "max_drawdown":
                row[fid] = float(rng.normal())
        rows.append(row)

    fit = fit_factor_regression(rows, target="clv", l2_alpha=0.01)
    assert _factor(fit, "max_drawdown")["beta"] < 0.0


def test_right_censored_rows_are_excluded_and_counted() -> None:
    rows = _synthetic_panel()
    baseline = _fitted(rows)
    baseline_obs = baseline["n_obs"]

    censored: list[dict[str, object]] = []
    for offset in range(3):
        row = dict(rows[0])
        row["resolved_ts"] = f"2026-10-0{offset + 1}T12:00:00Z"
        row["token_settlement"] = 1.0
        censored.append(row)
    for offset in range(2):
        row = dict(rows[1])
        row["resolved_ts"] = f"2026-04-0{offset + 1}T12:00:00Z"
        row["token_settlement"] = None
        censored.append(row)
    missing_target = dict(rows[2])
    missing_target["resolved_ts"] = "2026-04-10T12:00:00Z"
    missing_target["token_settlement"] = 1.0
    for name in ("future_clv", "future_markout_6h", "future_net_return"):
        missing_target[name] = None
    censored.append(missing_target)

    fit = _fitted([*rows, *censored])

    assert fit["right_censored_excluded_count"] == 5
    assert fit["missing_target_excluded_count"] == 1
    assert fit["n_obs"] == baseline_obs
    assert fit["n_train_obs"] == baseline["n_train_obs"]
    assert fit["n_holdout_obs"] == baseline["n_holdout_obs"]
    assert any("right-censored" in warning for warning in fit["warnings"])


def test_unresolved_settlement_guard_right_censors_a_finished_match() -> None:
    """``resolved_ts`` set with a null outcome must drop the observation.

    A match can finish before its outcome is published.  Such a row is
    right-censored -- excluded and counted -- and its forward target is never
    imputed to zero, which would smuggle it into the fit.
    """
    rows = _synthetic_panel(n_wallets=20, n_dates=12, markets_per_date=2)
    baseline = _fitted(rows)

    finished: list[dict[str, object]] = []
    for offset in range(3):
        row = dict(rows[offset])
        row["resolved_ts"] = f"2026-04-0{offset + 1}T12:00:00Z"
        row["token_settlement"] = None
        finished.append(row)

    fit = _fitted([*rows, *finished])

    assert fit["right_censored_excluded_count"] == 3
    assert fit["missing_target_excluded_count"] == baseline[
        "missing_target_excluded_count"
    ]
    # Excluded, not zero-filled: a 0 imputation would raise n_obs by three and
    # move the coefficients.
    assert fit["n_obs"] == baseline["n_obs"]
    assert fit["n_train_obs"] == baseline["n_train_obs"]
    assert _factor(fit, "net_clv")["beta"] == pytest.approx(
        _factor(baseline, "net_clv")["beta"]
    )
    assert any("right-censored" in warning for warning in fit["warnings"])


def test_calendar_split_falls_back_to_chronological_cut() -> None:
    rows = _synthetic_panel(
        n_wallets=20, n_dates=12, markets_per_date=2,
        start=datetime(2024, 1, 1, 12, 0, tzinfo=UTC),
    )
    fit = fit_factor_regression(rows, l2_alpha=0.1)

    assert fit["split_mode"] == "chronological_fallback"
    assert fit["n_train_obs"] + fit["n_holdout_obs"] == fit["n_obs"]
    assert fit["n_holdout_obs"] > 0
    assert any("chronological" in warning for warning in fit["warnings"])


def test_split_override_keeps_calendar_mode() -> None:
    rows = _synthetic_panel(
        n_wallets=20, n_dates=12, markets_per_date=2,
        start=datetime(2024, 1, 1, 12, 0, tzinfo=UTC),
    )
    fit = fit_factor_regression(
        rows,
        l2_alpha=0.1,
        train_end_ts="2024-03-01T00:00:00Z",
        holdout_start_ts="2024-03-01T00:00:00Z",
        holdout_end_ts="2024-06-30T23:59:59Z",
    )
    assert fit["split_mode"] == "calendar_walk_forward"
    assert fit["train_end_ts"] == "2024-03-01T00:00:00Z"
    assert fit["n_holdout_obs"] > 0


def test_composite_target_falls_back_to_available_components() -> None:
    rows = _synthetic_panel(n_wallets=20, n_dates=12, markets_per_date=2)
    for row in rows:
        row.pop("future_net_return")
        row.pop("future_markout_6h")

    fit = fit_factor_regression(rows, l2_alpha=0.1)

    assert fit["target"] == "composite"
    assert fit["target_components"] == ["clv"]
    assert fit["missing_target_excluded_count"] == 0
    assert fit["train_metrics"]["r2"] > 0.8


def test_elastic_net_zeroes_irrelevant_factors() -> None:
    rows = _synthetic_panel()
    fit = fit_factor_regression(rows, l2_alpha=0.4, l1_ratio=0.5)

    assert fit["model"] == "panel_elasticnet"
    betas = [item["beta"] for item in fit["factors"]]
    assert any(abs(beta) == 0.0 for beta in betas), betas
    assert _factor(fit, "net_clv")["beta"] > 0.0


def test_fit_rejects_invalid_input() -> None:
    rows = _synthetic_panel(n_wallets=6, n_dates=4, markets_per_date=2)

    with pytest.raises(FactorRegressionError, match="target must be one of"):
        fit_factor_regression(rows, target="sortino")

    with pytest.raises(FactorRegressionError, match="l1_ratio"):
        fit_factor_regression(rows, l1_ratio=1.5)

    naive = [dict(row) for row in rows]
    for row in naive:
        row["resolved_ts"] = "2025-08-01T12:00:00"
    with pytest.raises(FactorRegressionError, match="naive datetime"):
        fit_factor_regression(naive)

    missing = [{key: value for key, value in row.items() if key != "net_clv"} for row in rows]
    with pytest.raises(FactorRegressionError, match="net_clv"):
        fit_factor_regression(missing)


def test_scores_enforce_non_negative_weights_and_sum_to_one() -> None:
    fit = _scoring_fit(net_clv=1.0)
    panel = _scoring_panel()
    fills = [
        {
            "wallet": "0xshark",
            "condition_id": "cond-a",
            "token_symbol": "YES",
            "direction": "BUY",
            "price_yes": 0.60,
            "notional_usd": 1000.0,
            "ts": "2026-06-09T10:00:00Z",
        }
    ]

    result = score_traders_and_consensus(
        panel, fit, fills=fills, as_of_ts="2026-06-10T00:00:00Z"
    )

    scores = {item["wallet"]: item for item in result["trader_scores"]}
    assert set(scores) == {"0xshark", "0xawful", "0xgrey"}

    for item in result["trader_scores"]:
        assert item["normalized_weight"] >= 0.0
        assert 0.0 <= item["confidence_score"] <= 1.0
        assert len(item["top_factors"]) <= 3
        assert item["composite_skill_score"] == pytest.approx(
            max(0.0, item["predicted_alpha"]) * item["confidence_score"]
        )
        assert item["composite_skill_score"] >= 0.0

    assert scores["0xawful"]["predicted_alpha"] == pytest.approx(-4.0)
    assert scores["0xawful"]["normalized_weight"] == 0.0
    assert scores["0xawful"]["composite_skill_score"] == 0.0
    assert scores["0xshark"]["predicted_alpha"] == pytest.approx(3.0)
    assert scores["0xshark"]["normalized_weight"] == pytest.approx(0.6)
    assert scores["0xgrey"]["predicted_alpha"] == pytest.approx(2.0)
    assert scores["0xgrey"]["normalized_weight"] == pytest.approx(0.4)
    assert scores["0xshark"]["top_factors"][0]["factor_id"] == "net_clv"

    assert result["summary"]["total_weight"] == pytest.approx(1.0)
    assert result["summary"]["n_weighted_traders"] == 2
    assert result["includes_intercept"] is False

    consensus = result["market_consensus"][0]
    assert consensus["condition_id"] == "cond-a"
    assert consensus["raw_crowd_prob"] == pytest.approx(0.60)
    assert consensus["market_price_yes"] == pytest.approx(0.60)
    assert consensus["skill_weighted_prob"] == pytest.approx(1.0)
    assert consensus["consensus_edge"] == pytest.approx(0.40)
    assert consensus["disagreement_index"] == pytest.approx(0.0)
    assert consensus["participating_top_traders"] == 1


def test_disagreement_index_rises_when_weighted_traders_split() -> None:
    fit = _scoring_fit(net_clv=1.0)
    panel = _scoring_panel()
    fills = [
        {
            "wallet": "0xshark",
            "condition_id": "cond-a",
            "token_symbol": "YES",
            "direction": "BUY",
            "price_yes": 0.60,
            "notional_usd": 1000.0,
            "ts": "2026-06-09T10:00:00Z",
        },
        {
            "wallet": "0xgrey",
            "condition_id": "cond-a",
            "token_symbol": "YES",
            "direction": "SELL",
            "price_yes": 0.58,
            "notional_usd": 500.0,
            "ts": "2026-06-09T11:00:00Z",
        },
    ]

    result = score_traders_and_consensus(
        panel, fit, fills=fills, as_of_ts="2026-06-10T00:00:00Z"
    )

    consensus = result["market_consensus"][0]
    assert consensus["participating_top_traders"] == 2
    assert consensus["disagreement_index"] > 0.0
    assert consensus["raw_crowd_prob"] == pytest.approx(
        (0.60 * 1000.0 + 0.58 * 500.0) / 1500.0
    )
    assert consensus["market_price_yes"] == pytest.approx(0.58)
    assert consensus["consensus_edge"] == pytest.approx(
        consensus["skill_weighted_prob"] - 0.58
    )


def test_consensus_window_drops_stale_fills() -> None:
    fit = _scoring_fit(net_clv=1.0)
    panel = _scoring_panel()
    fills = [
        {
            "wallet": "0xshark",
            "condition_id": "cond-a",
            "token_symbol": "YES",
            "direction": "BUY",
            "price_yes": 0.60,
            "notional_usd": 1000.0,
            "ts": "2026-06-09T10:00:00Z",
        },
        {
            "wallet": "0xshark",
            "condition_id": "cond-b",
            "token_symbol": "YES",
            "direction": "BUY",
            "price_yes": 0.40,
            "notional_usd": 1000.0,
            "ts": "2026-01-01T10:00:00Z",
        },
    ]

    result = score_traders_and_consensus(
        panel, fit, fills=fills, as_of_ts="2026-06-10T00:00:00Z"
    )

    markets = {item["condition_id"] for item in result["market_consensus"]}
    assert markets == {"cond-a"}


def test_scoring_rejects_incomplete_fit_and_missing_fills() -> None:
    panel = _scoring_panel()

    with pytest.raises(FactorRegressionError, match="missing coefficients"):
        score_traders_and_consensus(
            panel,
            {"factors": [{"factor_id": "net_clv", "beta": 1.0}]},
            fills=[],
        )

    with pytest.raises(FactorRegressionError, match="market consensus needs fills"):
        score_traders_and_consensus(panel, _scoring_fit(net_clv=1.0))
