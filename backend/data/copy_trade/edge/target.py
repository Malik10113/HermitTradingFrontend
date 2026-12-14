"""Target (atom A6): executable ask, fee, edge_settle, edge_h, calibration.

Signatures are frozen; see ``contracts.py``.  Conventions:

* Prices are token probabilities.  Missing values are null with a reason from
  ``C.NULL_REASONS``; never 0 for missing.
* The ask is never Frictionless: a fallback is always the Conservative profile
  (``model.profiled_price``), and a book fill is used only when the book side
  is present, fresh, and has size.
* Fees come from ``fee_regime.historical_sports_rate`` evaluated at the
  execution instant ``exec_ts_s`` (not the decision instant).
"""

from __future__ import annotations

from typing import Any

import numpy as np
import polars as pl

from backend.data.copy_trade import fee_regime, model
from backend.data.copy_trade.edge import contracts as C

BUILDER_VERSION = "edge.target.v1"

# A book fill counts as complete at this fraction of the stake.
_FULL_FILL = 1.0 - 1e-9
# Logit clip used by the calibration regression (prices are clipped first, so
# the clip is the same on the price and the logit scale).
_LOGIT_CLIP = 1e-4
_IRLS_MAX_ITER = 100
_IRLS_TOL = 1e-10
# Upper bound on bootstrap index-matrix cells held in memory at once.
_BOOT_CELLS = 2_000_000


def _require_unique(frame: pl.DataFrame, keys: list[str], name: str) -> None:
    """Raise if ``frame`` has duplicate ``keys``: joins must not fan out silently."""

    if frame.height and frame.select(keys).is_duplicated().any():
        raise ValueError(f"{name} has duplicate rows for key {keys}")


def executable_ask(queries: pl.DataFrame, *, book_fills: pl.DataFrame, last_prints: pl.DataFrame) -> pl.DataFrame:
    """For queries [token_key, ts_s, exec_ts_s]: book_fills (BOOK_FILL at exec_ts_s) and last_prints
    (LAST_PRINT at exec_ts_s) -> [token_key, ts_s, a, exec_source, fill_frac].  Book when
    book_null_reason is null and fill_frac > 0 ('book', or 'book_partial' if < 1); otherwise
    Conservative slippage on last_price via ``model.profiled_price`` ('conservative_fallback');
    no last price -> a null, 'unfilled'.  Never Frictionless.

    Output rows follow the query order.  Duplicate keys in ``book_fills`` or
    ``last_prints`` raise ``ValueError``.
    """

    q = queries.select(["token_key", "ts_s", "exec_ts_s"]).with_row_index("_row")

    bf = book_fills.select(["token_key", "ts_s", "vwap_ask", "fill_frac", "book_null_reason"])
    _require_unique(bf, ["token_key", "ts_s"], "book_fills")
    bf = bf.rename(
        {"ts_s": "_bf_ts", "vwap_ask": "_bf_vwap", "fill_frac": "_bf_frac", "book_null_reason": "_bf_reason"}
    ).with_columns(pl.lit(True).alias("_bf_hit"))

    lp = last_prints.select(["token_key", "ts_s", "last_price"])
    _require_unique(lp, ["token_key", "ts_s"], "last_prints")
    lp = lp.rename({"ts_s": "_lp_ts", "last_price": "_lp_price"}).with_columns(pl.lit(True).alias("_lp_hit"))

    joined = (
        q.join(bf, left_on=["token_key", "exec_ts_s"], right_on=["token_key", "_bf_ts"], how="left")
        .join(lp, left_on=["token_key", "exec_ts_s"], right_on=["token_key", "_lp_ts"], how="left")
        .sort("_row")
    )

    joined = joined.with_columns(
        (
            pl.col("_bf_hit").fill_null(False)
            & pl.col("_bf_vwap").is_not_null()
            & pl.col("_bf_reason").is_null()
            & (pl.col("_bf_frac") > 0.0).fill_null(False)
        ).alias("_book_ok"),
        (
            pl.col("_lp_hit").fill_null(False)
            & pl.col("_lp_price").is_not_null()
            & (pl.col("_lp_price") > 0.0).fill_null(False)
            & (pl.col("_lp_price") < 1.0).fill_null(False)
        ).alias("_lp_ok"),
    )

    # Conservative fallback on the last print, through the frozen profile formula.
    prices = joined.get_column("_lp_price").to_list()
    lp_ok = joined.get_column("_lp_ok").to_list()
    fallback = [
        model.profiled_price(
            p,
            is_buy=True,
            slippage_bps=C.CONSERVATIVE_SLIPPAGE_BPS,
            min_abs_slippage=C.CONSERVATIVE_MIN_ABS,
        )
        if ok
        else None
        for p, ok in zip(prices, lp_ok)
    ]
    joined = joined.with_columns(pl.Series("_fallback_a", fallback, dtype=pl.Float64))

    book_ok = pl.col("_book_ok")
    lp_usable = pl.col("_lp_ok")
    out = joined.select(
        [
            pl.col("token_key"),
            pl.col("ts_s"),
            pl.when(book_ok)
            .then(pl.col("_bf_vwap"))
            .when(lp_usable)
            .then(pl.col("_fallback_a"))
            .otherwise(None)
            .cast(pl.Float64)
            .alias("a"),
            pl.when(book_ok & (pl.col("_bf_frac") >= _FULL_FILL))
            .then(pl.lit("book"))
            .when(book_ok)
            .then(pl.lit("book_partial"))
            .when(lp_usable)
            .then(pl.lit("conservative_fallback"))
            .otherwise(pl.lit("unfilled"))
            .alias("exec_source"),
            pl.when(book_ok)
            .then(pl.col("_bf_frac"))
            .when(lp_usable)
            .then(pl.lit(1.0))
            .otherwise(pl.lit(0.0))
            .cast(pl.Float64)
            .alias("fill_frac"),
        ]
    )
    return out


def fee_per_share(a: float | None, rate: float | None) -> float | None:
    """rate * a * (1 - a); None if either is None."""

    if a is None or rate is None:
        return None
    return float(rate) * float(a) * (1.0 - float(a))


def attach_fees(frame: pl.DataFrame, *, league_col: str = "league") -> pl.DataFrame:
    """Add fee_rate (``fee_regime.historical_sports_rate(exec_ts_s, league)``) and fee per share.

    The rate is evaluated once per distinct ``(exec_ts_s, league)``.  A null
    ``exec_ts_s`` gives a null rate and fee.  A league that the fee regime does
    not know follows the all-sports schedule (the regime's own rule).
    """

    exec_ts = frame.get_column("exec_ts_s").to_list()
    leagues = frame.get_column(league_col).to_list()
    a_values = frame.get_column("a").to_list()

    cache: dict[tuple[int | None, str | None], float | None] = {}
    rates: list[float | None] = []
    for ts, league in zip(exec_ts, leagues):
        key = (None if ts is None else int(ts), league)
        if key not in cache:
            cache[key] = None if key[0] is None else fee_regime.historical_sports_rate(key[0], league)
        rates.append(cache[key])

    fees = [fee_per_share(a, r) for a, r in zip(a_values, rates)]
    return frame.with_columns(
        pl.Series("fee_rate", rates, dtype=pl.Float64),
        pl.Series("fee", fees, dtype=pl.Float64),
    )


def build_edge_rows(decisions: pl.DataFrame, *, tokens: pl.DataFrame, matches: pl.DataFrame, book_fills: pl.DataFrame, last_prints_exec: pl.DataFrame, last_prints_15m: pl.DataFrame, last_prints_kickoff: pl.DataFrame, delay_s: int = C.DELAY_PRIMARY_S) -> pl.DataFrame:
    """EDGE_ROW_SCHEMA for decisions [token_key, match_key, ts_s].  The last_prints_* frames are
    LAST_PRINT at ts_s+delay, ts_s+15 min and at kickoff, keyed by the decision's ts_s.
    Unresolved y -> null edge with null_reason 'unresolved' (rows kept and counted).

    ``last_prints_exec`` is keyed by the decision ts_s; it is re-keyed to
    ``exec_ts_s = ts_s + delay_s`` before the ask lookup.

    null_reason priority: 'unresolved' (y null), 'no_prior_print' (ask null),
    'fee_unavailable' (fee null), else null.  Edge columns are null whenever
    their inputs are null; ``m_kickoff``/``edge_kickoff`` are null at or after
    the observed kickoff and when kickoff is unknown.
    """

    _require_unique(tokens, ["token_key"], "tokens")
    _require_unique(matches, ["match_key"], "matches")
    delay = int(delay_s)

    d = decisions.select(["token_key", "match_key", "ts_s"]).with_row_index("_row")
    d = d.with_columns((pl.col("ts_s") + delay).cast(pl.Int64).alias("exec_ts_s"))

    tok = tokens.select(
        [
            "token_key",
            pl.col("y").cast(pl.Float64),
            pl.col("league").alias("_tok_league"),
        ]
    )
    mat = matches.select(
        [
            "match_key",
            pl.col("kickoff_s").cast(pl.Int64),
            pl.col("league").alias("_mat_league"),
        ]
    )
    d = d.join(tok, on="token_key", how="left").join(mat, on="match_key", how="left").sort("_row")
    d = d.with_columns(pl.coalesce(["_tok_league", "_mat_league"]).alias("league"))

    # Ask: book keyed at exec_ts_s; last print re-keyed from decision ts to exec ts.
    lp_exec = last_prints_exec.with_columns((pl.col("ts_s") + delay).cast(pl.Int64).alias("ts_s"))
    asks = executable_ask(
        d.select(["token_key", "ts_s", "exec_ts_s"]),
        book_fills=book_fills,
        last_prints=lp_exec,
    )
    if asks.height != d.height:
        raise AssertionError("executable_ask changed the row count")
    d = d.with_columns(
        asks.get_column("a"),
        asks.get_column("exec_source"),
        asks.get_column("fill_frac"),
    )

    d = attach_fees(d)

    # Last prints at decision ts + 15 min, and at kickoff.
    _require_unique(last_prints_15m, ["token_key", "ts_s"], "last_prints_15m")
    _require_unique(last_prints_kickoff, ["token_key", "ts_s"], "last_prints_kickoff")
    p15 = last_prints_15m.select(["token_key", "ts_s", pl.col("last_price").alias("m_15m")])
    pk = last_prints_kickoff.select(["token_key", "ts_s", pl.col("last_price").alias("_m_kick_raw")])
    d = d.join(p15, on=["token_key", "ts_s"], how="left").join(pk, on=["token_key", "ts_s"], how="left").sort("_row")

    before_kickoff = pl.col("kickoff_s").is_not_null() & (pl.col("ts_s") < pl.col("kickoff_s"))
    d = d.with_columns(
        pl.when(before_kickoff).then(pl.col("_m_kick_raw")).otherwise(None).cast(pl.Float64).alias("m_kickoff")
    )

    ready_a_fee = pl.col("a").is_not_null() & pl.col("fee").is_not_null()
    d = d.with_columns(
        pl.when(pl.col("y").is_not_null() & ready_a_fee)
        .then(pl.col("y") - pl.col("a") - pl.col("fee"))
        .otherwise(None)
        .cast(pl.Float64)
        .alias("edge_settle"),
        pl.when(pl.col("m_15m").is_not_null() & ready_a_fee)
        .then(pl.col("m_15m") - pl.col("a") - pl.col("fee"))
        .otherwise(None)
        .cast(pl.Float64)
        .alias("edge_15m"),
        pl.when(pl.col("m_kickoff").is_not_null() & ready_a_fee)
        .then(pl.col("m_kickoff") - pl.col("a") - pl.col("fee"))
        .otherwise(None)
        .cast(pl.Float64)
        .alias("edge_kickoff"),
        pl.when(pl.col("y").is_null())
        .then(pl.lit("unresolved"))
        .when(pl.col("a").is_null())
        .then(pl.lit("no_prior_print"))
        .when(pl.col("fee").is_null())
        .then(pl.lit("fee_unavailable"))
        .otherwise(pl.lit(None, dtype=pl.Utf8))
        .alias("null_reason"),
        pl.lit(delay, dtype=pl.Int32).alias("delay_s"),
    )
    out = d.select(
        [
            "token_key",
            "match_key",
            "ts_s",
            "delay_s",
            "exec_ts_s",
            "a",
            "exec_source",
            "fill_frac",
            "fee_rate",
            "fee",
            "y",
            "edge_settle",
            "m_15m",
            "edge_15m",
            "m_kickoff",
            "edge_kickoff",
            "null_reason",
        ]
    )
    out = C.conform(out, C.EDGE_ROW_SCHEMA)
    C.check_schema(out, C.EDGE_ROW_SCHEMA)
    return out


def _logistic_irls(x: np.ndarray, y: np.ndarray) -> tuple[float | None, float | None]:
    """Intercept and slope of the logistic regression of ``y`` on ``x`` by IRLS (Newton).

    Returns ``(None, None)`` when there is too little variation, the normal
    equations are singular, or the iteration does not converge (for example
    under perfect separation).
    """

    if x.size < 2 or float(np.ptp(x)) == 0.0:
        return None, None
    design = np.column_stack([np.ones_like(x), x])
    beta = np.zeros(2)
    for _ in range(_IRLS_MAX_ITER):
        eta = design @ beta
        mu = 0.5 * (1.0 + np.tanh(0.5 * eta))  # stable sigmoid
        w = np.maximum(mu * (1.0 - mu), 1e-12)
        z = eta + (y - mu) / w
        xtw = design.T * w
        try:
            new = np.linalg.solve(xtw @ design, xtw @ z)
        except np.linalg.LinAlgError:
            return None, None
        if not np.all(np.isfinite(new)):
            return None, None
        done = float(np.max(np.abs(new - beta))) < _IRLS_TOL
        beta = new
        if done:
            return float(beta[0]), float(beta[1])
    return None, None


def calibration_test(frame: pl.DataFrame, *, price_col: str, y_col: str = 'y', cluster_col: str = 'match_key', bins: int = 10, n_boot: int = C.BOOTSTRAP_N, seed: int = C.SEED) -> dict[str, Any]:
    """Is the price calibrated for y?  {bins: [...], intercept, slope (logistic of y on logit price),
    mean_gap with cluster-bootstrap CI, calibrated: CI of mean_gap contains 0}.

    Rows with a null price, y or cluster are dropped (counts reported).  Prices
    must lie in [0, 1].  Bins are ``bins`` equal-width bins on the price scale;
    empty bins report ``n = 0`` and null means.  The regression uses
    ``logit(clip(price, 1e-4, 1 - 1e-4))``.  The bootstrap resamples clusters
    with replacement with ``numpy.random.default_rng(seed)`` and takes the
    2.5 % and 97.5 % quantiles.  ``calibrated`` is null when there are no rows.
    """

    if bins < 1:
        raise ValueError("bins must be at least 1")
    if n_boot < 1:
        raise ValueError("n_boot must be at least 1")

    sub = frame.select(
        [
            pl.col(price_col).cast(pl.Float64).alias("p"),
            pl.col(y_col).cast(pl.Float64).alias("y"),
            pl.col(cluster_col).cast(pl.Utf8).alias("c"),
        ]
    )
    n_in = sub.height
    sub = sub.filter(pl.col("p").is_not_null() & pl.col("y").is_not_null() & pl.col("c").is_not_null())
    n_dropped = n_in - sub.height

    p = sub.get_column("p").to_numpy().astype(np.float64)
    y = sub.get_column("y").to_numpy().astype(np.float64)
    clusters = sub.get_column("c").to_numpy()
    if p.size and (np.min(p) < 0.0 or np.max(p) > 1.0):
        raise ValueError("calibration prices must lie in [0, 1]")

    n = int(p.size)
    edges = np.linspace(0.0, 1.0, bins + 1)
    bin_index = np.minimum(np.floor(p * bins).astype(np.int64), bins - 1) if n else np.zeros(0, dtype=np.int64)
    counts = np.bincount(bin_index, minlength=bins).astype(np.int64)
    sum_p = np.bincount(bin_index, weights=p, minlength=bins)
    sum_y = np.bincount(bin_index, weights=y, minlength=bins)
    bin_rows = []
    for b in range(bins):
        k = int(counts[b])
        bin_rows.append(
            {
                "lo": float(edges[b]),
                "hi": float(edges[b + 1]),
                "n": k,
                "mean_price": float(sum_p[b] / k) if k else None,
                "mean_y": float(sum_y[b] / k) if k else None,
            }
        )

    if n == 0:
        return {
            "n_rows": 0,
            "n_dropped": n_dropped,
            "n_clusters": 0,
            "bins": bin_rows,
            "intercept": None,
            "slope": None,
            "mean_gap": None,
            "mean_gap_lo": None,
            "mean_gap_hi": None,
            "n_boot": int(n_boot),
            "seed": int(seed),
            "calibrated": None,
        }

    clipped = np.clip(p, _LOGIT_CLIP, 1.0 - _LOGIT_CLIP)
    logit_p = np.log(clipped / (1.0 - clipped))
    intercept, slope = _logistic_irls(logit_p, y)

    gap = y - p
    mean_gap = float(np.mean(gap))

    _, inv = np.unique(clusters, return_inverse=True)
    inv = inv.reshape(-1)
    k_clusters = int(inv.max()) + 1
    gap_sum = np.bincount(inv, weights=gap, minlength=k_clusters)
    cluster_n = np.bincount(inv, minlength=k_clusters).astype(np.float64)

    rng = np.random.default_rng(int(seed))
    boots = np.empty(int(n_boot), dtype=np.float64)
    chunk = max(1, min(int(n_boot), _BOOT_CELLS // max(k_clusters, 1)))
    start = 0
    while start < n_boot:
        m = min(chunk, int(n_boot) - start)
        idx = rng.integers(0, k_clusters, size=(m, k_clusters))
        boots[start : start + m] = gap_sum[idx].sum(axis=1) / cluster_n[idx].sum(axis=1)
        start += m
    lo, hi = np.quantile(boots, [0.025, 0.975])
    lo_f, hi_f = float(lo), float(hi)

    return {
        "n_rows": n,
        "n_dropped": n_dropped,
        "n_clusters": k_clusters,
        "bins": bin_rows,
        "intercept": intercept,
        "slope": slope,
        "mean_gap": mean_gap,
        "mean_gap_lo": lo_f,
        "mean_gap_hi": hi_f,
        "n_boot": int(n_boot),
        "seed": int(seed),
        "calibrated": bool(lo_f <= 0.0 <= hi_f),
    }
