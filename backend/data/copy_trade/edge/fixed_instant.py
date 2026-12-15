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
* Only a *fresh* live book counts as ``exec_source='book'``: the snapshot age at the
  execution instant must be ``<= C.FRESH_BOOK_S``.  Otherwise the ask falls back to the
  Conservative price on the last print (``conservative_fallback``) through
  ``target.executable_ask``.  Fallback rows are emitted and flagged, never dropped.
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


def _book_quotes_fn(tokens: pl.DataFrame) -> BookFn:
    token_map = book.map_tokens(tokens)
    return lambda queries: book.quotes_asof(queries, token_map=token_map)


def _book_fills_fn(tokens: pl.DataFrame) -> BookFn:
    token_map = book.map_tokens(tokens)
    return lambda queries: book.fills_asof(queries, token_map=token_map, stake_usd=C.STAKE_USD)


def _half_time_frame(half_time: pl.DataFrame | None, match_keys: list[str]) -> pl.DataFrame:
    """[match_key, half_time_s] for every match.  No half-time source -> all null."""

    if half_time is None:
        return pl.DataFrame(
            {"match_key": match_keys, "half_time_s": [None] * len(match_keys)},
            schema={"match_key": pl.Utf8, "half_time_s": pl.Int64},
        )
    C.check_schema(half_time.select(["match_key", "half_time_s"]), {"match_key": pl.Utf8, "half_time_s": pl.Int64})
    return half_time.select(["match_key", "half_time_s"])


def _mark_stale_books(fills: pl.DataFrame) -> pl.DataFrame:
    """A snapshot older than C.FRESH_BOOK_S is not a live book for this strategy.

    ``book.fills_asof`` already nulls snapshots older than BOOK_STALENESS_S; this applies the
    stricter fresh-book threshold.  The raw ``book_age_s`` is kept for reporting.
    """

    stale = pl.col("book_null_reason").is_null() & (pl.col("book_age_s") > C.FRESH_BOOK_S)
    return fills.with_columns(
        pl.when(stale).then(pl.lit(None, dtype=pl.Float64)).otherwise(pl.col("vwap_ask")).alias("vwap_ask"),
        pl.when(stale).then(pl.lit(None, dtype=pl.Float64)).otherwise(pl.col("fill_frac")).alias("fill_frac"),
        pl.when(stale).then(pl.lit("stale")).otherwise(pl.col("book_null_reason")).alias("book_null_reason"),
    )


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
        quotes_fn = book_quotes if book_quotes is not None else _book_quotes_fn(tokens)
        fills_fn = book_fills if book_fills is not None else _book_fills_fn(tokens)
        quotes = quotes_fn(bq_queries).select(
            [
                "token_key",
                pl.col("ts_s").alias("_qts"),
                pl.col("mid").alias("_mid"),
                pl.col("book_age_s").alias("_q_age"),
                pl.col("book_null_reason").alias("_q_reason"),
            ]
        )
        fills_raw = _mark_stale_books(fills_fn(bq_queries))
        fills_bf = fills_raw.select(
            ["token_key", "ts_s", "vwap_ask", "fill_frac", "book_null_reason"]
        )
        fills_age = fills_raw.select(
            ["token_key", pl.col("ts_s").alias("_fts"), pl.col("book_age_s").alias("_f_age")]
        )
        lp = spine.last_print_asof(spine_w, bq_queries).select(["token_key", "ts_s", "last_price"])

        asks = target.executable_ask(
            live.select(["token_key", pl.col("t_s").alias("ts_s"), "exec_ts_s"]),
            book_fills=fills_bf,
            last_prints=lp,
        )
        live = live.with_columns(
            asks.get_column("a").alias("ask"),
            asks.get_column("exec_source").alias("exec_source"),
        )
        live = live.join(quotes, left_on=["token_key", "exec_ts_s"], right_on=["token_key", "_qts"], how="left")
        live = live.join(fills_age, left_on=["token_key", "exec_ts_s"], right_on=["token_key", "_fts"], how="left")
        live = live.with_columns(
            pl.when(pl.col("_q_reason").is_null() & (pl.col("_q_age") <= C.FRESH_BOOK_S))
            .then(pl.col("_mid"))
            .otherwise(None)
            .cast(pl.Float64)
            .alias("mid"),
            pl.col("_f_age").cast(pl.Float64).alias("book_age_s"),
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
