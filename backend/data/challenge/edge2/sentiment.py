"""Round-4 popular-side sentiment: pre-match buys on the crowd's side (home and away legs only).

Literature motivating the split (as cited in the round-4 brief; not re-verified in this module):

- Forrest & Simmons (2008), Applied Economics 40(1), doi:10.1080/00036840701522895: bets on clubs
  with more supporters got better odds (clustered probit, DIFFATTEND marginal effect 0.0021,
  t = 3.20). The effect held in a 2005/06 hold-out but did not beat the overround.
- Franck, Verbeek & Nüesch (2011), Southern Economic Journal, on sentimental preferences.
- Levitt (2004) predicts the opposite: the popular side is overpriced. The test is two-sided.

Popularity proxy. For an entry e on match M at time t, every home/away taker buy on M with
ts < t "supports" a leg: a YES buy supports its own leg, and a NO buy supports the opposite leg
(buying the opponent's NO is support for this side; a NO buy on the draw is not counted because the
draw has no fans). With ``n_own`` = support for e's leg and ``n_other`` = support for the opposite
leg, both counted over ts < t (strict, so e itself and same-second or later prints are excluded):

- denominator = n_own + n_other; below ``MIN_DENOM`` (20) the bucket is "thin";
- share = n_own / denominator; "popular" when share > 0.6, "unpopular" when share < 0.4, else
  "neutral". The comparisons are done on integers (5 * n_own > 3 * den, 5 * n_own < 2 * den), so
  the boundaries are exact.

Scope: draw entries are excluded. NO-token entries are bucketed "no_token" and are not popularity
buckets. Only pre-match entries with minute <= -1 are used. Support counts use every taker buy on
the test months, including prints outside the C3 price grid, because they are flow, not cells.

Nothing is fitted: ``_fit`` returns None. Each (price_band, timing) cell yields
``popular_side_realised`` (outcome - price - fee, the 1x fee) and, over entries with a kickoff
price, ``popular_side_clv_identity`` (kickoff_price - price - fee). ``timing`` is
``"pre|popularity=<bucket>"``. The estimate is two-sided by design: read the CI, which excludes zero
in either direction. ``p_value`` keeps the contract's one-sided H0 (edge <= 0). These are simulated
per-share outcomes; nothing here is a profit claim.
"""

from __future__ import annotations

from typing import Any

import polars as pl

from backend.data.challenge.edge2 import common as C
from backend.data.challenge.edge2.contracts import Inputs, MethodSpec

METHOD = "popular_side"
MIN_DENOM = 20  # n_own + n_other below this is "thin"
PRE_MAX_MINUTE = -1.0  # pre-match entries at least one minute before kickoff
_LEGS = ("home", "away")
_TOKENS = ("YES", "NO")


def _fit(train: Inputs, cfg: dict[str, Any]) -> Any:
    """Model-free: nothing is fitted on training months."""
    return None


def _opposite(leg: pl.Expr) -> pl.Expr:
    return (pl.when(leg == "home").then(pl.lit("away"))
            .when(leg == "away").then(pl.lit("home"))
            .otherwise(pl.lit(None, dtype=pl.Utf8)))


def _support(entries: pl.DataFrame) -> pl.DataFrame:
    """Home/away YES and NO taker buys, each with the leg it supports: YES -> own leg, NO -> the
    opposite leg. Draw rows and null timestamps are dropped."""
    return (entries
            .filter(pl.col("leg").is_in(list(_LEGS)) & pl.col("token").is_in(list(_TOKENS))
                    & pl.col("ts").is_not_null())
            .with_columns(pl.when(pl.col("token") == "YES").then(pl.col("leg"))
                          .otherwise(_opposite(pl.col("leg"))).alias("side")))


def _cumulative(support: pl.DataFrame, side: str) -> pl.DataFrame:
    """(match_key, ts, n_<side>): running count of support for ``side`` through each print time."""
    per = (support.filter(pl.col("side") == side)
           .group_by(["match_key", "ts"]).agg(pl.len().cast(pl.Int64).alias("k"))
           .sort(["match_key", "ts"])
           .with_columns(pl.col("k").cum_sum().over("match_key").alias(f"n_{side}")))
    return per.select("match_key", "ts", f"n_{side}").sort("ts")


def _count_before(queries: pl.DataFrame, support: pl.DataFrame, side: str) -> pl.DataFrame:
    """Per query ``rid``: support for ``side`` with ts < query ts. The query time is shifted back by
    one microsecond (the timestamp resolution) so an as-of backward join gives a strict ``<``."""
    cum = _cumulative(support, side)
    if cum.height == 0:
        return queries.select("rid", pl.lit(0, dtype=pl.Int64).alias(f"n_{side}"))
    left = (queries.with_columns((pl.col("ts") - pl.duration(microseconds=1)).alias("qts"))
            .select("rid", "match_key", "qts").sort("qts"))
    # Both sides are sorted on their as-of key above (and cum is sorted by ts in _cumulative).
    joined = left.set_sorted("qts").join_asof(cum.set_sorted("ts"), left_on="qts", right_on="ts",
                                              by="match_key", strategy="backward")
    return joined.select("rid", pl.col(f"n_{side}").fill_null(0).cast(pl.Int64))


def _popular_rows(test: Inputs) -> pl.DataFrame:
    """Pre-match home/away entries in the C3 grid, with n_own, n_other, bucket and timing."""
    ent = test.entries.with_row_index("rid")
    support = _support(ent)
    kept = C.assign_cells(ent).filter(
        (pl.col("phase") == "pre_match") & (pl.col("minute") <= PRE_MAX_MINUTE)
        & pl.col("leg").is_in(list(_LEGS)) & pl.col("token").is_in(list(_TOKENS))
        & pl.col("ts").is_not_null())
    if kept.height == 0:
        return kept
    q = kept.select("rid", "match_key", "leg", "token", "ts", "minute", "price", "fee", "outcome",
                    "kickoff_price", "price_band")
    for side in _LEGS:
        q = q.join(_count_before(q, support, side), on="rid", how="left")
    is_home = pl.col("leg") == "home"
    own = pl.when(is_home).then(pl.col("n_home")).otherwise(pl.col("n_away"))
    other = pl.when(is_home).then(pl.col("n_away")).otherwise(pl.col("n_home"))
    q = q.with_columns(own.alias("n_own"), other.alias("n_other"))
    den = pl.col("n_own") + pl.col("n_other")
    bucket = (pl.when(pl.col("token") == "NO").then(pl.lit("no_token"))
              .when(den < MIN_DENOM).then(pl.lit("thin"))
              .when(5 * pl.col("n_own") > 3 * den).then(pl.lit("popular"))
              .when(5 * pl.col("n_own") < 2 * den).then(pl.lit("unpopular"))
              .otherwise(pl.lit("neutral")))
    return q.with_columns(
        bucket.alias("bucket"),
        pl.concat_str([pl.lit("pre|popularity="), bucket]).alias("timing"),
    )


def _row(estimand: str, price_band: str, timing: str, n: int, k: int, mean: float, se: float,
         note: str) -> dict[str, Any]:
    return {
        "method": METHOD, "estimand": estimand, "price_band": price_band, "timing": timing,
        "n_entries": int(n), "n_matches": int(k), "edge": mean, "se": se,
        "clv": None, "calib": None, "note": note,
    }


def _emit(rows: pl.DataFrame, cfg: dict[str, Any]) -> pl.DataFrame:
    """Per (price_band, timing) cell: realised edge over every row, and the CLV identity over rows
    with a kickoff price."""
    weight = cfg.get("weight", "match")
    e = rows.drop_nulls(["price_band", "timing"]).with_columns(C.edge_expr().alias("_edge"))
    if e.height == 0:
        return C.empty_estimates()
    out: list[dict[str, Any]] = []
    for pb, tm in sorted(set(zip(e["price_band"].to_list(), e["timing"].to_list()))):
        sub = e.filter((pl.col("price_band") == pb) & (pl.col("timing") == tm))
        mean, se, n, k = C.cluster_mean(sub, "_edge", weight=weight)
        if k >= 1:
            out.append(_row(f"{METHOD}_realised", pb, tm, n, k, mean, se,
                            f"realised edge: outcome - price - fee; weight={weight}"))
        clv = sub.filter(pl.col("kickoff_price").is_not_null()).with_columns(
            (pl.col("kickoff_price") - pl.col("price") - pl.col("fee")).alias("_clv"))
        if clv.height:
            m2, s2, n2, k2 = C.cluster_mean(clv, "_clv", weight=weight)
            if k2 >= 1:
                out.append(_row(f"{METHOD}_clv_identity", pb, tm, n2, k2, m2, s2,
                                f"clv identity: kickoff_price - price - fee; weight={weight}"))
    if not out:
        return C.empty_estimates()
    return C.estimates_frame(out)


def _estimate(state: Any, test: Inputs, cfg: dict[str, Any]) -> pl.DataFrame:
    """Popular-side buckets for the test months: realised edge and CLV identity per cell."""
    return _emit(_popular_rows(test), cfg)


METHODS: list[MethodSpec] = [
    MethodSpec(name=METHOD, phase="pre_match", fit=_fit, estimate=_estimate),
]
