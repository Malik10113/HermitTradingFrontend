"""Fixed-instant snapshots per match (roadmap §7.2, Phase F supporting work).

Contract (DESIGN_V2 §2): instants are ``C.FIXED_INSTANTS``; rows are ``FIXED_INSTANT_SCHEMA``.

Rules
-----
* One row per (token of a resolved moneyline market, instant).  Instants are
  ``ko_minus_1h`` (kickoff - 1 h), ``kickoff``, ``ko_plus_15m`` (kickoff + 15 min)
  and ``half_time``.
* A missing kickoff yields every instant as null with ``null_reason='no_lifecycle'``.
  A missing half-time wallclock yields ``half_time`` as null with the same reason.
  Nothing is ever estimated from a nominal duration.
* The decision is taken at the instant; the execution is at ``t + C.DELAY_PRIMARY_S``
  (the same convention as ``target.build_edge_rows``).
* Book state at the execution instant follows ``book.book_state_expr`` (owner 2026-12-15,
  quiet-book rule).  ``fresh`` (age ``<= C.FRESH_BOOK_S``) gives ``exec_source='book'``;
  ``quiet`` (older, but no taker print on the token after the snapshot, age
  ``<= C.BOOK_QUIET_MAX_S``) gives ``exec_source='book_quiet'``.  ``stale`` and ``none`` do not
  price the decision: the ask falls back to the Conservative price on the last print
  (``conservative_fallback``) through ``target.executable_ask``.  Fallback rows are emitted and
  flagged, never dropped.  ``book_partial`` (a fresh or quiet book that fills < 1 of the stake)
  keeps its own label and is not an executable verdict row.
* ``edge_settle = y - ask - fee`` (``target.py`` definition; fee from
  ``target.attach_fees``).  Missing inputs give a null edge, never 0.

Universe
--------
Tokens are those in the tape (at least one fill in the window ``[previous month, month]``)
whose match belongs to ``month`` and whose token is resolved.  The previous month is
loaded so that a last print just before an early-month instant is visible.
"""

from __future__ import annotations

import re
from typing import Callable

import polars as pl

from backend.data.copy_trade.edge import book, spine, target
from backend.data.copy_trade.edge import contracts as C

BUILDER_VERSION = "edge.fixed_instant.v1"

# Offsets from kickoff in seconds (roadmap §7.2).  half_time has no offset: it is a wallclock.
_KICKOFF_OFFSET_S: dict[str, int] = {"ko_minus_1h": -3600, "kickoff": 0, "ko_plus_15m": 900}
_MONTH_RE = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")

BookFn = Callable[[pl.DataFrame], pl.DataFrame]


def instants_for_match(kickoff_s: int | None, half_time_s: int | None) -> dict[str, int | None]:
    """Map each name in C.FIXED_INSTANTS to a UTC epoch second, or None when its anchor is unknown."""

    out: dict[str, int | None] = {}
    for name in C.FIXED_INSTANTS:
        if kickoff_s is None:
            # No observed kickoff: every instant is unknown, half_time included.
            out[name] = None
        elif name == "half_time":
            out[name] = None if half_time_s is None else int(half_time_s)
        else:
            out[name] = int(kickoff_s) + _KICKOFF_OFFSET_S[name]
    return out


def _prev_month(month: str) -> str:
    match = _MONTH_RE.match(month)
    if match is None:
        raise ValueError(f"month must be 'YYYY-MM': {month!r}")
    year, mon = int(match.group(1)), int(match.group(2))
    return f"{year - 1}-12" if mon == 1 else f"{year}-{mon - 1:02d}"


def _default_spine_window(month: str) -> pl.DataFrame:
    return spine.load_spine(months=[_prev_month(month), month])


def _raw_quotes_fn(tokens: pl.DataFrame) -> BookFn:
    """Mid at the as-of snapshot with no age cap.

    ``book.quotes_asof`` nulls every snapshot older than ``BOOK_STALENESS_S``, which would hide
    the quiet-book snapshots this module must price.  The quiet/stale decision is taken here
    (``_book_state_frame``), so the reader only reports the snapshot and its age.
    """

    token_map = book.map_tokens(tokens)

    def quotes(queries: pl.DataFrame) -> pl.DataFrame:
        rows: list[dict[str, object]] = []
        for rec in book._resolve(queries, token_map=token_map, books_dir=None, strict=False):
            row: dict[str, object] = {
                "token_key": rec["token_key"],
                "ts_s": rec["ts_s"],
                "book_age_s": None,
                "mid": None,
                "book_null_reason": rec["reason"],
            }
            if rec["reason"] is None:
                row["book_age_s"] = book._age_s(rec)
                bids = book._bids_best_first(rec["bids"])
                asks = book._asks_best_first(rec["asks"])
                if not bids or not asks:
                    row["book_null_reason"] = "empty_side"
                else:
                    row["mid"] = (bids[0][0] + asks[0][0]) / 2.0
            rows.append(row)
        return pl.DataFrame(rows, schema=_RAW_QUOTE_SCHEMA)

    return quotes


def _raw_fills_fn(tokens: pl.DataFrame) -> BookFn:
    """Ask-walk fill at the as-of snapshot with no age cap (see ``_raw_quotes_fn``)."""

    token_map = book.map_tokens(tokens)

    def fills(queries: pl.DataFrame) -> pl.DataFrame:
        rows: list[dict[str, object]] = []
        for rec in book._resolve(queries, token_map=token_map, books_dir=None, strict=False):
            row: dict[str, object] = {
                "token_key": rec["token_key"],
                "ts_s": rec["ts_s"],
                "vwap_ask": None,
                "fill_frac": None,
                "book_age_s": None,
                "book_null_reason": rec["reason"],
            }
            if rec["reason"] is None:
                row["book_age_s"] = book._age_s(rec)
                asks = book._asks_best_first(rec["asks"])
                if not asks:
                    row["book_null_reason"] = "empty_side"
                else:
                    walk = book.walk_asks(asks, C.STAKE_USD)
                    row["vwap_ask"] = walk["vwap"]
                    row["fill_frac"] = walk["filled_usd"] / C.STAKE_USD
            rows.append(row)
        return pl.DataFrame(rows, schema=_RAW_FILL_SCHEMA)

    return fills


_RAW_QUOTE_SCHEMA: dict[str, pl.DataType] = {
    "token_key": pl.Utf8,
    "ts_s": pl.Int64,
    "book_age_s": pl.Float64,
    "mid": pl.Float64,
    "book_null_reason": pl.Utf8,
}
_RAW_FILL_SCHEMA: dict[str, pl.DataType] = {
    "token_key": pl.Utf8,
    "ts_s": pl.Int64,
    "vwap_ask": pl.Float64,
    "fill_frac": pl.Float64,
    "book_age_s": pl.Float64,
    "book_null_reason": pl.Utf8,
}


def _half_time_frame(half_time: pl.DataFrame | None, match_keys: list[str]) -> pl.DataFrame:
    """[match_key, half_time_s] for every match.  No half-time source -> all null."""

    if half_time is None:
        return pl.DataFrame(
            {"match_key": match_keys, "half_time_s": [None] * len(match_keys)},
            schema={"match_key": pl.Utf8, "half_time_s": pl.Int64},
        )
    C.check_schema(half_time.select(["match_key", "half_time_s"]), {"match_key": pl.Utf8, "half_time_s": pl.Int64})
    return half_time.select(["match_key", "half_time_s"])


def _book_state_frame(fills: pl.DataFrame, last_prints: pl.DataFrame) -> pl.DataFrame:
    """[token_key, ts_s, book_age_s, book_ts_s, last_print_ts_s, book_state] per query.

    ``ts_s`` is the execution instant.  ``book_ts_s = ts_s - book_age_s`` (null without a
    snapshot).  ``book_state`` is ``book.book_state_expr``: fresh / quiet / stale / none.
    """

    base = fills.select(["token_key", "ts_s", "book_age_s"]).join(
        last_prints.select(["token_key", "ts_s", "last_print_ts_s"]), on=["token_key", "ts_s"], how="left"
    )
    return base.with_columns(
        pl.when(pl.col("book_age_s").is_null())
        .then(pl.lit(None, dtype=pl.Float64))
        .otherwise(pl.col("ts_s").cast(pl.Float64) - pl.col("book_age_s"))
        .alias("book_ts_s"),
    ).with_columns(
        book.book_state_expr(ts_col="ts_s", book_ts_col="book_ts_s", last_print_col="last_print_ts_s").alias(
            "book_state"
        )
    )


def _apply_book_state(fills: pl.DataFrame, state: pl.DataFrame) -> pl.DataFrame:
    """Null the walk of every snapshot that is not usable (only fresh and quiet price a decision).

    A ``stale`` snapshot is reported as ``book_null_reason='stale'``; ``none`` keeps the reader's
    reason.  The raw ``book_age_s`` is left untouched for reporting.
    """

    usable = pl.col("book_state").is_in(["fresh", "quiet"])
    joined = fills.join(state.select(["token_key", "ts_s", "book_state"]), on=["token_key", "ts_s"], how="left")
    return joined.with_columns(
        pl.when(usable).then(pl.col("vwap_ask")).otherwise(pl.lit(None, dtype=pl.Float64)).alias("vwap_ask"),
        pl.when(usable).then(pl.col("fill_frac")).otherwise(pl.lit(None, dtype=pl.Float64)).alias("fill_frac"),
        pl.when(pl.col("book_state") == "stale")
        .then(pl.lit("stale"))
        .otherwise(pl.col("book_null_reason"))
        .alias("book_null_reason"),
    ).select(["token_key", "ts_s", "vwap_ask", "fill_frac", "book_null_reason"])


def build_fixed_instant_month(
    month: str,
    *,
    spine_frame: pl.DataFrame | None = None,
    matches: pl.DataFrame | None = None,
    tokens: pl.DataFrame | None = None,
    half_time: pl.DataFrame | None = None,
    book_quotes: BookFn | None = None,
    book_fills: BookFn | None = None,
) -> pl.DataFrame:
    """FIXED_INSTANT_SCHEMA rows for every resolved token of every match of ``month``.

    Keyword-only arguments inject inputs (defaults read the real spine, lifecycle and book
    store).  ``spine_frame`` is a SPINE_SCHEMA frame for ``[previous month, month]``;
    ``matches`` and ``tokens`` are built from it when omitted; ``half_time`` is an optional
    [match_key, half_time_s] frame (none exists in the current inputs, so the default is null).
    ``book_quotes`` / ``book_fills`` map a [token_key, ts_s] query to BOOK_QUOTE / BOOK_FILL
    rows; they default to ``book.quotes_asof`` / ``book.fills_asof`` on the real book store.
    """

    _prev_month(month)  # validates the format
    spine_w = _default_spine_window(month) if spine_frame is None else spine_frame
    C.check_schema(spine_w, C.SPINE_SCHEMA)
    if tokens is None:
        tokens = spine.build_tokens(spine_w)
    if matches is None:
        matches = spine.build_matches(spine_w, spine.load_lifecycle_frame())

    mat = matches.filter(pl.col("month") == month).select(["match_key", "league", "kickoff_s"])
    tok = tokens.filter(pl.col("resolved") & pl.col("match_key").is_in(mat["match_key"].to_list()))
    tok = tok.select(["token_key", "match_key", "league", "y"]).sort("token_key")
    if tok.height == 0:
        return C.empty_frame(C.FIXED_INSTANT_SCHEMA)

    # One instant row per match x instant.
    ht = _half_time_frame(half_time, mat["match_key"].to_list())
    inst_rows: list[dict[str, object]] = []
    for row in mat.join(ht, on="match_key", how="left").sort("match_key").iter_rows(named=True):
        instants = instants_for_match(row["kickoff_s"], row["half_time_s"])
        for idx, name in enumerate(C.FIXED_INSTANTS):
            inst_rows.append(
                {"match_key": row["match_key"], "instant": name, "instant_idx": idx, "t_s": instants[name]}
            )
    inst = pl.DataFrame(
        inst_rows,
        schema={"match_key": pl.Utf8, "instant": pl.Utf8, "instant_idx": pl.Int32, "t_s": pl.Int64},
    )
    grid = (
        tok.join(mat.select(["match_key", pl.col("league").alias("_m_league")]), on="match_key", how="left")
        .join(inst, on="match_key", how="inner")
        .with_columns(
            pl.coalesce(["league", "_m_league"]).alias("league"),
            pl.when(pl.col("t_s").is_not_null())
            .then(pl.col("t_s") + C.DELAY_PRIMARY_S)
            .otherwise(None)
            .cast(pl.Int64)
            .alias("exec_ts_s"),
            pl.lit(None, dtype=pl.Float64).alias("ask"),
            pl.lit(None, dtype=pl.Utf8).alias("exec_source"),
            pl.lit(None, dtype=pl.Float64).alias("mid"),
            pl.lit(None, dtype=pl.Float64).alias("book_age_s"),
        )
        .drop("_m_league")
    )

    # Rows with an instant are priced; rows whose instant is unknown are emitted as null.
    live = grid.filter(pl.col("exec_ts_s").is_not_null()).with_row_index("_row")
    dead = grid.filter(pl.col("exec_ts_s").is_null())

    if live.height:
        # Book quotes and fills at the execution instant; last print strictly before it.
        bq_queries = live.select(["token_key", pl.col("exec_ts_s").alias("ts_s")]).unique()
        quotes_fn = book_quotes if book_quotes is not None else _raw_quotes_fn(tokens)
        fills_fn = book_fills if book_fills is not None else _raw_fills_fn(tokens)
        quotes = quotes_fn(bq_queries).select(
            [
                "token_key",
                pl.col("ts_s").alias("_qts"),
                pl.col("mid").alias("_mid"),
                pl.col("book_null_reason").alias("_q_reason"),
            ]
        )
        fills_raw = fills_fn(bq_queries)
        lp = spine.last_print_asof(spine_w, bq_queries).select(
            ["token_key", "ts_s", "last_price", "last_print_ts_s"]
        )
        state = _book_state_frame(fills_raw, lp)
        fills_bf = _apply_book_state(fills_raw, state)

        asks = target.executable_ask(
            live.select(["token_key", pl.col("t_s").alias("ts_s"), "exec_ts_s"]),
            book_fills=fills_bf,
            last_prints=lp.select(["token_key", "ts_s", "last_price"]),
        )
        live = live.with_columns(
            asks.get_column("a").alias("ask"),
            asks.get_column("exec_source").alias("exec_source"),
        )
        state_at_exec = state.select(
            [
                "token_key",
                pl.col("ts_s").alias("_sts"),
                pl.col("book_state").alias("_state"),
                pl.col("book_age_s").cast(pl.Float64).alias("_f_age"),
            ]
        )
        live = live.join(state_at_exec, left_on=["token_key", "exec_ts_s"], right_on=["token_key", "_sts"], how="left")
        live = live.join(quotes, left_on=["token_key", "exec_ts_s"], right_on=["token_key", "_qts"], how="left")
        live = live.with_columns(
            # Quiet-book rows are priced from the book and labelled apart from fresh ones.
            pl.when((pl.col("exec_source") == "book") & (pl.col("_state") == "quiet"))
            .then(pl.lit("book_quiet"))
            .otherwise(pl.col("exec_source"))
            .alias("exec_source"),
            pl.when(pl.col("_state").is_in(["fresh", "quiet"]) & pl.col("_q_reason").is_null())
            .then(pl.col("_mid"))
            .otherwise(None)
            .cast(pl.Float64)
            .alias("mid"),
            pl.col("_f_age").alias("book_age_s"),
        ).sort("_row")
        live = live.select(grid.columns)

    both = pl.concat([live.select(grid.columns), dead.select(grid.columns)], how="vertical_relaxed")
    both = target.attach_fees(both.with_columns(pl.col("ask").alias("a")), league_col="league")
    both = both.drop("a").with_columns(pl.col("fee").cast(pl.Float64))

    ready = pl.col("ask").is_not_null() & pl.col("fee").is_not_null() & pl.col("y").is_not_null()
    null_reason = (
        pl.when(pl.col("t_s").is_null())
        .then(pl.lit("no_lifecycle"))
        .when(pl.col("y").is_null())
        .then(pl.lit("unresolved"))
        .when(pl.col("ask").is_null())
        .then(pl.lit("no_prior_print"))
        .when(pl.col("fee").is_null())
        .then(pl.lit("fee_unavailable"))
        .otherwise(pl.lit(None, dtype=pl.Utf8))
    )
    out = both.with_columns(
        pl.col("ask").cast(pl.Float64).alias("ask"),
        pl.when(ready).then(pl.col("y") - pl.col("ask") - pl.col("fee")).otherwise(None).cast(pl.Float64).alias("edge_settle"),
        pl.col("instant_idx"),
        pl.col("t_s").cast(pl.Int64).alias("t_s"),
        pl.lit(month).alias("month"),
        null_reason.alias("null_reason"),
    )
    out = out.sort(["match_key", "token_key", "instant_idx"])
    out = C.conform(out, C.FIXED_INSTANT_SCHEMA)
    C.check_schema(out, C.FIXED_INSTANT_SCHEMA)
    return out
