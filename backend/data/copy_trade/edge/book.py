"""L0 order-book layer (atom A2): as-of quotes and ask-side depth walk.

Reads the compacted order-book store (``config.BOOKS_DIR``, hive
``year_month=YYYY-MM/league=<lg>/*.parquet``) read-only through DuckDB.

Store facts this module relies on (verified in A2 recon, see the report):

* Level arrays are JSON ``[{price, size}]`` with prices/sizes possibly as strings.
  Bids are stored ascending and asks descending, so the best level is last.
  Ordering is **not** trusted: levels are re-sorted by price here.
* Invalid levels (price <= 0, price >= 1, size <= 0) are dropped.
* 22 ``(condition_id, side, timestamp_ms)`` groups carry two ``book_hash``
  values; the winner is max ``indexed_at_ms``, then max ``book_hash``.
* Token mapping: the store labels each ``token_id`` as ``token1`` or ``token2``.
  ``token1`` is the YES token and ``token2`` the NO token of the condition in
  ``config.MARKETS`` (``polymarket/sii/markets.parquet``).  Verified on 2026-02:
  the store label equals the markets position for every token, and the book
  mid of ``token1`` agrees with the tape ``price_yes`` (see ``map_tokens``).
"""

from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

import duckdb
import polars as pl

from backend import config
from backend.data.copy_trade.edge import contracts as C

BUILDER_VERSION = "edge.book.v1"

DATASET_BOOKS = "orderbooks_compact"
DATASET_MARKETS = "polymarket/sii/markets"

TOKEN_MAP_SCHEMA: C.Schema = {
    "token_key": pl.Utf8,
    "book_token_id": pl.Utf8,
    "book_side": pl.Utf8,        # token1 | token2 (the store's own label)
}

_DUCK_SETTINGS = ("SET enable_progress_bar = false", "SET memory_limit = '2GB'", "SET threads = 2")


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _books_root(books_dir: Path | None) -> Path:
    root = Path(books_dir) if books_dir is not None else Path(config.BOOKS_DIR)
    if not root.is_dir():
        raise FileNotFoundError(
            f"order-book store missing: {root} (dataset {DATASET_BOOKS}; see docs/DATA_REGISTER.md)"
        )
    return root


def _markets_path() -> Path:
    path = Path(config.MARKETS)
    if not path.is_file():
        raise FileNotFoundError(
            f"markets table missing: {path} (dataset {DATASET_MARKETS}; see docs/DATA_REGISTER.md)"
        )
    return path


def _epoch_s(iso: str) -> int:
    dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError(f"naive datetime in BOOK_COVERAGE: {iso!r}")
    return int(dt.timestamp())


def _coverage_s() -> tuple[int, int]:
    lo, hi = C.BOOK_COVERAGE
    return _epoch_s(lo), _epoch_s(hi)


def _month_of(ts_s: int) -> tuple[str, int]:
    """(``YYYY-MM`` of ``ts_s``, epoch seconds of the start of the previous UTC month)."""

    dt = datetime.fromtimestamp(ts_s, timezone.utc)
    prev_y, prev_m = (dt.year - 1, 12) if dt.month == 1 else (dt.year, dt.month - 1)
    prev_start = int(datetime(prev_y, prev_m, 1, tzinfo=timezone.utc).timestamp())
    return f"{dt.year:04d}-{dt.month:02d}", prev_start


def _prev_month(ym: str) -> str:
    y, m = int(ym[:4]), int(ym[5:7])
    return f"{y - 1:04d}-12" if m == 1 else f"{y:04d}-{m - 1:02d}"


def _store_files(root: Path, months: set[str]) -> list[str]:
    files: list[str] = []
    for ym in sorted(months):
        part = root / f"year_month={ym}"
        if part.is_dir():
            files.extend(sorted(str(p) for p in part.glob("*/*.parquet")))
    return files


def _duck() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    for stmt in _DUCK_SETTINGS:
        con.execute(stmt)
    return con


def _finite_level(price: float, size: float) -> bool:
    return math.isfinite(price) and math.isfinite(size) and 0.0 < price < 1.0 and size > 0.0


def _parse_levels(text: str | None) -> list[tuple[float, float]]:
    """Valid ``(price, size)`` levels from a stored JSON side; order is not trusted."""

    if not text:
        return []
    out: list[tuple[float, float]] = []
    for lv in json.loads(text):
        try:
            price = float(lv["price"])
            size = float(lv["size"])
        except (KeyError, TypeError, ValueError):
            continue
        if _finite_level(price, size):
            out.append((price, size))
    return out


def _bids_best_first(text: str | None) -> list[tuple[float, float]]:
    return sorted(_parse_levels(text), key=lambda lv: -lv[0])


def _asks_best_first(text: str | None) -> list[tuple[float, float]]:
    return sorted(_parse_levels(text), key=lambda lv: lv[0])


# ---------------------------------------------------------------------------
# Token mapping
# ---------------------------------------------------------------------------


def _market_pairs(condition_ids: set[str]) -> dict[str, tuple[str, str]]:
    """condition_id -> (token1, token2) from the markets table; ambiguous ids are omitted."""

    if not condition_ids:
        return {}
    markets = (
        pl.scan_parquet(_markets_path())
        .select(["condition_id", "token1", "token2"])
        .filter(pl.col("condition_id").is_in(sorted(condition_ids)))
        .unique()
        .collect()
    )
    pairs: dict[str, tuple[str, str]] = {}
    seen: dict[str, set[tuple[str, str]]] = {}
    for cid, t1, t2 in markets.iter_rows():
        if t1 is None or t2 is None:
            continue
        seen.setdefault(cid, set()).add((str(t1), str(t2)))
    for cid, pset in seen.items():
        if len(pset) == 1:
            pairs[cid] = next(iter(pset))
    return pairs


def map_tokens(tokens: pl.DataFrame, books_dir: Path | None = None) -> pl.DataFrame:
    """[token_key, book_token_id, book_side] for tokens present in the book store; the YES/NO ->
    token1/token2 mapping must be verified, never assumed (unmapped tokens are absent).

    YES is ``token1`` and NO is ``token2`` of the condition in the markets table
    (``config.MARKETS``).  A condition whose markets rows disagree on its token pair
    is treated as unmapped.  ``book_side`` is the store's own label for the token id,
    so it is data, not an assumption.  Read-only.
    """

    keys = sorted({str(k) for k in tokens["token_key"].to_list()})
    wanted: dict[str, list[tuple[str, str]]] = {}  # markets token id -> [(token_key, YES|NO)]
    parsed: list[tuple[str, str, str]] = []
    for key in keys:
        cid, _, sym = key.rpartition(":")
        if sym in C.TOKEN_SYMBOLS and cid:
            parsed.append((key, cid, sym))
    pairs = _market_pairs({cid for _, cid, _ in parsed})
    for key, cid, sym in parsed:
        if cid not in pairs:
            continue
        t1, t2 = pairs[cid]
        token_id = t1 if sym == "YES" else t2
        wanted.setdefault(token_id, []).append((key, sym))

    if not wanted:
        return C.empty_frame(TOKEN_MAP_SCHEMA)

    root = _books_root(books_dir)
    files = sorted(str(p) for p in root.glob("year_month=*/*/*.parquet"))
    if not files:
        return C.empty_frame(TOKEN_MAP_SCHEMA)
    con = _duck()
    con.register("want_src", pl.DataFrame({"token_id": sorted(wanted)}, schema={"token_id": pl.Utf8}))
    con.execute("CREATE TEMP TABLE want AS SELECT * FROM want_src")
    found = con.execute(
        "SELECT DISTINCT b.token_id, b.side FROM read_parquet(?) b "
        "WHERE b.token_id IN (SELECT token_id FROM want)",
        [files],
    ).fetchall()
    rows: list[tuple[str, str, str]] = []
    for token_id, side in found:
        for key, _sym in wanted.get(token_id, []):
            rows.append((key, token_id, side))
    if not rows:
        return C.empty_frame(TOKEN_MAP_SCHEMA)
    out = pl.DataFrame(rows, schema=TOKEN_MAP_SCHEMA, orient="row").sort("token_key")
    return out


# ---------------------------------------------------------------------------
# Depth walk
# ---------------------------------------------------------------------------


def walk_asks(asks: Sequence[tuple[float, float]], stake_usd: float) -> dict[str, Any]:
    """Pure depth walk over ask levels (price, size) best-first, up to BOOK_MAX_LEVELS.

    Returns {vwap, filled_usd, filled_shares, levels_used}; vwap None if nothing filled."""

    stake = float(stake_usd)
    if not math.isfinite(stake) or stake <= 0.0:
        raise ValueError(f"stake_usd must be a positive finite number: {stake_usd!r}")
    levels = [(float(p), float(s)) for p, s in asks if _finite_level(float(p), float(s))]
    levels = levels[: C.BOOK_MAX_LEVELS]
    remaining = stake
    filled_usd = 0.0
    filled_shares = 0.0
    used = 0
    for price, size in levels:
        if remaining <= 0.0:
            break
        take = min(remaining, price * size)
        filled_usd += take
        filled_shares += take / price
        remaining -= take
        used += 1
    vwap = filled_usd / filled_shares if filled_shares > 0.0 else None
    return {
        "vwap": vwap,
        "filled_usd": filled_usd,
        "filled_shares": filled_shares,
        "levels_used": used,
    }


# ---------------------------------------------------------------------------
# As-of resolution (shared by quotes_asof and fills_asof)
# ---------------------------------------------------------------------------


def _resolve(
    queries: pl.DataFrame,
    *,
    token_map: pl.DataFrame,
    books_dir: Path | None,
    strict: bool,
) -> list[dict[str, Any]]:
    """One record per query row, in input order, with the chosen snapshot (if any).

    Only the query month and the previous month are read.  A snapshot older than
    the start of the previous month is not searched, so it is reported as
    ``no_snapshot``.  Snapshots after the query are never selected.
    """

    lo_cov, hi_cov = _coverage_s()
    tm = token_map.select(["token_key", "book_token_id", "book_side"]).unique(
        subset=["token_key"], keep="first", maintain_order=True
    )
    book_of = {r[0]: r[1] for r in tm.select(["token_key", "book_token_id"]).iter_rows()}

    recs: list[dict[str, Any]] = []
    pending: list[dict[str, Any]] = []
    for row, (token_key, ts_raw) in enumerate(queries.select(["token_key", "ts_s"]).iter_rows()):
        if token_key is None or ts_raw is None:
            raise ValueError(f"query row {row} has null token_key or ts_s")
        ts = int(ts_raw)
        rec: dict[str, Any] = {
            "row": row,
            "token_key": str(token_key),
            "ts_s": ts,
            "reason": None,
            "book_ts_ms": None,
            "tick_size": None,
            "bids": None,
            "asks": None,
        }
        recs.append(rec)
        if ts < lo_cov or ts > hi_cov:
            rec["reason"] = "outside_coverage"
            continue
        token_id = book_of.get(rec["token_key"])
        if token_id is None:
            rec["reason"] = "unmapped_token"
            continue
        ym, prev_start = _month_of(ts)
        pending.append(
            {
                "row": row,
                "token_id": token_id,
                "qms": ts * 1000,
                "lo_ms": prev_start * 1000,
                "ym": ym,
            }
        )
    if not pending:
        return recs

    months: set[str] = set()
    for p in pending:
        months.add(p["ym"])
        months.add(_prev_month(p["ym"]))
    root = _books_root(books_dir)
    files = _store_files(root, months)
    if not files:
        for p in pending:
            recs[p["row"]]["reason"] = "no_snapshot"
        return recs

    pq_df = pl.DataFrame(
        [{k: p[k] for k in ("row", "token_id", "qms", "lo_ms")} for p in pending],
        schema={"row": pl.Int64, "token_id": pl.Utf8, "qms": pl.Int64, "lo_ms": pl.Int64},
    )
    con = _duck()
    con.register("pq_src", pq_df)
    con.execute("CREATE TEMP TABLE pq AS SELECT * FROM pq_src")
    # Numeric key columns only for the as-of search.
    con.execute(
        "CREATE TEMP TABLE bk AS SELECT b.token_id, b.timestamp_ms FROM read_parquet(?) b "
        "WHERE b.token_id IN (SELECT token_id FROM pq)",
        [files],
    )
    op = "<" if strict else "<="
    con.execute(
        "CREATE TEMP TABLE hit AS "
        "SELECT q.row AS qrow, q.token_id, "
        "CASE WHEN bk.timestamp_ms >= q.lo_ms THEN bk.timestamp_ms END AS book_ts_ms "
        "FROM pq q ASOF LEFT JOIN bk ON q.token_id = bk.token_id "
        f"AND bk.timestamp_ms {op} q.qms"
    )
    # Winner among snapshots sharing (token, timestamp): max indexed_at_ms, then max book_hash.
    con.execute(
        "CREATE TEMP TABLE win AS "
        "SELECT h.qrow, h.book_ts_ms, b.tick_size, b.bids, b.asks "
        "FROM hit h JOIN (SELECT token_id, timestamp_ms, indexed_at_ms, book_hash, tick_size, bids, asks "
        "FROM read_parquet(?) WHERE token_id IN (SELECT token_id FROM pq)) b "
        "ON b.token_id = h.token_id AND b.timestamp_ms = h.book_ts_ms "
        "WHERE h.book_ts_ms IS NOT NULL "
        "QUALIFY row_number() OVER (PARTITION BY h.qrow ORDER BY b.indexed_at_ms DESC, b.book_hash DESC) = 1",
        [files],
    )
    hits = con.execute("SELECT qrow, book_ts_ms, tick_size, bids, asks FROM win").fetchall()
    con.close()
    by_row = {int(r[0]): r for r in hits}
    for p in pending:
        rec = recs[p["row"]]
        hit = by_row.get(p["row"])
        if hit is None:
            rec["reason"] = "no_snapshot"
            continue
        rec["book_ts_ms"] = int(hit[1])
        rec["tick_size"] = None if hit[2] is None else float(hit[2])
        rec["bids"] = hit[3]
        rec["asks"] = hit[4]
    return recs


def _age_s(rec: dict[str, Any]) -> float:
    return (rec["ts_s"] * 1000 - rec["book_ts_ms"]) / 1000.0


def _frame(rows: list[dict[str, Any]], schema: C.Schema) -> pl.DataFrame:
    frame = pl.DataFrame(rows, schema=schema) if rows else C.empty_frame(schema)
    out = C.conform(frame, schema)
    C.check_schema(out, schema)
    return out


# ---------------------------------------------------------------------------
# Public as-of API
# ---------------------------------------------------------------------------


_QUEUE_PRICE_TOL = 1e-9
_QUEUE_QUERY_COLUMNS = ("qrow", "token_key", "ts_s", "price")


def _queue_ahead(bids: list[tuple[float, float]], asks: list[tuple[float, float]], price: float) -> float | None:
    """Displayed bid size at ``price``; None when ``price`` is marketable (>= best ask).

    ``bids``/``asks`` are all valid levels, best first.  Levels whose price equals ``price`` within
    ``_QUEUE_PRICE_TOL`` are summed (a duplicated price level is one displayed level in total).
    """

    if asks and price >= asks[0][0] - _QUEUE_PRICE_TOL:
        return None
    return float(sum(s for p, s in bids if abs(p - price) <= _QUEUE_PRICE_TOL))


def bid_queue_asof(
    queries: pl.DataFrame,
    *,
    token_map: pl.DataFrame,
    books_dir: Path | None = None,
    max_age_s: int = C.BOOK_QUIET_MAX_S,
) -> pl.DataFrame:
    """C.MAKER_BOOK_SCHEMA for each query row (qrow, token_key, ts_s, price): displayed bid size at
    exactly ``price`` in the latest snapshot with ts_ms <= ts_s*1000 and age <= max_age_s.

    * Snapshot selection is ``_resolve`` (non-strict, same store, coverage and winner rules as
      ``quotes_asof``); a snapshot after the query is never read.
    * All valid bid levels are considered, not only the first ``BOOK_MAX_LEVELS``.
    * ``queue_ahead_shares``: 0.0 when no bid level sits at ``price`` and ``price`` < best ask (or
      there are no asks); the displayed size otherwise.  Null when ``price`` >= best ask
      (marketable; the caller classifies it).
    * ``book_ts_ms`` / ``book_age_s`` are kept for a stale snapshot (diagnostic, as in
      ``quotes_asof``); ``best_bid``, ``best_ask`` and ``queue_ahead_shares`` are null for it.
    * No snapshot, outside coverage, unmapped token -> every book field and the queue are null.
    * Output rows follow the query's qrow order (queries are not re-sorted).
    """

    missing = [c for c in _QUEUE_QUERY_COLUMNS if c not in queries.columns]
    if missing:
        raise ValueError(f"bid_queue_asof queries missing columns: {missing}")
    if queries.height == 0:
        return _frame([], C.MAKER_BOOK_SCHEMA)
    qrows = queries.get_column("qrow").to_list()
    if any(q is None for q in qrows) or len(set(qrows)) != len(qrows):
        raise ValueError("bid_queue_asof queries: qrow must be non-null and unique")
    prices: list[float] = []
    for row, raw in enumerate(queries.get_column("price").to_list()):
        if raw is None or not math.isfinite(float(raw)):
            raise ValueError(f"bid_queue_asof query row {row} has null or non-finite price")
        prices.append(float(raw))
    max_age = float(max_age_s)

    recs = _resolve(
        queries.select(["token_key", "ts_s"]), token_map=token_map, books_dir=books_dir, strict=False
    )
    out: list[dict[str, Any]] = []
    for rec, qrow, price in zip(recs, qrows, prices):
        row: dict[str, Any] = {
            "qrow": int(qrow),
            "book_ts_ms": None,
            "book_age_s": None,
            "best_bid": None,
            "best_ask": None,
            "queue_ahead_shares": None,
        }
        if rec["reason"] is None:
            row["book_ts_ms"] = rec["book_ts_ms"]
            row["book_age_s"] = _age_s(rec)
            if row["book_age_s"] <= max_age:
                bids = _bids_best_first(rec["bids"])
                asks = _asks_best_first(rec["asks"])
                row["best_bid"] = bids[0][0] if bids else None
                row["best_ask"] = asks[0][0] if asks else None
                row["queue_ahead_shares"] = _queue_ahead(bids, asks, price)
        out.append(row)
    return _frame(out, C.MAKER_BOOK_SCHEMA)


def quotes_asof(queries: pl.DataFrame, *, token_map: pl.DataFrame, books_dir: Path | None = None, strict: bool = False, max_age_s: int = C.BOOK_STALENESS_S) -> pl.DataFrame:
    """BOOK_QUOTE_SCHEMA for each QUERY row: latest snapshot with ts_ms <= ts_s*1000 (``strict``: <).

    Outside BOOK_COVERAGE -> 'outside_coverage'; none -> 'no_snapshot'; age >
    BOOK_STALENESS_S -> 'stale' (values null).  Never reads a snapshot after the query."""

    out: list[dict[str, Any]] = []
    for rec in _resolve(queries, token_map=token_map, books_dir=books_dir, strict=strict):
        row: dict[str, Any] = {
            "token_key": rec["token_key"],
            "ts_s": rec["ts_s"],
            "book_ts_ms": None,
            "book_age_s": None,
            "best_bid": None,
            "best_ask": None,
            "mid": None,
            "spread": None,
            "bid_depth_usd": None,
            "ask_depth_usd": None,
            "tick_size": None,
            "book_null_reason": rec["reason"],
        }
        if rec["reason"] is None:
            row["book_ts_ms"] = rec["book_ts_ms"]
            row["book_age_s"] = _age_s(rec)
            if row["book_age_s"] > max_age_s:
                row["book_null_reason"] = "stale"
            else:
                bids = _bids_best_first(rec["bids"])
                asks = _asks_best_first(rec["asks"])
                row["tick_size"] = rec["tick_size"]
                if bids:
                    row["best_bid"] = bids[0][0]
                    row["bid_depth_usd"] = sum(p * s for p, s in bids[: C.BOOK_MAX_LEVELS])
                if asks:
                    row["best_ask"] = asks[0][0]
                    row["ask_depth_usd"] = sum(p * s for p, s in asks[: C.BOOK_MAX_LEVELS])
                if bids and asks:
                    row["mid"] = (row["best_bid"] + row["best_ask"]) / 2.0
                    row["spread"] = row["best_ask"] - row["best_bid"]
                if not bids or not asks:
                    row["book_null_reason"] = "empty_side"
        out.append(row)
    return _frame(out, C.BOOK_QUOTE_SCHEMA)


def fills_asof(queries: pl.DataFrame, *, token_map: pl.DataFrame, stake_usd: float = C.STAKE_USD, books_dir: Path | None = None, max_age_s: int = C.BOOK_STALENESS_S) -> pl.DataFrame:
    """BOOK_FILL_SCHEMA: walk the asks of the as-of snapshot (same rules as quotes_asof, non-strict)."""

    stake = float(stake_usd)
    if not math.isfinite(stake) or stake <= 0.0:
        raise ValueError(f"stake_usd must be a positive finite number: {stake_usd!r}")
    out: list[dict[str, Any]] = []
    for rec in _resolve(queries, token_map=token_map, books_dir=books_dir, strict=False):
        row: dict[str, Any] = {
            "token_key": rec["token_key"],
            "ts_s": rec["ts_s"],
            "vwap_ask": None,
            "filled_usd": None,
            "filled_shares": None,
            "fill_frac": None,
            "levels_used": None,
            "tick_size": None,
            "book_age_s": None,
            "book_null_reason": rec["reason"],
        }
        if rec["reason"] is None:
            row["book_age_s"] = _age_s(rec)
            if row["book_age_s"] > max_age_s:
                row["book_null_reason"] = "stale"
            else:
                row["tick_size"] = rec["tick_size"]
                asks = _asks_best_first(rec["asks"])
                if not asks:
                    row["book_null_reason"] = "empty_side"
                else:
                    walk = walk_asks(asks, stake)
                    row["vwap_ask"] = walk["vwap"]
                    row["filled_usd"] = walk["filled_usd"]
                    row["filled_shares"] = walk["filled_shares"]
                    row["fill_frac"] = walk["filled_usd"] / stake
                    row["levels_used"] = walk["levels_used"]
        out.append(row)
    return _frame(out, C.BOOK_FILL_SCHEMA)


# ---------------------------------------------------------------------------
# Edge v2 additions (roadmap 2026-12-15, DESIGN_V2 §2).  Stubs in F1-S.
# ---------------------------------------------------------------------------


BOOK_MICRO_SCHEMA: C.Schema = {
    "token_key": pl.Utf8,
    "ts_s": pl.Int64,
    "book_ts_ms": pl.Int64,
    "book_age_s": pl.Float64,
    "bid": pl.Float64,             # best bid price
    "ask": pl.Float64,             # best ask price
    "bid_size": pl.Float64,        # shares at the best bid
    "ask_size": pl.Float64,        # shares at the best ask
    "micro_minus_mid": pl.Float64,
    "ofi": pl.Float64,             # Cont et al. OFI vs the previous snapshot; null if there is none
    "ask_depth_usd": pl.Float64,   # sum price*size over the top BOOK_MAX_LEVELS asks
    "book_null_reason": pl.Utf8,
}

_LONG_GAP_S = 60  # fixed by the share_gap_gt_60 column name


def _micro_minus_mid(bid: float, bid_size: float, ask: float, ask_size: float) -> float:
    """Size-weighted micro price minus the quote mid; each price is weighted by the opposite side's size."""

    micro = (ask * bid_size + bid * ask_size) / (bid_size + ask_size)
    return micro - (bid + ask) / 2.0


def _ofi(
    bid: float,
    bid_size: float,
    ask: float,
    ask_size: float,
    prev_bid: float,
    prev_bid_size: float,
    prev_ask: float,
    prev_ask_size: float,
) -> float:
    """Cont, Kukanov & Stoikov (2014) order-flow imbalance between two consecutive top-of-book states."""

    return (
        (bid_size if bid >= prev_bid else 0.0)
        - (prev_bid_size if bid <= prev_bid else 0.0)
        - (ask_size if ask <= prev_ask else 0.0)
        + (prev_ask_size if ask >= prev_ask else 0.0)
    )


def _previous_snapshots(
    recs: list[dict[str, Any]],
    *,
    token_map: pl.DataFrame,
    books_dir: Path | None,
) -> dict[int, tuple[list[tuple[float, float]], list[tuple[float, float]]]]:
    """Best-first (bids, asks) of the latest snapshot strictly before each resolved snapshot.

    ``_resolve`` searches at whole-second query resolution.  OFI needs the previous snapshot at
    millisecond resolution, so this search uses ``timestamp_ms < book_ts_ms`` with the same month
    window (query month and previous month) and the same winner rule as ``_resolve``.
    """

    book_of = {
        r[0]: r[1]
        for r in token_map.select(["token_key", "book_token_id"])
        .unique(subset=["token_key"], keep="first", maintain_order=True)
        .iter_rows()
    }
    pending: list[dict[str, Any]] = []
    for rec in recs:
        if rec["reason"] is None and rec["book_ts_ms"] is not None:
            ym, prev_start = _month_of(rec["ts_s"])
            pending.append(
                {
                    "row": rec["row"],
                    "token_id": book_of[rec["token_key"]],
                    "bms": rec["book_ts_ms"],
                    "lo_ms": prev_start * 1000,
                    "ym": ym,
                }
            )
    found: dict[int, tuple[list[tuple[float, float]], list[tuple[float, float]]]] = {}
    if not pending:
        return found
    months: set[str] = set()
    for p in pending:
        months.add(p["ym"])
        months.add(_prev_month(p["ym"]))
    files = _store_files(_books_root(books_dir), months)
    if not files:
        return found
    pp_df = pl.DataFrame(
        [{k: p[k] for k in ("row", "token_id", "bms", "lo_ms")} for p in pending],
        schema={"row": pl.Int64, "token_id": pl.Utf8, "bms": pl.Int64, "lo_ms": pl.Int64},
    )
    con = _duck()
    con.register("pp_src", pp_df)
    con.execute("CREATE TEMP TABLE pp AS SELECT * FROM pp_src")
    con.execute(
        "CREATE TEMP TABLE bk AS SELECT b.token_id, b.timestamp_ms FROM read_parquet(?) b "
        "WHERE b.token_id IN (SELECT token_id FROM pp)",
        [files],
    )
    con.execute(
        "CREATE TEMP TABLE prv AS SELECT q.row AS qrow, q.token_id, "
        "CASE WHEN bk.timestamp_ms >= q.lo_ms THEN bk.timestamp_ms END AS prev_ts_ms "
        "FROM pp q ASOF LEFT JOIN bk ON q.token_id = bk.token_id AND bk.timestamp_ms < q.bms"
    )
    hits = con.execute(
        "SELECT p.qrow, b.bids, b.asks FROM prv p JOIN "
        "(SELECT token_id, timestamp_ms, indexed_at_ms, book_hash, bids, asks FROM read_parquet(?) "
        "WHERE token_id IN (SELECT token_id FROM pp)) b "
        "ON b.token_id = p.token_id AND b.timestamp_ms = p.prev_ts_ms "
        "WHERE p.prev_ts_ms IS NOT NULL "
        "QUALIFY row_number() OVER (PARTITION BY p.qrow ORDER BY b.indexed_at_ms DESC, b.book_hash DESC) = 1",
        [files],
    ).fetchall()
    con.close()
    for qrow, bids, asks in hits:
        found[int(qrow)] = (_bids_best_first(bids), _asks_best_first(asks))
    return found


def book_micro_asof(queries: pl.DataFrame, *, stake_usd: float = C.STAKE_USD, max_age_s: int = C.BOOK_STALENESS_S) -> pl.DataFrame:
    """BOOK_MICRO_SCHEMA for each (token_key, ts_s) query, from the latest snapshot with ts <= ts_s.

    Top-of-book price and size come from the best level of each side.  ``micro_minus_mid`` is the
    size-weighted micro price minus the mid.  ``ofi`` compares that snapshot with the latest
    snapshot of the same token strictly before it (null if there is none).  ``ask_depth_usd`` is
    computed as in ``quotes_asof``.  Null semantics follow ``quotes_asof``: ``book_null_reason`` is
    one of outside_coverage, unmapped_token, no_snapshot, stale (age > BOOK_STALENESS_S) or
    empty_side, and every value is null in those cases.  ``stake_usd`` is validated as in
    ``fills_asof``; no output depends on it.
    """

    stake = float(stake_usd)
    if not math.isfinite(stake) or stake <= 0.0:
        raise ValueError(f"stake_usd must be a positive finite number: {stake_usd!r}")
    if queries.height == 0:
        return C.empty_frame(BOOK_MICRO_SCHEMA)
    token_map = map_tokens(queries.select(["token_key"]).unique())
    recs = _resolve(queries, token_map=token_map, books_dir=None, strict=False)
    previous = _previous_snapshots(recs, token_map=token_map, books_dir=None)
    out: list[dict[str, Any]] = []
    for rec in recs:
        row: dict[str, Any] = {
            "token_key": rec["token_key"],
            "ts_s": rec["ts_s"],
            "book_ts_ms": None,
            "book_age_s": None,
            "bid": None,
            "ask": None,
            "bid_size": None,
            "ask_size": None,
            "micro_minus_mid": None,
            "ofi": None,
            "ask_depth_usd": None,
            "book_null_reason": rec["reason"],
        }
        if rec["reason"] is None:
            row["book_ts_ms"] = rec["book_ts_ms"]
            row["book_age_s"] = _age_s(rec)
            if row["book_age_s"] > max_age_s:
                row["book_null_reason"] = "stale"
            else:
                bids = _bids_best_first(rec["bids"])
                asks = _asks_best_first(rec["asks"])
                if asks:
                    row["ask_depth_usd"] = sum(p * s for p, s in asks[: C.BOOK_MAX_LEVELS])
                if not bids or not asks:
                    row["book_null_reason"] = "empty_side"
                else:
                    bid, bid_size = bids[0]
                    ask, ask_size = asks[0]
                    row["bid"] = bid
                    row["ask"] = ask
                    row["bid_size"] = bid_size
                    row["ask_size"] = ask_size
                    row["micro_minus_mid"] = _micro_minus_mid(bid, bid_size, ask, ask_size)
                    prev = previous.get(rec["row"])
                    if prev is not None and prev[0] and prev[1]:
                        (prev_bid, prev_bid_size), (prev_ask, prev_ask_size) = prev[0][0], prev[1][0]
                        row["ofi"] = _ofi(
                            bid, bid_size, ask, ask_size, prev_bid, prev_bid_size, prev_ask, prev_ask_size
                        )
        out.append(row)
    return _frame(out, BOOK_MICRO_SCHEMA)


def _check_month(month: str) -> None:
    try:
        datetime.strptime(month, "%Y-%m")
    except (TypeError, ValueError) as exc:
        raise ValueError(f"month must be YYYY-MM: {month!r}") from exc


def _snapshot_rows(month: str) -> pl.DataFrame:
    """One row per distinct (token, snapshot timestamp) in ``month``: league, phase, token_id, gap_s.

    ``gap_s`` is the seconds since the same token's previous snapshot in the month (null for its
    first).  Each league partition is scanned lazily with only the two needed columns projected.
    ``phase`` is 'unknown' for every row: the store has no match key, and the token-to-match link
    lives in the trade tape, which this tape-free study does not read.
    """

    schema = {"league": pl.Utf8, "phase": pl.Utf8, "token_id": pl.Utf8, "gap_s": pl.Float64}
    _check_month(month)
    part = _books_root(None) / f"year_month={month}"
    if not part.is_dir():
        return pl.DataFrame(schema=schema)
    frames: list[pl.DataFrame] = []
    for league_dir in sorted(part.glob("league=*")):
        files = sorted(str(p) for p in league_dir.glob("*.parquet"))
        if not files:
            continue
        league = league_dir.name.split("=", 1)[1]
        snaps = (
            pl.scan_parquet(files)
            .select(["token_id", "timestamp_ms"])
            .unique()
            .sort(["token_id", "timestamp_ms"])
            .collect()
        )
        frames.append(
            snaps.with_columns(
                pl.lit(league).alias("league"),
                pl.lit("unknown").alias("phase"),
                (
                    (pl.col("timestamp_ms") - pl.col("timestamp_ms").shift(1).over("token_id")).cast(pl.Float64)
                    / 1000.0
                ).alias("gap_s"),
            ).select(list(schema))
        )
    if not frames:
        return pl.DataFrame(schema=schema)
    return pl.concat(frames, how="vertical")


def _freshness_from_snapshots(snaps: pl.DataFrame, month: str) -> pl.DataFrame:
    """FRESHNESS_SCHEMA rows per (league, phase) from ``_snapshot_rows`` output.

    share_time_fresh = sum(min(gap, FRESH_BOOK_S)) / sum(gap): the share of token-seconds during
    which the latest snapshot is at most FRESH_BOOK_S old.  Quantiles use linear interpolation.
    Metrics are null where a group has no gap (one snapshot per token), never zero.
    """

    if snaps.height == 0:
        return C.empty_frame(C.FRESHNESS_SCHEMA)
    counts = snaps.group_by(["league", "phase"]).agg(
        pl.col("token_id").n_unique().cast(pl.Int64).alias("n_tokens"),
        pl.len().cast(pl.Int64).alias("n_snapshots"),
    )
    gaps = (
        snaps.filter(pl.col("gap_s").is_not_null())
        .group_by(["league", "phase"])
        .agg(
            pl.col("gap_s").quantile(0.5, "linear").alias("gap_median_s"),
            pl.col("gap_s").quantile(0.9, "linear").alias("gap_p90_s"),
            pl.col("gap_s").quantile(0.99, "linear").alias("gap_p99_s"),
            (pl.col("gap_s") > _LONG_GAP_S).mean().alias("share_gap_gt_60"),
            (
                pl.col("gap_s").clip(upper_bound=C.FRESH_BOOK_S).sum() / pl.col("gap_s").sum()
            ).alias("share_time_fresh"),
        )
    )
    out = (
        counts.join(gaps, on=["league", "phase"], how="left")
        .with_columns(pl.lit(month).alias("month"))
        .sort(["league", "phase"])
    )
    out = C.conform(out, C.FRESHNESS_SCHEMA)
    C.check_schema(out, C.FRESHNESS_SCHEMA)
    return out


def snapshot_gaps(month: str) -> pl.DataFrame:
    """FRESHNESS_SCHEMA rows for ``month``, one per (league, phase), from the compacted book store.

    Gaps are between consecutive distinct snapshots of one token inside the month.  Phase is
    'unknown' everywhere (see ``_snapshot_rows``).  Raises FileNotFoundError if the store is missing.
    """

    return _freshness_from_snapshots(_snapshot_rows(month), month)


# ---------------------------------------------------------------------------
# Quiet-book rule (owner 2026-12-15).  The store is change-driven: a snapshot
# is still the live book until the token trades again (or a newer snapshot
# exists, which the as-of lookup already handles).
# ---------------------------------------------------------------------------


def book_state_expr(
    ts_col: str = "ts_s",
    book_ts_col: str = "book_ts_s",
    last_print_col: str = "last_print_ts_s",
) -> pl.Expr:
    """Polars expression giving the book state for each row (one of ``C.BOOK_STATES``).

    ``book_ts_col``: epoch seconds of the as-of snapshot (null: no snapshot).
    ``last_print_col``: epoch seconds of the latest taker print on the same token
    strictly before ``ts_col`` (null: none).

    - ``none``  — no snapshot;
    - ``fresh`` — age <= ``C.FRESH_BOOK_S``;
    - ``quiet`` — older, but no print after the snapshot (``last_print <= book_ts``)
      and age <= ``C.BOOK_QUIET_MAX_S``;
    - ``stale`` — otherwise.
    """

    age = pl.col(ts_col) - pl.col(book_ts_col)
    no_later_print = pl.col(last_print_col).is_null() | (pl.col(last_print_col) <= pl.col(book_ts_col))
    return (
        pl.when(pl.col(book_ts_col).is_null())
        .then(pl.lit("none"))
        .when(age <= C.FRESH_BOOK_S)
        .then(pl.lit("fresh"))
        .when(no_later_print & (age <= C.BOOK_QUIET_MAX_S))
        .then(pl.lit("quiet"))
        .otherwise(pl.lit("stale"))
    )


def book_usable(state: str | None) -> bool:
    """True for states whose snapshot may price a decision (``fresh`` or ``quiet``)."""

    return state in ("fresh", "quiet")
