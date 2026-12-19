"""I4: half-time drift test (Croxson & Reade 2014): price change across the interval after goals in the last 5 minutes of the first half."""

from __future__ import annotations

from typing import Any

import polars as pl

from backend.data.challenge.edge2 import common as C
from backend.data.challenge.edge2.contracts import Inputs, MethodSpec

CUSP_MINUTES = 5.0  # a goal with minute in [halftime_minute - 5, halftime_minute] is on the cusp
ESTIMAND = "halftime_drift_scorer_yes"
PRICE_BAND = "all"
TIMING = "halftime"
SKIP_REASONS = ("no_halftime_pair", "no_cusp_goal", "ambiguous_token", "missing_price", "bad_order")


def _fit(train: Inputs, cfg: dict[str, Any]) -> Any:
    return None  # no parameters: the test is a model-free price change


def _drifts(test: Inputs, skips: dict[str, int]) -> pl.DataFrame:
    """One row per match: ``drift`` = scorer-leg YES price at the last snapshot <= second_half - 1
    minus the price at the first snapshot >= halftime + 1. Skip counts are added into ``skips``."""
    empty = pl.DataFrame(schema={"match_key": pl.Utf8, "drift": pl.Float64})
    ev = test.events
    if ev is None or ev.height == 0:
        return empty
    keys = ev["match_key"].n_unique()
    ev = ev.filter(pl.col("minute").is_not_null())

    ht = ev.filter(pl.col("kind") == "halftime").group_by("match_key").agg(pl.col("minute").min().alias("ht_min"))
    sh = ev.filter(pl.col("kind") == "second_half").group_by("match_key").agg(pl.col("minute").min().alias("sh_min"))
    pairs = ht.join(sh, on="match_key", how="inner")
    skips["no_halftime_pair"] += keys - pairs.height

    # The last cusp goal (by minute, then event time) with a known scorer side.
    goals = (
        ev.filter((pl.col("kind") == "goal") & pl.col("is_home").is_not_null())
        .join(pairs, on="match_key", how="inner")
        .filter((pl.col("minute") >= pl.col("ht_min") - CUSP_MINUTES) & (pl.col("minute") <= pl.col("ht_min")))
        .sort(["match_key", "minute", "event_ts_s"])
        .unique(subset=["match_key"], keep="last", maintain_order=True)
    )
    cand = goals.select(
        "match_key",
        pl.when(pl.col("is_home")).then(pl.lit("home")).otherwise(pl.lit("away")).alias("leg"),
        "ht_min",
        "sh_min",
    )
    skips["no_cusp_goal"] += pairs.height - cand.height

    yes = (
        test.snapshots.filter(
            (pl.col("token") == "YES") & pl.col("price").is_not_null() & pl.col("minute").is_not_null()
        )
        .select("match_key", "leg", "condition_id", "minute", "price")
    )
    cs = yes.join(cand, on=["match_key", "leg"], how="inner")
    amb = (
        cs.group_by(["match_key", "leg"])
        .agg(pl.col("condition_id").n_unique().alias("n_cid"))
        .filter(pl.col("n_cid") > 1)
        .select("match_key", "leg")
    )
    skips["ambiguous_token"] += amb.height
    cand = cand.join(amb, on=["match_key", "leg"], how="anti")
    cs = cs.join(amb, on=["match_key", "leg"], how="anti")

    first_after = (
        cs.filter(pl.col("minute") >= pl.col("ht_min") + 1)
        .sort("minute")
        .group_by(["match_key", "leg"], maintain_order=True)
        .agg(pl.col("minute").first().alias("p1_min"), pl.col("price").first().alias("p1"))
    )
    last_before = (
        cs.filter(pl.col("minute") <= pl.col("sh_min") - 1)
        .sort("minute", descending=True)
        .group_by(["match_key", "leg"], maintain_order=True)
        .agg(pl.col("minute").first().alias("p2_min"), pl.col("price").first().alias("p2"))
    )
    res = cand.join(first_after, on=["match_key", "leg"], how="left").join(
        last_before, on=["match_key", "leg"], how="left"
    )
    have = pl.col("p1").is_not_null() & pl.col("p2").is_not_null()
    skips["missing_price"] += res.filter(~have).height
    res = res.filter(have)
    skips["bad_order"] += res.filter(pl.col("p1_min") >= pl.col("p2_min")).height
    res = res.filter(pl.col("p1_min") < pl.col("p2_min"))
    return res.select("match_key", (pl.col("p2") - pl.col("p1")).alias("drift")).sort("match_key")


def _row(edge: float | None, se: float | None, k: int, note: str) -> dict[str, Any]:
    return {
        "method": METHOD.name,
        "estimand": ESTIMAND,
        "price_band": PRICE_BAND,
        "timing": TIMING,
        "n_entries": k,
        "n_matches": k,
        "edge": edge,
        "se": se,
        "clv": None,
        "calib": None,
        "note": note,
    }


def _estimate(state: Any, test: Inputs, cfg: dict[str, Any]) -> pl.DataFrame:
    C.check_months(test.months())
    skips = {reason: 0 for reason in SKIP_REASONS}
    drifts = _drifts(test, skips)
    k = drifts.height
    skip_txt = ", ".join(f"{reason}={skips[reason]}" for reason in SKIP_REASONS)
    if k < 2:
        note = f"insufficient: k={k} matches with a usable drift (need >= 2); skipped {skip_txt}"
        return C.estimates_frame([_row(None, None, k, note)])
    mean, se, _, _ = C.cluster_mean(drifts, "drift", weight="match")
    note = (
        f"k={k}; drift = scorer-leg YES price change from halftime+1 to second_half-1 "
        f"(positive = underreaction); skipped {skip_txt}"
    )
    return C.estimates_frame([_row(mean, se, k, note)])


METHOD = MethodSpec(name="halftime_drift", phase="in_play", fit=_fit, estimate=_estimate, needs=('events',))
