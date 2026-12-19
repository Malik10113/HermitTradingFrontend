"""I2: goal-surprise calibration (Choi & Hui 2014): logit(Y) = logit(p) + alpha_t + beta_t * surprise, by minutes since the goal, fitted on training snapshots after goals.

Token identity: ``token`` is "YES" or "NO"; ``price`` is the price paid for that token. The scorer's
win token is leg ("home"/"away" = the scorer's side) with ``token == "YES"``.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import polars as pl

from backend.data.challenge.edge2 import common as C
from backend.data.challenge.edge2.contracts import Inputs, MethodSpec

WINDOW_PRE_MIN = 3.0  # pre-goal price: latest YES snapshot with minute in [m_g - 3, m_g)
WINDOW_POST_MIN = 30.0  # post-goal observations and in-play entries: minute in (m_g, m_g + 30]
BUCKET_LABELS: tuple[str, ...] = ("(0,5]", "(5,15]", "(15,30]")
BUCKET_UPPER: tuple[float, ...] = (5.0, 15.0, 30.0)  # tau <= upper -> bucket
MIN_GOALS = 30  # fewer goals in a bucket -> bucket unusable
PRICE_LO, PRICE_HI = 0.01, 0.99  # fit observations: strictly inside
MAX_ITER = 100
N_PARAM = 2 * len(BUCKET_LABELS)  # (alpha_b, beta_b) per bucket, stacked
NAME = "surprise"
ESTIMAND_PREDICTED = f"{NAME}_predicted"  # model edge e_hat over all scored entries; NOT an outcome test
ESTIMAND_SELECTED_REALISED = f"{NAME}_selected_realised"  # realised edge over entries with e_hat > 0
METHOD_NAME = "goal_surprise"


def _empty_goals() -> pl.DataFrame:
    return pl.DataFrame(schema={
        "match_key": pl.Utf8, "gid": pl.UInt32, "minute": pl.Float64, "is_home": pl.Boolean,
        "scorer_leg": pl.Utf8, "next_minute": pl.Float64, "p_home": pl.Float64, "p_away": pl.Float64,
        "qualifying": pl.Boolean, "s": pl.Float64,
    })


def _goal_table(events: pl.DataFrame | None, snapshots: pl.DataFrame) -> pl.DataFrame:
    """One row per goal (all goals, so the next-goal cutoff sees every goal). ``qualifying`` is true
    when both YES prices (home, away) exist in the pre-goal window; ``s`` = P(non-scorer) - P(scorer)."""
    if events is None or events.is_empty():
        return _empty_goals()
    goals = (
        events.filter(
            (pl.col("kind") == "goal") & pl.col("is_home").is_not_null() & pl.col("minute").is_not_null()
        )
        .select("match_key", "minute", "is_home")
        .sort("match_key", "minute")
        .with_row_index("gid")
    )
    if goals.is_empty():
        return _empty_goals()
    goals = goals.with_columns(
        pl.col("minute").shift(-1).over("match_key").alias("next_minute"),
        pl.when(pl.col("is_home")).then(pl.lit("home")).otherwise(pl.lit("away")).alias("scorer_leg"),
    )
    snap = snapshots.filter(
        (pl.col("token") == "YES") & pl.col("leg").is_in(["home", "away"])
        & pl.col("price").is_not_null() & pl.col("minute").is_not_null()
    ).select("match_key", "leg", pl.col("minute").alias("snap_minute"), "price")
    base = goals.select("gid", "match_key", pl.col("minute").alias("goal_minute"))
    for leg in ("home", "away"):
        last = (
            base.join(snap.filter(pl.col("leg") == leg), on="match_key")
            .filter(
                (pl.col("snap_minute") < pl.col("goal_minute"))
                & (pl.col("snap_minute") >= pl.col("goal_minute") - WINDOW_PRE_MIN)
            )
            .sort("snap_minute")
            .group_by("gid")
            .agg(pl.col("price").last().alias(f"p_{leg}"))
        )
        goals = goals.join(last, on="gid", how="left")
    return goals.with_columns(
        (pl.col("p_home").is_not_null() & pl.col("p_away").is_not_null()).alias("qualifying"),
        pl.when(pl.col("is_home"))
        .then(pl.col("p_away") - pl.col("p_home"))
        .otherwise(pl.col("p_home") - pl.col("p_away"))
        .alias("s"),
    )


def _observations(goals: pl.DataFrame, snapshots: pl.DataFrame) -> pl.DataFrame:
    """Scorer's-leg YES snapshots after each qualifying goal, strictly before the match's next goal."""
    q = goals.filter(pl.col("qualifying")).select(
        "gid", "match_key", "minute", "scorer_leg", "next_minute", "s"
    )
    snap = snapshots.filter(
        (pl.col("token") == "YES") & pl.col("leg").is_in(["home", "away"])
        & pl.col("price").is_between(PRICE_LO, PRICE_HI, closed="none")
        & pl.col("outcome").is_not_null() & pl.col("minute").is_not_null()
    ).select("match_key", "leg", pl.col("minute").alias("snap_minute"), "price", "outcome")
    tau = pl.col("snap_minute") - pl.col("minute")
    return (
        q.join(snap, on="match_key")
        .filter(pl.col("leg") == pl.col("scorer_leg"))
        .filter(
            (tau > 0) & (tau <= WINDOW_POST_MIN)
            & (pl.col("snap_minute") < pl.col("next_minute").fill_null(math.inf))
        )
        .with_columns(
            tau.alias("tau"),
            pl.when(tau <= BUCKET_UPPER[0]).then(pl.lit(0))
            .when(tau <= BUCKET_UPPER[1]).then(pl.lit(1))
            .otherwise(pl.lit(2)).cast(pl.Int64).alias("bucket"),
            pl.col("outcome").alias("y"),
        )
        .select("gid", "match_key", "bucket", "snap_minute", "tau", "price", "y", "s")
    )


def _irls(y: np.ndarray, p: np.ndarray, s: np.ndarray, clusters: np.ndarray) -> tuple[np.ndarray, np.ndarray] | None:
    """Logistic regression of y on [1, s] with offset logit(p); match-clustered sandwich covariance.
    Returns (beta, V) or None when the fit does not converge or the covariance is not usable."""
    offset = C.logit(p)
    x = np.column_stack([np.ones_like(s), s])
    beta = np.zeros(2)
    converged = False
    for _ in range(MAX_ITER):
        mu = C.expit(offset + x @ beta)
        h = x.T @ (x * (mu * (1 - mu))[:, None])
        try:
            step = np.linalg.solve(h, x.T @ (y - mu))
        except np.linalg.LinAlgError:
            return None
        beta = beta + step
        if not np.all(np.isfinite(beta)):
            return None
        if float(np.max(np.abs(step))) < 1e-10:
            converged = True
            break
    if not converged:
        return None
    mu = C.expit(offset + x @ beta)
    h = x.T @ (x * (mu * (1 - mu))[:, None])
    try:
        h_inv = np.linalg.inv(h)
    except np.linalg.LinAlgError:
        return None
    uniq, codes = np.unique(clusters, return_inverse=True)
    n_clusters = len(uniq)
    if n_clusters < 2:
        return None
    scores = x * (y - mu)[:, None]
    sums = np.zeros((n_clusters, 2))
    np.add.at(sums, codes, scores)
    meat = sums.T @ sums
    v = h_inv @ meat @ h_inv * (n_clusters / (n_clusters - 1))
    if not np.all(np.isfinite(v)):
        return None
    return beta, v


def _fit(train: Inputs, cfg: dict[str, Any]) -> Any:
    goals = _goal_table(train.events, train.snapshots)
    obs = _observations(goals, train.snapshots)
    buckets: list[dict[str, Any]] = []
    for b, label in enumerate(BUCKET_LABELS):
        sub = obs.filter(pl.col("bucket") == b)
        n_goals = int(sub["gid"].n_unique()) if sub.height else 0
        rec: dict[str, Any] = {
            "label": label, "n_goals": n_goals, "n_obs": sub.height, "usable": False,
            "alpha": math.nan, "beta": math.nan, "V": np.zeros((2, 2)),
        }
        if n_goals >= MIN_GOALS:
            fitted = _irls(
                sub["y"].to_numpy().astype(float), sub["price"].to_numpy().astype(float),
                sub["s"].to_numpy().astype(float), sub["match_key"].to_numpy(),
            )
            if fitted is not None:
                beta, v = fitted
                rec.update(usable=True, alpha=float(beta[0]), beta=float(beta[1]), V=v)
        buckets.append(rec)
    return {"buckets": buckets, "n_qualifying_goals": int(goals["qualifying"].sum()) if goals.height else 0}


def _score_entries(state: Any, test: Inputs) -> pl.DataFrame:
    """Per in-play entry on the scorer's leg after a qualifying goal (within 30 minutes, before the next
    goal): model edge, the model probability of the bought side, and the gradient wrt (alpha, beta)."""
    buckets = state["buckets"]
    usable = np.array([bool(b["usable"]) for b in buckets])
    alpha = np.array([b["alpha"] for b in buckets], dtype=float)
    beta = np.array([b["beta"] for b in buckets], dtype=float)
    goals = _goal_table(test.events, test.snapshots)
    ent = test.entries.filter(
        (pl.col("phase") == "in_play") & pl.col("leg").is_in(["home", "away"])
        & pl.col("token").is_in(["YES", "NO"]) & pl.col("minute").is_not_null()
        & pl.col("price").is_not_null() & pl.col("fee").is_not_null()
    )
    ent = C.assign_cells(ent).sort("match_key", "minute")
    gl = (
        goals.select(
            "match_key", pl.col("minute").alias("g_minute"), pl.col("scorer_leg").alias("g_leg"),
            pl.col("qualifying").alias("g_qual"), pl.col("s").alias("g_s"),
        )
        .sort("match_key", "g_minute")
    )
    if ent.is_empty() or gl.is_empty():
        return ent.head(0).with_columns(
            pl.lit(None, dtype=pl.Float64).alias("model_edge"),
        )
    joined = ent.join_asof(
        gl, left_on="minute", right_on="g_minute", by="match_key",
        strategy="backward", allow_exact_matches=True,
    )
    tau = pl.col("minute") - pl.col("g_minute")
    joined = joined.filter(
        pl.col("g_minute").is_not_null() & pl.col("g_qual").fill_null(False)
        & (pl.col("g_leg") == pl.col("leg")) & (tau > 0) & (tau <= WINDOW_POST_MIN)
    ).with_columns(
        tau.alias("tau"),
        pl.when(tau <= BUCKET_UPPER[0]).then(pl.lit(0))
        .when(tau <= BUCKET_UPPER[1]).then(pl.lit(1))
        .otherwise(pl.lit(2)).cast(pl.Int64).alias("bucket"),
    )
    joined = joined.filter(pl.Series(usable[joined["bucket"].to_numpy().astype(np.int64)], dtype=pl.Boolean))
    bucket = joined["bucket"].to_numpy().astype(np.int64)
    n = joined.height
    is_yes = (joined["token"] == "YES").to_numpy()
    price = joined["price"].to_numpy().astype(float)
    fee = joined["fee"].to_numpy().astype(float)
    s = joined["g_s"].to_numpy().astype(float)
    p_yes = np.where(is_yes, price, 1.0 - price)
    lin = C.logit(p_yes) + alpha[bucket] + beta[bucket] * s
    q_yes = C.expit(lin)
    q_side = np.where(is_yes, q_yes, 1.0 - q_yes)
    model_edge = q_side - price - fee
    d = np.where(is_yes, 1.0, -1.0) * q_yes * (1.0 - q_yes)
    grad = np.zeros((n, N_PARAM))
    rows = np.arange(n)
    grad[rows, 2 * bucket] = d
    grad[rows, 2 * bucket + 1] = d * s
    extra = [pl.Series("q_side", q_side), pl.Series("model_edge", model_edge)]
    extra += [pl.Series(f"g{i}", grad[:, i]) for i in range(N_PARAM)]
    return joined.with_columns(extra)


def _block_cov(state: Any) -> np.ndarray:
    v = np.zeros((N_PARAM, N_PARAM))
    for b, rec in enumerate(state["buckets"]):
        if rec["usable"]:
            v[2 * b:2 * b + 2, 2 * b:2 * b + 2] = np.asarray(rec["V"], dtype=float)
    return v


def _estimate(state: Any, test: Inputs, cfg: dict[str, Any]) -> pl.DataFrame:
    """Two rows per (price_band, timing) cell.

    ``<name>_predicted``: weighted mean of the train-fitted model edge e_hat over every scored entry;
    se = sampling se of that mean plus the parameter se sqrt(g'Vg). Informational only: it uses no
    outcome and is not an outcome test.

    ``<name>_selected_realised``: entries with e_hat > 0 and a realised outcome; edge and se are the
    weighted mean and sampling se of the realised edge ``outcome - price - fee``; calib is the weighted
    mean of e_hat over the same entries. This is the only outcome test of the method.
    """
    weight = cfg.get("weight", "match")
    scored = _score_entries(state, test)
    if scored.is_empty() or "model_edge" not in scored.columns:
        return C.empty_estimates()
    v = _block_cov(state)
    note_buckets = ", ".join(f"{r['label']}: goals={r['n_goals']}" for r in state["buckets"])
    unusable = [r["label"] for r in state["buckets"] if not r["usable"]]
    note = (f"goal_surprise: {note_buckets}; unusable={unusable or 'none'}; "
            f"surprise=P(non-scorer)-P(scorer); weight={weight}")
    gcols = [f"g{i}" for i in range(N_PARAM)]
    rows: list[dict[str, Any]] = []
    cells = scored.partition_by(["price_band", "timing"], as_dict=True)
    for key, cell in sorted(cells.items(), key=lambda kv: (str(kv[0][0]), str(kv[0][1]))):
        pb, tm = key
        mean, se_s, n, k = C.cluster_mean(cell, "model_edge", weight=weight)
        g = cell.select(gcols).to_numpy().mean(axis=0)
        se_p = math.sqrt(max(float(g @ v @ g), 0.0))
        se = math.sqrt(se_s**2 + se_p**2) if math.isfinite(se_s) else math.nan
        rows.append({
            "method": METHOD_NAME, "estimand": ESTIMAND_PREDICTED, "price_band": pb, "timing": tm,
            "n_entries": n, "n_matches": k, "edge": mean, "se": se, "p_value": None,
            "clv": None, "calib": mean,
            "note": f"{note}; predicted e_hat, not an outcome test; clv null; calib = edge",
        })
        sel = cell.filter(
            (pl.col("model_edge") > 0) & pl.col("outcome").is_not_null() & pl.col("outcome").is_finite()
        ).with_columns(C.edge_expr().alias("realised"))
        r_mean, r_se, r_n, r_k = C.cluster_mean(sel, "realised", weight=weight)
        e_mean, _, _, _ = C.cluster_mean(sel, "model_edge", weight=weight)
        rows.append({
            "method": METHOD_NAME, "estimand": ESTIMAND_SELECTED_REALISED, "price_band": pb, "timing": tm,
            "n_entries": r_n, "n_matches": r_k, "edge": r_mean, "se": r_se,
            "clv": None, "calib": e_mean,
            "note": f"{note}; selected e_hat > 0 with realised outcome; edge = realised outcome - price - fee; "
                    "calib = mean e_hat over the same entries; clv null",
        })
    if not rows:
        return C.empty_estimates()
    return C.estimates_frame(rows)


METHOD = MethodSpec(name="goal_surprise", phase="in_play", fit=_fit, estimate=_estimate, needs=('events',))
