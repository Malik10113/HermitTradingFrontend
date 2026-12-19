"""Round 2: consensus-divergence selection from football-data pre-closing odds (Kaunitz, Zhong &
Kreiner 2017, arXiv:1710.02824: the bookmaker consensus probability is an accurate predictor, and
buying when the offered odds beat the consensus by a margin earned positive returns out of sample).

Consensus q is the market-average pre-closing price (football-data ``avg_preclose``), devigged
multiplicatively. For the entry's token, q_token is q for YES and 1 - q for NO. An entry is selected
when the predicted per-share edge exceeds alpha, where the predicted edge is
``q_token - price - fee`` (fee = 0.05 * p * (1 - p), 1x). Pre-match only; no fallback source: an
entry whose match has no usable ``avg_preclose`` quote is not selected.

Timing: football-data collects pre-closing odds on Friday afternoons (weekend fixtures) and Tuesday
afternoons (midweek). The exact minute is unknown, so only entries from the last 2 hours before
kickoff (minute >= -120, ``CONSENSUS_WINDOW_MIN``) are used. This is an approximation, not a
guarantee: it assumes the afternoon collection precedes kickoff minus 2 h, which holds for evening
kickoffs but not for kickoffs earlier than the collection time plus 2 h. The collection time is not
recorded, so that residual is a stated limit of the estimand.

Estimands per alpha and (price_band, timing) cell:
  ``consensus_a{NN}_realised``  mean of ``outcome - price - fee`` over selected entries (estimate
                                with se and one-sided p-value);
  ``consensus_a{NN}_predicted`` mean of the predicted edge over the same entries (no p-value: it is a
                                forecast of the realised edge, not a test of it).
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import polars as pl

from backend.data.challenge.edge2.common import (
    assign_cells,
    cluster_mean,
    edge_expr,
    empty_estimates,
    estimates_frame,
)
from backend.data.challenge.edge2.contracts import Inputs, MethodSpec
from backend.data.challenge.edge2.outside import devig

METHOD_NAME = "consensus_select"
SOURCE = "avg_preclose"
DEVIG_METHOD = "multiplicative"
DEFAULT_ALPHAS: tuple[float, ...] = (0.02, 0.05)
CONSENSUS_WINDOW_MIN = 120  # last 2 h before kickoff (minutes); earlier entries may predate the snapshot


def _alphas(cfg: dict[str, Any]) -> tuple[float, ...]:
    alphas = tuple(float(a) for a in cfg.get("alphas", DEFAULT_ALPHAS))
    if not alphas or any((not math.isfinite(a)) or a < 0 for a in alphas):
        raise ValueError(f"edge2 consensus_select: alphas must be finite and >= 0, got {alphas!r}")
    return alphas


def _fit(train: Inputs, cfg: dict[str, Any]) -> Any:
    return None  # no fitted state: the consensus is the devigged pre-closing average itself


def _quotes(outside: pl.DataFrame | None) -> pl.DataFrame | None:
    """One devigged consensus per match_key: match_key, p_home, p_draw, p_away. Non-finite rows
    are dropped before one quote per match is chosen (sort by kickoff_date and odds)."""
    if outside is None:
        return None
    out = outside.filter((pl.col("source") == SOURCE) & (pl.col("stale") == False))  # noqa: E712
    if out.height == 0:
        return None
    probs = devig(out["odds_home"].to_numpy(), out["odds_draw"].to_numpy(),
                  out["odds_away"].to_numpy(), DEVIG_METHOD)
    quotes = out.with_columns(
        pl.Series("p_home", probs[:, 0]), pl.Series("p_draw", probs[:, 1]),
        pl.Series("p_away", probs[:, 2]),
    )
    quotes = quotes.filter(pl.col("p_home").is_finite() & pl.col("p_draw").is_finite()
                           & pl.col("p_away").is_finite())
    quotes = quotes.sort(["kickoff_date", "odds_home", "odds_draw", "odds_away"], nulls_last=True)
    return quotes.unique(subset=["match_key"], keep="first", maintain_order=True).select(
        ["match_key", "p_home", "p_draw", "p_away"])


def _leg_probability() -> pl.Expr:
    return (pl.when(pl.col("leg") == "home").then(pl.col("p_home"))
            .when(pl.col("leg") == "draw").then(pl.col("p_draw"))
            .when(pl.col("leg") == "away").then(pl.col("p_away"))
            .otherwise(None))


def _frame(test: Inputs) -> tuple[pl.DataFrame, int] | None:
    """Pre-match entries in the timing window with a consensus, with q_token, the predicted edge
    and the realised edge. Returns (frame, entries without a usable consensus) or None."""
    pre = test.entries.filter(
        (pl.col("phase") == "pre_match") & (pl.col("minute") >= -CONSENSUS_WINDOW_MIN)
        & pl.col("outcome").is_not_null() & pl.col("fee").is_not_null())
    quotes = _quotes(test.outside)
    if quotes is None or pre.height == 0:
        return None
    joined = pre.join(quotes, on="match_key", how="inner")
    no_consensus = pre.height - joined.height
    joined = joined.with_columns(_leg_probability().alias("q_leg")).filter(
        pl.col("q_leg").is_not_null() & pl.col("token").str.to_uppercase().is_in(["YES", "NO"]))
    if joined.height == 0:
        return None
    frame = assign_cells(joined)  # price range, minute sign and cell labels
    if frame.height == 0:
        return None
    is_yes = pl.col("token").str.to_uppercase() == "YES"
    frame = frame.with_columns(
        pl.when(is_yes).then(pl.col("q_leg")).otherwise(1.0 - pl.col("q_leg")).alias("q_token"),
    ).with_columns(
        (pl.col("q_token") - pl.col("price") - pl.col("fee")).alias("pred_edge"),
        edge_expr().alias("realised"),
    )
    return frame, no_consensus


def _estimate(state: Any, test: Inputs, cfg: dict[str, Any]) -> pl.DataFrame:
    alphas = _alphas(cfg)
    weight = cfg.get("weight", "match")
    got = _frame(test)
    if got is None:
        return empty_estimates()
    frame, no_consensus = got
    rows: list[dict] = []
    for alpha in alphas:
        tag = f"consensus_a{int(alpha * 100):02d}"
        sel = frame.filter(pl.col("pred_edge") > alpha)
        if sel.height == 0:
            continue
        note = (f"consensus={SOURCE}; devig={DEVIG_METHOD}; window_min>=-{CONSENSUS_WINDOW_MIN}; "
                f"alpha={alpha:g}; select=(q_token - price - fee) > alpha; fallback=none; "
                f"entries_without_consensus={no_consensus}; weight={weight}; "
                "predicted rows carry no p-value")
        cells = sel.partition_by(["price_band", "timing"], as_dict=True, maintain_order=False)
        for band, timing in sorted(cells.keys()):
            sub = cells[(band, timing)]
            edge, se, n_rows, k = cluster_mean(sub, "realised", weight=weight)
            pred, pred_se, _, _ = cluster_mean(sub, "pred_edge", weight=weight)
            rows.append({
                "method": METHOD_NAME, "estimand": f"{tag}_realised",
                "price_band": band, "timing": timing, "n_entries": n_rows, "n_matches": k,
                "edge": edge if math.isfinite(edge) else None,
                "se": se if math.isfinite(se) else None,
                "note": note,
            })
            rows.append({
                "method": METHOD_NAME, "estimand": f"{tag}_predicted",
                "price_band": band, "timing": timing, "n_entries": n_rows, "n_matches": k,
                "edge": pred if math.isfinite(pred) else None,
                "se": pred_se if math.isfinite(pred_se) else None,
                "p_value": None,
                "note": note,
            })
    return estimates_frame(rows) if rows else empty_estimates()


METHODS: list[MethodSpec] = [
    MethodSpec(name=METHOD_NAME, phase="pre_match", fit=_fit, estimate=_estimate,
               needs=("outside",)),
]
