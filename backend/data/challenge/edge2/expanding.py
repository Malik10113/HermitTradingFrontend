"""Expanding-window runner: for each test month m (after ``min_train`` training months), fit
every method on months < m and estimate on m; pool and flag (BH, MIN_MATCHES, stability).

Output frames (polars):

* ``monthly``: ESTIMATE_SCHEMA rows per (variant, test month) plus ``variant`` and ``month``.
* ``pooled``: one row per (variant, method, estimand, price_band, timing) over the test months,
  with ``estimand_kind`` (outcome / price_path / predicted / efficiency; see ``estimand_kind``).
  BH families are per (variant, estimand).
* ``calibration``: one row per (test month, calibrator kind) with out-of-sample log loss and the
  Koning & Zijm (2022) tests fitted on the training tokens.
* ``skips``: ``variant``, ``month`` and ``reason`` for every method, calibrator or input that was
  not run (missing required input, or a ValueError/KeyError raised by the method).

Pooling rules: a month contributes only rows with finite ``edge`` and ``se`` and at least one
match. Months hold disjoint matches (each match has one kickoff month), so the pooled edge is the
match-weighted mean and its se is ``sqrt(sum w^2 se^2) / sum w`` with ``w = n_matches``.
"""

from __future__ import annotations

import math
from typing import Any, Sequence

import numpy as np
import polars as pl

from backend.data.challenge.edge2 import calibrate, common
from backend.data.challenge.edge2.contracts import (
    ESTIMATE_SCHEMA,
    FDR_Q,
    MIN_MATCHES,
    MIN_TRAIN_MONTHS,
    STABLE_MIN_MONTHS,
    STABLE_SHARE,
    Inputs,
    MethodSpec,
)

_POOL_KEY = ("variant", "method", "estimand", "price_band", "timing")
# Owner decision: only 2025 kickoff months are scored. Earlier months (2024) may still be training
# months for a 2025 test month, but are never test months.
SCORE_MIN_MONTH = "2025-01"
_SKIP_SCHEMA = {"variant": pl.Utf8, "month": pl.Utf8, "reason": pl.Utf8}
_POOLED_SCHEMA: dict[str, pl.DataType] = {
    "variant": pl.Utf8, "method": pl.Utf8, "estimand": pl.Utf8, "estimand_kind": pl.Utf8,
    "price_band": pl.Utf8,
    "timing": pl.Utf8, "n_entries": pl.Int64, "n_matches": pl.Int64, "months_n": pl.Int64,
    "edge": pl.Float64, "se": pl.Float64, "ci_lo": pl.Float64, "ci_hi": pl.Float64,
    "p_value": pl.Float64, "clv": pl.Float64, "calib": pl.Float64,  # edge = clv + calib when both exist
    "eligible": pl.Boolean, "bh_flag": pl.Boolean,
    "qualifying_months": pl.Int64, "same_sign_share": pl.Float64, "stable": pl.Boolean,
}
_CAL_SCHEMA: dict[str, pl.DataType] = {
    "month": pl.Utf8, "kind": pl.Utf8, "n_train_tokens": pl.Int64, "n_train_matches": pl.Int64,
    "n_tokens": pl.Int64, "n_matches": pl.Int64, "logloss_sum": pl.Float64,
    "logloss_mean": pl.Float64,
    "kz_chi2_calibrated": pl.Float64, "kz_p_calibrated": pl.Float64,
    "kz_chi2_nonlinear": pl.Float64, "kz_p_nonlinear": pl.Float64,
    "kz_chi2_covariates": pl.Float64, "kz_p_covariates": pl.Float64,
}
_MONTHLY_SCHEMA: dict[str, pl.DataType] = {**ESTIMATE_SCHEMA, "variant": pl.Utf8, "month": pl.Utf8}


def _finite(x: Any) -> bool:
    return x is not None and math.isfinite(float(x))


def _nan_to_none(x: float) -> float | None:
    return float(x) if math.isfinite(x) else None


def _tokens_for_calibration(tokens: pl.DataFrame) -> pl.DataFrame:
    """YES tokens only: each binary market is one observation (the NO row is its mirror image)."""
    return tokens.filter(
        (pl.col("token") == "YES")
        & pl.col("kickoff_price").is_not_null()
        & (pl.col("kickoff_price") > 0.01)
        & (pl.col("kickoff_price") < 0.99)
        & pl.col("outcome").is_not_null()
    )


def _leg_covariates(tokens: pl.DataFrame) -> np.ndarray:
    """One-hot covariates for the Koning & Zijm test on YES tokens: draw and away, home is the base."""
    leg = tokens["leg"].to_list()
    return np.column_stack([
        np.array([x == "draw" for x in leg], dtype=float),
        np.array([x == "away" for x in leg], dtype=float),
    ])


def _calibration_rows(train: Inputs, test: Inputs, month: str,
                      skips: list[dict[str, str]]) -> list[dict[str, Any]]:
    tr = _tokens_for_calibration(train.tokens)
    te = _tokens_for_calibration(test.tokens)
    p_tr = tr["kickoff_price"].to_numpy().astype(float)
    y_tr = tr["outcome"].to_numpy().astype(float)
    g_tr = tr["match_key"].to_numpy()
    kz: dict[str, Any] = {}
    try:
        res = calibrate.koning_zijm_test(p_tr, y_tr, g_tr, covariates=_leg_covariates(tr))
        kz = {
            "kz_chi2_calibrated": res["chi2_calibrated"], "kz_p_calibrated": res["p_calibrated"],
            "kz_chi2_nonlinear": res["chi2_nonlinear"], "kz_p_nonlinear": res["p_nonlinear"],
            "kz_chi2_covariates": res["chi2_covariates"], "kz_p_covariates": res["p_covariates"],
        }
        if res["reason"]:  # p-values are None for the rank-deficient tests; say so, never fill 1.0
            skips.append({"variant": "calibration:koning_zijm", "month": month,
                          "reason": f"{res['reason']}: {','.join(res['rank_deficient_tests'])}"})
    except (ValueError, KeyError) as exc:
        skips.append({"variant": "calibration:koning_zijm", "month": month, "reason": str(exc)})
    p_te = te["kickoff_price"].to_numpy().astype(float)
    y_te = te["outcome"].to_numpy().astype(float)
    g_te = te["match_key"].to_numpy()
    rows: list[dict[str, Any]] = []
    for kind, factory in calibrate.FACTORIES.items():
        try:
            model = factory(p_tr, y_tr, g_tr)
        except (ValueError, KeyError) as exc:
            skips.append({"variant": f"calibration:{kind}", "month": month, "reason": str(exc)})
            continue
        if p_te.size:
            q = model.predict(p_te)
            ll = -(y_te * np.log(q) + (1.0 - y_te) * np.log(1.0 - q))
            ll_sum, ll_mean = float(ll.sum()), float(ll.mean())
        else:
            ll_sum, ll_mean = 0.0, None
        rows.append({
            "month": month, "kind": kind,
            "n_train_tokens": int(p_tr.size), "n_train_matches": int(len(set(g_tr.tolist()))),
            "n_tokens": int(p_te.size), "n_matches": int(len(set(g_te.tolist()))),
            "logloss_sum": ll_sum, "logloss_mean": ll_mean, **kz,
        })
    return rows


ESTIMAND_KINDS = ("outcome", "price_path", "predicted", "efficiency")


def estimand_kind(estimand: str | None) -> str:
    """Classify an estimand for the pooled output (``estimand_kind`` column):

    * ``efficiency``: the half-time price-drift test (``halftime_drift*``), not an edge;
    * ``predicted``: a model prediction of the edge (``*_predicted``), no test-month outcome;
    * ``price_path``: an edge whose price is observed after entry (``clv``, ``markout``,
      ``clv_plus_calibration``, ``*_clv_identity``), i.e. built from kickoff or horizon prices;
    * ``outcome``: any other realised edge (``*_realised``, ``settle_*``, ``selected_realised``).

    Unrecognised names are ``outcome``. BH families and ``flaggable`` are unchanged by this label."""
    e = estimand or ""
    if e.startswith("halftime_drift"):
        return "efficiency"
    if e.endswith("_predicted"):
        return "predicted"
    if "clv" in e or "markout" in e:
        return "price_path"
    return "outcome"


def flaggable(estimand: str | None) -> bool:
    """Only outcome-based edge estimands enter BH and stability. Model predictions
    (``*_predicted``: no test-month outcome) and the half-time price-drift efficiency test
    (``halftime_drift*``: not an edge) are reported but never flagged."""
    e = estimand or ""
    return not (e.endswith("_predicted") or e.startswith("halftime_drift"))


def _pool_group(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Pooled estimate over the contributing months of one (variant, cell) group."""
    contrib = [r for r in rows
               if _finite(r.get("edge")) and _finite(r.get("se")) and (r.get("n_matches") or 0) > 0]
    W = float(sum(r["n_matches"] for r in contrib))
    out: dict[str, Any] = {
        "n_entries": int(sum(r["n_entries"] or 0 for r in contrib)),
        "n_matches": int(sum(r["n_matches"] for r in contrib)),
        "months_n": len(contrib),
        "edge": None, "se": None, "ci_lo": None, "ci_hi": None, "p_value": None,
        "clv": None, "calib": None,
        "eligible": False, "bh_flag": False, "qualifying_months": 0,
        "same_sign_share": None, "stable": False,
    }
    if not contrib:
        return out
    edge = sum(r["n_matches"] * r["edge"] for r in contrib) / W
    se = math.sqrt(sum((r["n_matches"] ** 2) * (r["se"] ** 2) for r in contrib)) / W
    out.update({
        "edge": edge, "se": se, "ci_lo": edge - 1.96 * se, "ci_hi": edge + 1.96 * se,
        "p_value": _nan_to_none(common.one_sided_p(edge, se)),
        "eligible": out["n_matches"] >= MIN_MATCHES and flaggable(rows[0].get("estimand")),
    })
    # Decomposition parts use the same n_matches weights as edge, over the contributing months where
    # the part is present; null when no month has it. With both present in every month,
    # edge == clv + calib to floating-point precision.
    for col in ("clv", "calib"):
        present = [r for r in contrib if _finite(r.get(col))]
        w_part = float(sum(r["n_matches"] for r in present))
        out[col] = (sum(r["n_matches"] * float(r[col]) for r in present) / w_part) if present else None
    if not flaggable(rows[0].get("estimand")):
        return out
    qualifying = [r for r in contrib if r["n_matches"] >= MIN_MATCHES]
    out["qualifying_months"] = len(qualifying)
    if qualifying:
        share = sum(1 for r in qualifying if r["edge"] * edge > 0) / len(qualifying)
        out["same_sign_share"] = share
        out["stable"] = len(qualifying) >= STABLE_MIN_MONTHS and share >= STABLE_SHARE
    return out


def _pooled(monthly: pl.DataFrame) -> pl.DataFrame:
    groups: dict[tuple, list[dict[str, Any]]] = {}
    for r in monthly.to_dicts():
        groups.setdefault(tuple(r[k] for k in _POOL_KEY), []).append(r)
    rows: list[dict[str, Any]] = []
    for key in sorted(groups, key=lambda k: tuple("" if x is None else x for x in k)):
        row = dict(zip(_POOL_KEY, key))
        row["estimand_kind"] = estimand_kind(row["estimand"])
        row.update(_pool_group(groups[key]))
        rows.append(row)
    # Benjamini-Hochberg within each (variant, estimand) family, over its eligible cells only.
    for fam in sorted({(r["variant"], r["estimand"] or "") for r in rows}):
        idx = [i for i, r in enumerate(rows)
               if (r["variant"], r["estimand"] or "") == fam and r["eligible"]]
        flags = common.bh_flags([rows[i]["p_value"] for i in idx], FDR_Q)
        for i, flag in zip(idx, flags):
            rows[i]["bh_flag"] = bool(flag)
    if not rows:
        return pl.DataFrame(schema=_POOLED_SCHEMA)
    return pl.DataFrame(rows, schema=_POOLED_SCHEMA)


def run_expanding(inputs: Inputs, methods: Sequence[tuple[MethodSpec, dict[str, Any]]], *,
                  min_train: int = MIN_TRAIN_MONTHS) -> dict[str, pl.DataFrame]:
    """Returns {"monthly": per-month estimates with a ``month`` column, "pooled": per method/cell
    pooled OOS estimates with ``bh_flag`` and ``stable`` columns, "calibration": per-month OOS log
    loss per calibrator, "skips": variant/month/reason for every run that did not produce rows}.

    Each (spec, cfg) pair is a variant labelled ``cfg.get("variant", spec.name)``; labels must be
    unique. Months come from ``common.check_months``, so months outside 2024-08..2025-12 raise."""
    if min_train < 1:
        raise ValueError(f"edge2: min_train must be >= 1, got {min_train}")
    labels = [str(cfg.get("variant", spec.name)) for spec, cfg in methods]
    dup = sorted({x for x in labels if labels.count(x) > 1})
    if dup:
        raise ValueError(f"edge2: duplicate variant labels: {dup}")

    months = common.check_months(inputs.months())
    test_months = months[min_train:]
    monthly_parts: list[pl.DataFrame] = []
    skips: list[dict[str, str]] = []
    cal_parts: list[dict[str, Any]] = []

    for m in test_months:
        if m < SCORE_MIN_MONTH:  # still a training month for later test months; never scored
            skips.append({"variant": "calibration", "month": m, "reason": "before_score_min_month"})
            skips.extend({"variant": label, "month": m, "reason": "before_score_min_month"}
                         for label in labels)
            continue
        train = inputs.restrict({x for x in months if x < m})
        test = inputs.restrict({m})
        cal_parts.extend(_calibration_rows(train, test, m, skips))
        for (spec, cfg), label in zip(methods, labels):
            missing = [n for n in spec.needs if getattr(inputs, n) is None]
            if missing:
                skips.append({"variant": label, "month": m,
                              "reason": f"missing input: {', '.join(missing)}"})
                continue
            cfg2 = {**cfg, "test_month": m}
            try:
                state = spec.fit(train, cfg2)
                est = spec.estimate(state, test, cfg2)
            except (ValueError, KeyError) as exc:
                skips.append({"variant": label, "month": m, "reason": str(exc)})
                continue
            est = est.select(list(ESTIMATE_SCHEMA)).cast(ESTIMATE_SCHEMA)
            monthly_parts.append(est.with_columns(
                pl.lit(label, pl.Utf8).alias("variant"), pl.lit(m, pl.Utf8).alias("month")))

    monthly = (pl.concat(monthly_parts, how="vertical") if monthly_parts
               else pl.DataFrame(schema=_MONTHLY_SCHEMA))
    calibration = (pl.DataFrame(cal_parts, schema=_CAL_SCHEMA) if cal_parts
                   else pl.DataFrame(schema=_CAL_SCHEMA))
    skip_frame = (pl.DataFrame(skips, schema=_SKIP_SCHEMA) if skips
                  else pl.DataFrame(schema=_SKIP_SCHEMA))
    return {
        "monthly": monthly,
        "pooled": _pooled(monthly),
        "calibration": calibration,
        "skips": skip_frame,
    }
