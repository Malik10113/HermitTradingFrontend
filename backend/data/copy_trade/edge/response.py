"""Phase D response policy after a skilled buy (roadmap §5).

Contract (DESIGN_V2 §2): one decision per event, one position per token.  Costs use fresh or
quiet book asks (``book.book_state_expr``; C.FRESH_BOOK_S, quiet-book rule); a fallback-priced row
is flagged by ``exec_source`` and is never priced from a stale book.  Missing data is null, never 0.

Lookups are injected as as-of functions (queries[token_key, ts_s] -> frame) so the module
never reads the sibling repository itself.  Production callers bind ``book.fills_asof`` and
``book.quotes_asof`` with their ``token_map`` and ``max_age_s=C.BOOK_QUIET_MAX_S`` (otherwise the
default 60 s cap nulls every quiet snapshot before it is classified), and ``spine.last_print_asof``
with the spine.  The production binding is ``run_r6.production_bindings``.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable

import polars as pl

from backend.data.copy_trade.edge import book as B
from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge import target

AsOf = Callable[[pl.DataFrame], pl.DataFrame]

_MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
_COST_INPUT = ["event_id", "token_key", "delay_s", "t_s", "league"]
_DECISION_COLS = [
    "event_id", "token_key", "match_key", "is_placebo", "league", "delay_s", "t_s",
    "decision_stat", "theta", "acted", "fill_price", "fee", "cost", "exec_source", "fresh",
]
# Quiet-book rule: a snapshot older than FRESH_BOOK_S prices a decision only while it is the
# live book (book.book_state_expr).  Only these sources are executable; partial and fallback
# fills are never acted.
_EXECUTABLE = ("book", "book_quiet")


def _last_taker_print_before(prints: pl.DataFrame, keys: pl.DataFrame) -> pl.DataFrame:
    """keys [token_key, ts_s] -> last_print_ts_s: the latest taker print on the token strictly
    before ts_s (null: none).  Output rows follow the key order."""

    taker = (
        prints.filter(pl.col("role") == "taker")
        .select("token_key", pl.col("ts_s").cast(pl.Int64).alias("print_ts_s"))
        .sort("print_ts_s")
    )
    left = (
        keys.select("token_key", pl.col("ts_s").cast(pl.Int64))
        .with_row_index("_qi")
        .with_columns((pl.col("ts_s") - 1).alias("_asof"))
        .sort("_asof")
    )
    # both sides are sorted on the as-of key above; polars cannot verify it with `by`
    j = left.join_asof(
        taker, left_on="_asof", right_on="print_ts_s", by="token_key", strategy="backward",
        check_sortedness=False,
    )
    return j.sort("_qi").select("token_key", "ts_s", pl.col("print_ts_s").alias("last_print_ts_s"))


def _require(frame: pl.DataFrame, cols: list[str], name: str) -> None:
    missing = [c for c in cols if c not in frame.columns]
    if missing:
        raise KeyError(f"{name} is missing columns: {missing}")


def _check_unique(frame: pl.DataFrame, keys: list[str], name: str) -> None:
    if frame.select(keys).is_duplicated().any():
        raise ValueError(f"{name} has duplicate keys {keys}")


def cost_at(
    rows: pl.DataFrame,
    *,
    fills_fn: AsOf,
    quotes_fn: AsOf,
    prints_fn: AsOf,
) -> pl.DataFrame:
    """Fresh-or-quiet-book ask walk minus reference price plus fee per row, with exec_source (EXEC_SOURCES_V2).

    ``rows`` carries _COST_INPUT (plus any pass-through columns, e.g. match_key, is_placebo).
    Each unique (token_key, t_s) is queried once through the injected as-of functions.  The book
    state comes from book.book_state_expr (snapshot time = ts_s - book_age_s; last taker print
    strictly before ts_s from prints_fn):
      * fresh  = age <= C.FRESH_BOOK_S;
      * quiet  = older, but no taker print on the token after the snapshot (C.BOOK_QUIET_MAX_S cap);
      * stale / none = not usable: the book is never walked.
    fresh or quiet book -> fill_price = ask walk for C.STAKE_USD, reference = that mid;
      exec_source 'book' (fresh) or 'book_quiet' (quiet) on a full walk, book_partial otherwise.
    not usable -> fill_price = Conservative formula on the last print (conservative_fallback),
      reference = that last print (so cost = slippage + fee); no print -> unfilled, nulls.
    fee = target.fee_per_share at the fill price with the fee regime rate for (t_s, league).
    cost = fill_price - reference + fee, null when any part is missing.
    Output: input columns plus book_age_s, fresh, book_state, mid, ref_price, fill_price,
    fill_frac, fee_rate, fee, cost, exec_source.
    """

    _require(rows, _COST_INPUT, "rows")
    _check_unique(rows, ["event_id", "delay_s"], "rows")
    out_cols = [
        "book_age_s", "fresh", "book_state", "mid", "ref_price", "fill_price", "fill_frac",
        "fee_rate", "fee", "cost", "exec_source",
    ]
    if rows.height == 0:
        return rows.with_columns(
            pl.lit(None, dtype=pl.Float64).alias("book_age_s"),
            pl.lit(None, dtype=pl.Boolean).alias("fresh"),
            pl.lit(None, dtype=pl.Utf8).alias("book_state"),
            *[pl.lit(None, dtype=pl.Float64).alias(c) for c in out_cols[3:10]],
            pl.lit(None, dtype=pl.Utf8).alias("exec_source"),
        )

    r = rows.with_columns(pl.col("t_s").cast(pl.Int64).alias("_ts"))
    keys = r.select(pl.col("token_key"), pl.col("_ts").alias("ts_s")).unique().sort(["token_key", "ts_s"])

    quotes = quotes_fn(keys)
    fills = fills_fn(keys)
    prints = prints_fn(keys)
    _check_unique(quotes, ["token_key", "ts_s"], "quotes_fn result")
    _check_unique(fills, ["token_key", "ts_s"], "fills_fn result")
    _check_unique(prints, ["token_key", "ts_s"], "prints_fn result")

    k = keys.join(
        quotes.select(["token_key", "ts_s", "book_age_s", "mid"]), on=["token_key", "ts_s"], how="left", validate="1:1"
    )
    k = k.join(
        prints.select(["token_key", "ts_s", "last_price", "last_print_ts_s"]),
        on=["token_key", "ts_s"], how="left", validate="1:1",
    )
    k = k.with_columns((pl.col("ts_s") - pl.col("book_age_s")).cast(pl.Float64).alias("book_ts_s"))
    k = k.with_columns(
        B.book_state_expr("ts_s", "book_ts_s", "last_print_ts_s").alias("book_state"),
    )
    k = k.with_columns(
        (pl.col("book_state") == "fresh").fill_null(False).alias("fresh"),
        pl.col("book_state").is_in(["fresh", "quiet"]).fill_null(False).alias("_usable"),
    )
    k = k.join(
        fills.select(["token_key", "ts_s", "vwap_ask", "fill_frac", "book_null_reason"]),
        on=["token_key", "ts_s"], how="left", validate="1:1",
    )
    # An unusable book is not walked: reason 'stale' keeps executable_ask on the fallback path.
    k = k.with_columns(
        pl.when(pl.col("_usable")).then(pl.col("vwap_ask")).otherwise(None).cast(pl.Float64).alias("vwap_ask"),
        pl.when(pl.col("_usable")).then(pl.col("fill_frac")).otherwise(None).cast(pl.Float64).alias("fill_frac"),
        pl.when(pl.col("_usable")).then(pl.col("book_null_reason")).otherwise(pl.lit("stale")).alias("book_null_reason"),
    )

    ex = target.executable_ask(
        k.select(["token_key", "ts_s", pl.col("ts_s").alias("exec_ts_s")]),
        book_fills=k.select(["token_key", "ts_s", "vwap_ask", "fill_frac", "book_null_reason"]),
        last_prints=k.select(["token_key", "ts_s", "last_price"]),
    )
    k = k.join(ex.select(["token_key", "ts_s", "a", "exec_source", "fill_frac"]).rename({"fill_frac": "_ff"}),
               on=["token_key", "ts_s"], how="left", validate="1:1")
    k = k.with_columns(
        pl.col("a").cast(pl.Float64).alias("fill_price"),
        pl.col("_ff").cast(pl.Float64).alias("fill_frac_exec"),
        pl.when(pl.col("_usable")).then(pl.col("mid")).otherwise(pl.col("last_price")).cast(pl.Float64).alias("ref_price"),
        # A full walk of a quiet snapshot is flagged as such; it is never reported as a fresh book.
        pl.when((pl.col("book_state") == "quiet") & (pl.col("exec_source") == "book"))
        .then(pl.lit("book_quiet"))
        .otherwise(pl.col("exec_source"))
        .alias("exec_source"),
    )
    k = k.select(
        "token_key", "ts_s", "book_age_s", "fresh", "book_state", "mid", "ref_price", "fill_price",
        pl.col("fill_frac_exec").alias("fill_frac"), "exec_source",
    )

    lvl = r.join(k, left_on=["token_key", "_ts"], right_on=["token_key", "ts_s"], how="left", validate="m:1")
    lvl = target.attach_fees(lvl.with_columns(pl.col("_ts").alias("exec_ts_s"), pl.col("fill_price").alias("a")))
    lvl = lvl.with_columns(
        pl.when(pl.col("fill_price").is_not_null() & pl.col("ref_price").is_not_null() & pl.col("fee").is_not_null())
        .then(pl.col("fill_price") - pl.col("ref_price") + pl.col("fee"))
        .otherwise(None)
        .cast(pl.Float64)
        .alias("cost"),
        pl.col("fee_rate").cast(pl.Float64),
        pl.col("fresh").fill_null(False),
        pl.col("exec_source").fill_null("unfilled"),
    )
    keep = [c for c in rows.columns]
    return lvl.select(keep + out_cols)


def calibrate_theta(placebo_stats: pl.Series, *, q: float = C.RESPONSE_THETA_QUANTILE) -> float:
    """Threshold theta = q-quantile of the placebo decision statistic (placebo null)."""

    if not (0.0 <= q <= 1.0):
        raise ValueError(f"q must be in [0, 1]: {q!r}")
    values = [float(v) for v in placebo_stats.drop_nulls().to_list() if math.isfinite(float(v))]
    if not values:
        raise ValueError("no non-null placebo decision statistics to calibrate theta")
    values.sort()
    n = len(values)
    pos = q * (n - 1)
    lo = int(math.floor(pos))
    hi = min(lo + 1, n - 1)
    frac = pos - lo
    return float(values[lo] + (values[hi] - values[lo]) * frac)


def decide(pred: pl.DataFrame, costs: pl.DataFrame, theta: float) -> pl.DataFrame:
    """One decision per event, one position per token.

    decision_stat(event, x) = pred_gap_mean(event, x) - cost(event, x).  Per event the chosen
    delay is the earliest one with the maximal non-null stat.  acted = stat > theta and the
    chosen row is executable (exec_source in _EXECUTABLE: a fresh or quiet full walk).  Among
    acted events of one token only the first by (t_s, event_id)
    acts; the rest carry acted = False.  Events without any usable stat get null decision
    fields and acted = False.  ``costs`` must carry _DECISION_COLS inputs (see cost_at).
    """

    _require(pred, ["event_id", "delay_label", "pred_gap_mean"], "pred")
    _require(costs, ["event_id", "delay_s", "token_key", "match_key", "is_placebo", "league",
                     "t_s", "fill_price", "fee", "cost", "exec_source", "fresh"], "costs")
    theta = float(theta)
    if not math.isfinite(theta):
        raise ValueError(f"theta must be finite: {theta!r}")
    _check_unique(costs, ["event_id", "delay_s"], "costs")
    p = pred.select(
        pl.col("event_id"),
        pl.col("delay_label").cast(pl.Int64).alias("delay_s"),
        pl.col("pred_gap_mean").cast(pl.Float64),
    )
    _check_unique(p, ["event_id", "delay_s"], "pred")

    cand = costs.join(p, on=["event_id", "delay_s"], how="left", validate="1:1")
    cand = cand.with_columns(
        pl.when(pl.col("pred_gap_mean").is_not_null() & pl.col("cost").is_not_null())
        .then(pl.col("pred_gap_mean") - pl.col("cost"))
        .otherwise(None)
        .cast(pl.Float64)
        .alias("_stat"),
        pl.col("fresh").fill_null(False).alias("_fresh"),
    )
    cand = cand.sort(["event_id", "_stat", "delay_s"], descending=[False, True, False], nulls_last=True)
    chosen = cand.group_by("event_id", maintain_order=True).first()
    chosen = chosen.with_columns(pl.col("_stat").is_not_null().alias("_has"))

    dec = chosen.with_columns(
        pl.when(pl.col("_has")).then(pl.col("delay_s")).otherwise(None).cast(pl.Int64).alias("delay_s"),
        pl.when(pl.col("_has")).then(pl.col("t_s")).otherwise(None).cast(pl.Int64).alias("t_s"),
        pl.when(pl.col("_has")).then(pl.col("_stat")).otherwise(None).cast(pl.Float64).alias("decision_stat"),
        pl.when(pl.col("_has")).then(pl.col("fill_price")).otherwise(None).cast(pl.Float64).alias("fill_price"),
        pl.when(pl.col("_has")).then(pl.col("fee")).otherwise(None).cast(pl.Float64).alias("fee"),
        pl.when(pl.col("_has")).then(pl.col("cost")).otherwise(None).cast(pl.Float64).alias("cost"),
        pl.when(pl.col("_has")).then(pl.col("exec_source")).otherwise(None).cast(pl.Utf8).alias("exec_source"),
        pl.when(pl.col("_has")).then(pl.col("_fresh")).otherwise(None).cast(pl.Boolean).alias("fresh"),
        pl.lit(theta).cast(pl.Float64).alias("theta"),
    )
    eligible = dec.filter(
        pl.col("_has")
        & (pl.col("decision_stat") > theta).fill_null(False)
        & pl.col("exec_source").is_in(list(_EXECUTABLE)).fill_null(False)
    )
    winners = (
        eligible.sort(["token_key", "t_s", "event_id"])
        .unique(subset=["token_key"], keep="first", maintain_order=True)
        .get_column("event_id")
    )
    dec = dec.with_columns(pl.col("event_id").is_in(winners.to_list()).alias("acted"))
    return dec.select(_DECISION_COLS).sort("event_id")


def _maker_touch_leg(d: pl.DataFrame, prints: pl.DataFrame, fold: str) -> pl.DataFrame:
    """v2 maker_bid under the touch rule (queue_fn None): filled iff a taker SELL at price <= entry
    occurs in (t_s, t_s + MAKER_WAIT_S]; realised = y - entry (no fee); fill_frac 1.0 or 0.0."""

    pr = prints.filter((pl.col("role") == "taker") & (pl.col("side") == "SELL")).select(
        pl.col("token_key"), pl.col("ts_s").cast(pl.Int64).alias("p_ts"), pl.col("price").cast(pl.Float64).alias("p_px")
    )
    mk = d.select("event_id", "token_key", "t_s", "entry_price").with_columns(
        pl.col("entry_price").cast(pl.Float64)
    )
    hits = (
        mk.join(pr, on="token_key", how="inner")
        .filter(
            (pl.col("p_ts") > pl.col("t_s"))
            & (pl.col("p_ts") <= pl.col("t_s") + C.MAKER_WAIT_S)
            & (pl.col("p_px") <= pl.col("entry_price"))
        )
        .select("event_id")
        .unique()
        .with_columns(pl.lit(True).alias("_maker_filled"))
    )
    maker = d.join(hits, on="event_id", how="left").with_columns(pl.col("_maker_filled").fill_null(False))
    maker_leg = maker.with_columns(
        pl.col("_maker_filled").alias("filled"),
        pl.col("entry_price").alias("fill_price"),
        pl.lit(0.0).alias("fee"),
        pl.lit(None, dtype=pl.Float64).alias("cost"),
        pl.lit(None, dtype=pl.Utf8).alias("exec_source"),
        pl.lit(None, dtype=pl.Boolean).alias("fresh"),
        pl.lit(None, dtype=pl.Int64).alias("delay_s"),
        pl.lit(True).alias("acted"),
        pl.lit(None, dtype=pl.Float64).alias("exit_price"),
        pl.when(pl.col("_maker_filled") & pl.col("y").is_not_null())
        .then(pl.col("y") - pl.col("entry_price"))
        .otherwise(None)
        .cast(pl.Float64)
        .alias("realised_edge"),
    )
    maker_leg = maker_leg.with_columns(pl.lit("maker_bid").alias("action"), pl.lit(fold).alias("fold"))
    return maker_leg.with_columns(
        pl.when(pl.col("_maker_filled")).then(1.0).otherwise(0.0).cast(pl.Float64).alias("fill_frac")
    ).select(_RESPONSE_FRAME_COLS)


def _maker_queue_leg(d: pl.DataFrame, prints: pl.DataFrame, queue_fn: AsOf, fold: str) -> pl.DataFrame:
    """v3 maker_bid under the queue rule (contracts.py "Edge v3", MAKER_EXEC_SOURCES).

    One query per event: qrow = row of ``d``, ts_s = t_s, price = entry_price.  An event with null
    t_s or entry_price is not queried and gets maker_no_book.  queue_fn must answer every queried
    qrow exactly once (C.MAKER_BOOK_SCHEMA); a missing or extra qrow raises ValueError.
    Classification, in order: best_ask not null and entry >= best_ask - 1e-9 -> maker_marketable;
    queue_ahead_shares null -> maker_no_book (book_ts_ms is diagnostics only).  Both are excluded:
    filled False, fill_frac and realised null.
    Otherwise, over taker SELL prints in (t_s, t_s + MAKER_WAIT_S]: any print strictly below entry
    sweeps the level (fill_frac 1); else V = shares at exactly entry and fill_frac =
    clip((V - Q) / S, 0, 1), Q = queue_ahead_shares, S = STAKE_USD / entry.  filled = fill_frac > 0;
    realised = y - entry per share when filled and y is known; fee 0.0.
    """

    if "shares" not in prints.columns:
        raise ValueError("prints is missing column 'shares', required by maker queue mode (SPINE shares)")
    tol = 1e-9
    d_idx = d.with_row_index("qrow").with_columns(pl.col("qrow").cast(pl.Int64))
    base = d_idx.select(
        "qrow",
        "event_id",
        "token_key",
        pl.col("y").cast(pl.Float64),
        pl.col("entry_price").cast(pl.Float64).alias("price"),
        pl.col("t_s").cast(pl.Int64).alias("ts_s"),
    )
    keyed = base.filter(pl.col("ts_s").is_not_null() & pl.col("price").is_not_null())
    book = pl.DataFrame(schema={"qrow": pl.Int64, "best_ask": pl.Float64, "_q": pl.Float64})
    if keyed.height > 0:
        queries = keyed.select("qrow", "token_key", "ts_s", "price")
        answers = queue_fn(queries)
        _require(answers, list(C.MAKER_BOOK_SCHEMA), "queue_fn result")
        _check_unique(answers, ["qrow"], "queue_fn result")
        want = set(queries.get_column("qrow").to_list())
        got = set(answers.get_column("qrow").to_list())
        if want != got:
            raise ValueError(
                f"queue_fn result qrow mismatch: {len(want - got)} queried missing, {len(got - want)} extra"
            )
        book = answers.select(
            pl.col("qrow").cast(pl.Int64),
            pl.col("best_ask").cast(pl.Float64),
            pl.col("queue_ahead_shares").cast(pl.Float64).alias("_q"),
        )

    pr = prints.filter((pl.col("role") == "taker") & (pl.col("side") == "SELL")).select(
        "token_key",
        pl.col("ts_s").cast(pl.Int64).alias("p_ts"),
        pl.col("price").cast(pl.Float64).alias("p_px"),
        pl.col("shares").cast(pl.Float64).alias("p_sh"),
    )
    win = keyed.select("qrow", "token_key", "ts_s", "price").join(pr, on="token_key", how="inner").filter(
        (pl.col("p_ts") > pl.col("ts_s")) & (pl.col("p_ts") <= pl.col("ts_s") + C.MAKER_WAIT_S)
    )
    agg = win.group_by("qrow").agg(
        (pl.col("p_px") < pl.col("price") - tol).any().alias("_sweep"),
        pl.when((pl.col("p_px") - pl.col("price")).abs() <= tol)
        .then(pl.col("p_sh"))
        .otherwise(0.0)
        .sum()
        .alias("_v"),
    )

    q = base.join(book, on="qrow", how="left", validate="1:1").join(agg, on="qrow", how="left", validate="1:1")
    # Classification order (owner steer 2026-12-16): marketable first on a non-null best ask, then
    # no snapshot = queue_ahead_shares null.  book_ts_ms is diagnostics only and never classifies.
    q = q.with_columns(
        pl.col("_q").is_null().alias("_nobook"),
        (pl.col("best_ask").is_not_null() & (pl.col("price") >= pl.col("best_ask") - tol)).fill_null(False).alias("_mkt"),
        pl.col("_sweep").fill_null(False),
        pl.col("_v").fill_null(0.0),
    )
    q = q.with_columns(
        pl.when(pl.col("_sweep"))
        .then(pl.lit(1.0))
        .otherwise(((pl.col("_v") - pl.col("_q")) / (C.STAKE_USD / pl.col("price"))).clip(0.0, 1.0))
        .cast(pl.Float64)
        .alias("_frac_raw"),
    )
    q = q.with_columns(
        pl.when(pl.col("_mkt")).then(pl.lit("maker_marketable"))
        .when(pl.col("_nobook")).then(pl.lit("maker_no_book"))
        .when(pl.col("_frac_raw") >= 1.0).then(pl.lit("maker_queue_full"))
        .when(pl.col("_frac_raw") > 0.0).then(pl.lit("maker_queue_partial"))
        .otherwise(pl.lit("maker_queue_unfilled"))
        .cast(pl.Utf8)
        .alias("_mq_src"),
        pl.when(pl.col("_nobook") | pl.col("_mkt"))
        .then(pl.lit(None, dtype=pl.Float64))
        .otherwise(pl.col("_frac_raw"))
        .cast(pl.Float64)
        .alias("_mq_frac"),
    )
    q = q.with_columns((pl.col("_mq_frac") > 0.0).fill_null(False).alias("_mq_filled"))
    q = q.with_columns(
        pl.when(pl.col("_mq_filled") & pl.col("y").is_not_null())
        .then(pl.col("y") - pl.col("price"))
        .otherwise(None)
        .cast(pl.Float64)
        .alias("_mq_realised"),
    )
    res = q.select("qrow", "_mq_src", "_mq_frac", "_mq_filled", "_mq_realised")

    leg = d_idx.join(res, on="qrow", how="left", validate="1:1")
    leg = leg.with_columns(
        pl.lit("maker_bid").alias("action"),
        pl.lit(fold).alias("fold"),
        pl.col("_mq_filled").fill_null(False).alias("filled"),
        pl.col("_mq_src").alias("exec_source"),
        pl.col("_mq_frac").alias("fill_frac"),
        pl.col("_mq_realised").alias("realised_edge"),
        pl.col("entry_price").cast(pl.Float64).alias("fill_price"),
        pl.lit(0.0).alias("fee"),
        pl.lit(None, dtype=pl.Float64).alias("cost"),
        pl.lit(None, dtype=pl.Boolean).alias("fresh"),
        pl.lit(None, dtype=pl.Int64).alias("delay_s"),
        pl.lit(True).alias("acted"),
        pl.lit(None, dtype=pl.Float64).alias("exit_price"),
    )
    return leg.select(_RESPONSE_FRAME_COLS)


def simulate_actions(
    decisions: pl.DataFrame,
    month: str,
    *,
    events: pl.DataFrame,
    prints: pl.DataFrame,
    quotes_fn: AsOf,
    fold: str = "",
    queue_fn: AsOf | None = None,
) -> pl.DataFrame:
    """RESPONSE_SCHEMA rows for each action in C.RESPONSE_ACTIONS over the month.

    * acted event -> ``take_hold`` (realised = y - fill_price - fee) and ``take_exit`` (sell at the
      best bid at t_s + C.RESPONSE_EXIT_S from a fresh book (exec_source 'book') or a quiet book
      (exec_source 'book_quiet', fresh False); realised = bid - fill_price - fee_total, where
      fee_total = entry fee + sell fee; no usable bid -> exit_price null, exec_source
      'conservative_fallback', filled False, realised null).
    * every event -> ``maker_bid``: resting bid at the trader's entry price for C.MAKER_WAIT_S;
      filled iff a taker SELL print on the token at price <= entry occurs in (t_s, t_s+MAKER_WAIT_S];
      realised = y - entry (no fee) if filled.  fill_price holds the bid price, fee 0.0.
      With ``queue_fn`` (v3) the maker leg follows the queue rule instead (fill_frac in (0, 1],
      exec_source from C.MAKER_EXEC_SOURCES; see _maker_queue_leg); ``prints`` then needs ``shares``.
    * not acted -> ``none`` with realised null.
    ``events`` carries event_id, y, entry_price (and month when several months are passed).
    ``prints`` carries SPINE columns (token_key, ts_s, role, side, price).
    """

    if not _MONTH_RE.match(month):
        raise ValueError(f"month must be YYYY-MM: {month!r}")
    _require(decisions, _DECISION_COLS, "decisions")
    _require(events, ["event_id", "y", "entry_price"], "events")
    _require(prints, ["token_key", "ts_s", "role", "side", "price"], "prints")
    _check_unique(decisions, ["event_id"], "decisions")
    ev = events
    if "month" in ev.columns:
        ev = ev.filter(pl.col("month") == month)
    _check_unique(ev, ["event_id"], "events")
    ev = ev.select(
        "event_id", pl.col("y").cast(pl.Float64), pl.col("entry_price").cast(pl.Float64)
    )
    d = decisions.join(ev, on="event_id", how="left", validate="1:1")
    d = d.with_columns(pl.col("delay_s").cast(pl.Int64), pl.col("t_s").cast(pl.Int64))

    # Exit leg: best bid at t_s + RESPONSE_EXIT_S from a fresh or quiet book, acted events only.
    # The book state uses the same rule as cost_at (snapshot age, last taker print before the exit).
    acted = d.filter(pl.col("acted"))
    exit_ts = acted.select(
        pl.col("event_id"), pl.col("token_key"), (pl.col("t_s") + C.RESPONSE_EXIT_S).alias("ts_s"), pl.col("league")
    )
    if exit_ts.height > 0:
        q = exit_ts.select("token_key", "ts_s").unique().sort(["token_key", "ts_s"])
        qb = quotes_fn(q)
        _check_unique(qb, ["token_key", "ts_s"], "quotes_fn result")
        qb = qb.select("token_key", "ts_s", "book_age_s", "book_null_reason",
                       pl.col("best_bid").cast(pl.Float64).alias("_bid"))
        qb = qb.join(_last_taker_print_before(prints, q), on=["token_key", "ts_s"], how="left", validate="1:1")
        qb = qb.with_columns((pl.col("ts_s") - pl.col("book_age_s")).cast(pl.Float64).alias("book_ts_s"))
        qb = qb.with_columns(B.book_state_expr("ts_s", "book_ts_s", "last_print_ts_s").alias("_state"))
        qb = qb.with_columns(
            (pl.col("_state").is_in(["fresh", "quiet"]) & pl.col("_bid").is_not_null()
             & pl.col("book_null_reason").is_null()).fill_null(False).alias("_usable"),
        ).with_columns(
            pl.when(pl.col("_usable") & (pl.col("_state") == "fresh")).then(pl.lit("book"))
            .when(pl.col("_usable")).then(pl.lit("book_quiet"))
            .otherwise(None).cast(pl.Utf8).alias("_exec"),
        )
        ex = exit_ts.join(qb.select("token_key", "ts_s", "_usable", "_exec", "_bid"),
                          on=["token_key", "ts_s"], how="left", validate="m:1")
        ex = ex.with_columns(
            pl.col("_usable").fill_null(False),
            pl.when(pl.col("_usable")).then(pl.col("_bid")).otherwise(None).cast(pl.Float64).alias("exit_price"),
        )
        fee_frame = target.attach_fees(
            ex.select(
                "event_id",
                pl.col("ts_s").alias("exec_ts_s"),
                "league",
                pl.col("exit_price").alias("a"),
            )
        ).select("event_id", pl.col("fee").alias("sell_fee"))
        ex = ex.join(fee_frame, on="event_id", how="left", validate="1:1").select(
            "event_id", "exit_price", "_exec", "sell_fee"
        )
        acted = acted.join(ex, on="event_id", how="left", validate="1:1")
    else:
        acted = acted.with_columns(
            pl.lit(None, dtype=pl.Float64).alias("exit_price"),
            pl.lit(None, dtype=pl.Utf8).alias("_exec"),
            pl.lit(None, dtype=pl.Float64).alias("sell_fee"),
        )

    # Maker leg: v2 touch rule when queue_fn is None; v3 queue rule otherwise (contracts MAKER_EXEC_SOURCES).
    if queue_fn is not None:
        maker_out = _maker_queue_leg(d, prints, queue_fn, fold)
    else:
        maker_out = _maker_touch_leg(d, prints, fold)

    def _common(frame: pl.DataFrame, action: str) -> pl.DataFrame:
        return frame.with_columns(
            pl.lit(action).alias("action"),
            pl.lit(fold).alias("fold"),
        )

    hold = acted.with_columns(
        pl.col("fill_price").is_not_null().alias("filled"),
        pl.lit(None, dtype=pl.Float64).alias("exit_price"),
        pl.when(pl.col("y").is_not_null() & pl.col("fill_price").is_not_null() & pl.col("fee").is_not_null())
        .then(pl.col("y") - pl.col("fill_price") - pl.col("fee"))
        .otherwise(None)
        .cast(pl.Float64)
        .alias("realised_edge"),
    )
    hold = _common(hold, "take_hold")

    exit_leg = acted.with_columns(
        pl.col("exit_price").cast(pl.Float64),
        (pl.col("_exec") == "book").fill_null(False).alias("fresh"),
        pl.col("_exec").fill_null("conservative_fallback").alias("exec_source"),
        (pl.col("fill_price").is_not_null() & pl.col("exit_price").is_not_null()).alias("filled"),
    ).with_columns(
        pl.when(pl.col("fee").is_not_null() & pl.col("sell_fee").is_not_null())
        .then(pl.col("fee") + pl.col("sell_fee"))
        .otherwise(None)
        .cast(pl.Float64)
        .alias("fee"),
    ).with_columns(
        pl.when(pl.col("filled") & pl.col("fee").is_not_null())
        .then(pl.col("exit_price") - pl.col("fill_price") - pl.col("fee"))
        .otherwise(None)
        .cast(pl.Float64)
        .alias("realised_edge"),
    )
    exit_leg = _common(exit_leg, "take_exit")

    none_leg = d.filter(~pl.col("acted")).with_columns(
        pl.lit(False).alias("filled"),
        pl.lit(None, dtype=pl.Float64).alias("exit_price"),
        pl.lit(None, dtype=pl.Float64).alias("realised_edge"),
    )
    none_leg = _common(none_leg, "none")

    out = pl.concat(
        [
            x.with_columns(pl.lit(None, dtype=pl.Float64).alias("fill_frac")).select(_RESPONSE_FRAME_COLS)
            for x in (hold, exit_leg, none_leg)
        ]
        + [maker_out],
        how="vertical_relaxed",
    )
    out = out.sort(["event_id", "action", "delay_s"], nulls_last=True)
    return C.conform(out, C.RESPONSE_SCHEMA)


_RESPONSE_FRAME_COLS = [
    "event_id", "token_key", "match_key", "fold", "is_placebo", "action", "delay_s",
    "decision_stat", "theta", "acted", "fill_price", "fee", "cost", "exec_source", "fresh",
    "filled", "exit_price", "realised_edge", "fill_frac",
]
