"""Measured half-spread per price band from the compact L2 store (challenge input).

Feeds C4's ``half_spread`` input for Polymarket football moneyline tokens.  Reads
the compact order-book store read-only (``config.BOOKS_DIR``, DATA_REGISTER
``polymarket_orderbooks_compact``) and summarises ``(ask - bid) / 2`` per mid-price
band, split by match phase.

Definitions (also recorded in the manifest by the CLI):

- Rows: moneyline markets of the listed leagues only.  Duplicate ``(token_id,
  timestamp_ms)`` rows are counted once (first by ``indexed_at_ms``, then
  ``book_hash``, then ``best_bid``, then ``best_ask``; nulls last, so the kept row
  is deterministic).
- Invalid: a null side, a crossed book (``ask < bid``) or a side outside (0, 1).
  Null-side rows have no mid, so no band; they appear only in the run-level
  manifest totals.  Crossed/outside rows whose mid lies in the grid are counted
  per band in ``n_excluded_invalid``.
- Band: mid = (bid + ask) / 2 in ``[band_lo, band_hi)``.  The index is
  ``floor(round((mid - lo) / width, 9))`` so a mid exactly on an edge lands in the
  upper band despite binary floating point.
- Wide: half-spread above ``WIDE_HALF_SPREAD`` is counted in ``n_excluded_wide``
  and excluded from the quantiles.
- ``weight="snapshot"``: quantiles over every valid, non-wide snapshot.
  ``weight="token_hour"``: one value per (token, UTC hour, band, phase) = the
  median of that cell, then quantiles over the cells.  ``n_snapshots`` is the
  number of underlying snapshots in both modes.
- Phase, from the match kickoff (UTC epoch ms, ``kickoff_ms_by_match``):
  ``pre_match`` if ts < kickoff; ``in_play`` if kickoff <= ts <= kickoff +
  ``IN_PLAY_WINDOW_S``; ``post`` after that; ``unknown`` if the match has no kickoff
  row.  Output phase rows are ``pre_match``, ``in_play``, ``unknown`` and ``all``;
  ``all`` includes ``post`` rows, which have no row of their own.
- Missing values are null, never 0.  If the store holds no rows at all for the
  requested months, the result is an empty frame with the output schema.
- Phase labels use the observed kickoff (ESPN keyEvents), which is known only after
  the match; they are descriptive and may not gate a decision-time quantity.
- Holdout: quote spreads only; no outcome or edge metric; no holdout implication.

Pure Python; no nautilus import; read-only.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Mapping, Sequence

import duckdb
import polars as pl

from backend import config

SPREADS_VERSION = "challenge.spreads.v1"
WIDE_HALF_SPREAD = 0.25
IN_PLAY_WINDOW_S = 10800
STORE_NAME = "polymarket_orderbooks_compact"
HOLDOUT_NOTE = "quote spreads only; no outcome or edge metric; no holdout implication"
DEFAULT_LO = 0.10
DEFAULT_HI = 0.90
DEFAULT_WIDTH = 0.05
DEFAULT_LEAGUES: tuple[str, ...] = ("epl", "lal", "bun", "fl1")
OUTPUT_PHASES: tuple[str, ...] = ("pre_match", "in_play", "unknown", "all")
WEIGHTS: tuple[str, ...] = ("snapshot", "token_hour")

# Small integer phase codes inside DuckDB and polars.  "post" (3) only feeds "all".
_PHASE_CODE = {"pre_match": 0, "in_play": 1, "unknown": 2, "post": 3, "all": 4}
_PHASE_NAME = {code: name for name, code in _PHASE_CODE.items()}
_ALL = _PHASE_CODE["all"]

OUTPUT_COLUMNS: tuple[tuple[str, pl.DataType], ...] = (
    ("band_lo", pl.Float64),
    ("band_hi", pl.Float64),
    ("phase", pl.Utf8),
    ("weight_mode", pl.Utf8),
    ("n_snapshots", pl.Int64),
    ("n_tokens", pl.Int64),
    ("n_excluded_wide", pl.Int64),
    ("n_excluded_invalid", pl.Int64),
    ("half_spread_median", pl.Float64),
    ("half_spread_p75", pl.Float64),
    ("half_spread_p90", pl.Float64),
    ("months", pl.Utf8),
)

_MONTH_RE = re.compile(r"^[0-9]{4}-(0[1-9]|1[0-2])$")
_MATCH_KEY_RE = r"^(.*-[0-9]{4}-[0-9]{2}-[0-9]{2})"
_IN_PLAY_MS = IN_PLAY_WINDOW_S * 1000


@dataclass
class Collected:
    """Tables gathered from the store in one pass, ready for :func:`summarise`."""

    rows: pl.DataFrame  # valid, non-wide snapshots: token_code, band, phase, value
    cells: pl.DataFrame  # token-hour medians: token_code, band, phase, value, n
    counts: pl.DataFrame  # excluded counts: band, phase, status ("wide"|"invalid"), n
    months: tuple[str, ...]
    month_stats: list[dict] = field(default_factory=list)
    total_rows: int = 0

    @property
    def empty(self) -> bool:
        return self.total_rows == 0


# ---------------------------------------------------------------------------
# Paths, validation and lifecycle
# ---------------------------------------------------------------------------


def _validate_grid(lo: float, hi: float, width: float) -> int:
    if not (0.0 <= lo < hi <= 1.0) or width <= 0.0:
        raise ValueError(f"invalid band grid lo={lo!r} hi={hi!r} width={width!r}")
    n = round((hi - lo) / width)
    if n < 1 or abs(lo + n * width - hi) > 1e-9:
        raise ValueError(f"(hi - lo) must be a whole number of widths: lo={lo} hi={hi} width={width}")
    return int(n)


def store_root(books_dir: Path | None = None) -> Path:
    """The compact store root; raises ``FileNotFoundError`` naming the dataset if absent."""
    root = Path(books_dir) if books_dir is not None else Path(config.BOOKS_DIR)
    if not root.is_dir():
        raise FileNotFoundError(
            f"{STORE_NAME} not found at {root}; see docs/DATA_REGISTER.md ({STORE_NAME})"
        )
    return root


def _month_files(root: Path, month: str, leagues: Sequence[str]) -> list[tuple[str, Path]]:
    if not _MONTH_RE.match(month):
        raise ValueError(f"month must be YYYY-MM: {month!r}")
    month_dir = root / f"year_month={month}"
    if not month_dir.is_dir():
        raise FileNotFoundError(
            f"{STORE_NAME}: month {month} missing at {month_dir}; see docs/DATA_REGISTER.md"
        )
    out: list[tuple[str, Path]] = []
    for league in leagues:
        league_dir = month_dir / f"league={league}"
        files = sorted(league_dir.glob("data_*.parquet")) if league_dir.is_dir() else []
        if not files:
            raise FileNotFoundError(
                f"{STORE_NAME}: no data_*.parquet for league={league} in {month} under {league_dir}"
            )
        out.extend((league, path) for path in files)
    return out


def kickoffs_from_lifecycle(path: Path | None = None) -> dict[str, int]:
    """match_key -> actual kickoff in epoch ms UTC, from ``match_lifecycle``.

    Matches without a verified row are absent, so they resolve to ``unknown``;
    no nominal kickoff is ever substituted.
    """
    from backend.data.lifecycle import load_lifecycle

    rows = load_lifecycle(path)
    return {key: int(round(row.actual_kickoff_utc.timestamp() * 1000)) for key, row in rows.items()}


# ---------------------------------------------------------------------------
# Store pass (DuckDB, one month at a time)
# ---------------------------------------------------------------------------


def _connect() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute("SET memory_limit='1GB'")
    con.execute("SET threads=2")
    return con


def _fetch_pl(con: duckdb.DuckDBPyConnection, sql: str) -> pl.DataFrame:
    return pl.from_arrow(con.sql(sql).to_arrow_table())


def _month_pass(
    con: duckdb.DuckDBPyConnection,
    files: list[str],
    leagues: list[str],
    kick: pl.DataFrame,
    lo: float,
    width: float,
    nb: int,
) -> tuple[dict, pl.DataFrame, pl.DataFrame, pl.DataFrame]:
    con.register("kick_src", kick)
    con.execute("CREATE OR REPLACE TEMP TABLE kick AS SELECT * FROM kick_src")
    # The league is the directory name (league=<x>/), not a file column: the store's
    # files carry no league or year_month column.  Hive inference is disabled so
    # DuckDB reads only the file's own columns; the league comes from the path.
    con.execute(
        """
        CREATE OR REPLACE TEMP TABLE src AS
        SELECT * FROM (
            SELECT token_id, market_type, market_slug, timestamp_ms, indexed_at_ms, book_hash,
                   best_bid, best_ask,
                   regexp_extract(filename, '/league=([^/]+)/[^/]+$', 1) AS league
            FROM read_parquet(?, filename = true, hive_partitioning = false, union_by_name = true)
        )
        WHERE market_type = 'moneyline' AND list_contains(?, league)
        """,
        [files, leagues],
    )
    raw_rows = con.execute("SELECT count(*) FROM src").fetchone()[0]
    con.execute(
        """
        CREATE OR REPLACE TEMP TABLE ded AS
        SELECT * EXCLUDE (rn) FROM (
            SELECT *, row_number() OVER (
                PARTITION BY token_id, timestamp_ms
                ORDER BY indexed_at_ms NULLS LAST, book_hash NULLS LAST,
                         best_bid NULLS LAST, best_ask NULLS LAST) AS rn
            FROM src
        ) WHERE rn = 1
        """
    )
    deduped = con.execute("SELECT count(*) FROM ded").fetchone()[0]
    n_keys, n_keys_joined = con.execute(
        """
        SELECT count(DISTINCT m.key), count(DISTINCT k.match_key) FROM (
            SELECT DISTINCT regexp_extract(market_slug, ?, 1) AS key FROM ded
        ) m LEFT JOIN kick k ON k.match_key = m.key
        """,
        [_MATCH_KEY_RE],
    ).fetchone()

    con.execute(
        """
        CREATE OR REPLACE TEMP TABLE banded AS
        WITH c AS (
            SELECT
                hash(d.token_id)::UBIGINT AS token_code,
                (d.timestamp_ms // 3600000)::BIGINT AS hr,
                CASE
                    WHEN d.best_bid IS NULL OR d.best_ask IS NULL THEN 'null'
                    WHEN d.best_ask < d.best_bid THEN 'invalid'
                    WHEN d.best_bid <= 0 OR d.best_bid >= 1 OR d.best_ask <= 0 OR d.best_ask >= 1 THEN 'invalid'
                    ELSE 'valid'
                END AS kind,
                (d.best_ask - d.best_bid) / 2 AS half,
                (d.best_bid + d.best_ask) / 2 AS mid,
                CASE
                    WHEN k.kickoff_ms IS NULL THEN 2
                    WHEN d.timestamp_ms < k.kickoff_ms THEN 0
                    WHEN d.timestamp_ms <= k.kickoff_ms + ? THEN 1
                    ELSE 3
                END AS phase
            FROM ded d
            LEFT JOIN kick k ON k.match_key = regexp_extract(d.market_slug, ?, 1)
        ),
        b AS (
            SELECT *,
                CASE WHEN mid IS NULL THEN NULL
                     ELSE CAST(floor(round((mid - ?) / ?, 9)) AS BIGINT) END AS band
            FROM c
        )
        SELECT token_code, hr, phase, half, band,
            CASE
                WHEN kind = 'null' THEN 'null'
                WHEN kind = 'invalid' AND band BETWEEN 0 AND ? - 1 THEN 'invalid'
                WHEN kind = 'invalid' THEN 'out_of_band'
                WHEN band IS NULL OR band NOT BETWEEN 0 AND ? - 1 THEN 'out_of_band'
                WHEN half > ? THEN 'wide'
                ELSE 'ok'
            END AS status
        FROM b
        """,
        [_IN_PLAY_MS, _MATCH_KEY_RE, lo, width, nb, nb, WIDE_HALF_SPREAD],
    )
    status_counts = dict(con.execute("SELECT status, count(*) FROM banded GROUP BY status").fetchall())
    counts = _fetch_pl(
        con,
        """
        SELECT band::BIGINT AS band, phase::BIGINT AS phase, status, count(*)::BIGINT AS n
        FROM banded
        WHERE status IN ('wide', 'invalid') AND band IS NOT NULL
        GROUP BY 1, 2, 3
        """,
    )
    rows = _fetch_pl(
        con,
        """
        SELECT token_code, band::BIGINT AS band, phase::BIGINT AS phase, half AS value
        FROM banded WHERE status = 'ok'
        """,
    )
    # Token-hour cells: phase-specific cells plus an "all" cell over every phase.
    cells = _fetch_pl(
        con,
        """
        SELECT token_code, band::BIGINT AS band,
               COALESCE(phase, 4)::BIGINT AS phase,
               median(half) AS value, count(*)::BIGINT AS n
        FROM banded WHERE status = 'ok'
        GROUP BY GROUPING SETS ((token_code, hr, band, phase), (token_code, hr, band))
        """,
    )
    cells = cells.select("token_code", "band", "phase", "value", "n")
    stats = {
        "raw_rows": int(raw_rows),
        "rows_after_dedup": int(deduped),
        "duplicates_dropped": int(raw_rows - deduped),
        "null_side": int(status_counts.get("null", 0)),
        "invalid_rows": int(status_counts.get("invalid", 0)),
        "out_of_band": int(status_counts.get("out_of_band", 0)),
        "wide": int(status_counts.get("wide", 0)),
        "ok": int(status_counts.get("ok", 0)),
        "match_keys": int(n_keys),
        "match_keys_with_kickoff": int(n_keys_joined),
    }
    return stats, rows, cells, counts


def collect(
    months: Sequence[str],
    *,
    books_dir: Path | None = None,
    leagues: Sequence[str] = DEFAULT_LEAGUES,
    lo: float = DEFAULT_LO,
    hi: float = DEFAULT_HI,
    width: float = DEFAULT_WIDTH,
    kickoff_ms_by_match: Mapping[str, int] | None = None,
) -> Collected:
    """Read the store once for ``months`` and return the summarisable tables."""
    nb = _validate_grid(lo, hi, width)
    if not months:
        raise ValueError("at least one month is required")
    leagues = [str(x) for x in leagues]
    if not leagues:
        raise ValueError("at least one league is required")
    root = store_root(books_dir)
    months_sorted = tuple(sorted(set(str(m) for m in months)))
    kick_items = sorted((str(k), int(v)) for k, v in (kickoff_ms_by_match or {}).items())
    kick = pl.DataFrame(
        {"match_key": [k for k, _ in kick_items], "kickoff_ms": [v for _, v in kick_items]},
        schema={"match_key": pl.Utf8, "kickoff_ms": pl.Int64},
    )

    rows_parts: list[pl.DataFrame] = []
    cell_parts: list[pl.DataFrame] = []
    count_parts: list[pl.DataFrame] = []
    month_stats: list[dict] = []
    total = 0
    con = _connect()
    try:
        for month in months_sorted:
            pairs = _month_files(root, month, leagues)
            stats, rows, cells, counts = _month_pass(
                con, [str(p) for _, p in pairs], leagues, kick, lo, width, nb
            )
            total += stats["raw_rows"]
            files_info = []
            for league, path in pairs:
                st = path.stat()
                files_info.append(
                    {"league": league, "path": str(path), "size_bytes": int(st.st_size), "mtime_ns": int(st.st_mtime_ns)}
                )
            month_stats.append({"month": month, "files": files_info, **stats})
            rows_parts.append(rows.select(pl.col("token_code").cast(pl.UInt64), pl.col("band").cast(pl.Int8), pl.col("phase").cast(pl.Int8), pl.col("value")))
            cell_parts.append(cells.select(pl.col("token_code").cast(pl.UInt64), pl.col("band").cast(pl.Int8), pl.col("phase").cast(pl.Int8), pl.col("value"), pl.col("n").cast(pl.Int64)))
            count_parts.append(counts.select(pl.col("band").cast(pl.Int8), pl.col("phase").cast(pl.Int8), pl.col("status"), pl.col("n").cast(pl.Int64)))
    finally:
        con.close()

    return Collected(
        rows=_concat_or(rows_parts, {"token_code": pl.UInt64, "band": pl.Int8, "phase": pl.Int8, "value": pl.Float64}),
        cells=_concat_or(cell_parts, {"token_code": pl.UInt64, "band": pl.Int8, "phase": pl.Int8, "value": pl.Float64, "n": pl.Int64}),
        counts=_concat_or(count_parts, {"band": pl.Int8, "phase": pl.Int8, "status": pl.Utf8, "n": pl.Int64}),
        months=months_sorted,
        month_stats=month_stats,
        total_rows=total,
    )


def _concat_or(parts: list[pl.DataFrame], schema: dict[str, pl.DataType]) -> pl.DataFrame:
    if not parts:
        return pl.DataFrame(schema=schema)
    return pl.concat(parts, how="vertical")


# ---------------------------------------------------------------------------
# Summaries
# ---------------------------------------------------------------------------


def _quantile_exprs() -> list[pl.Expr]:
    return [
        pl.col("value").median().alias("half_spread_median"),
        pl.col("value").quantile(0.75, interpolation="linear").alias("half_spread_p75"),
        pl.col("value").quantile(0.90, interpolation="linear").alias("half_spread_p90"),
    ]


def summarise(
    col: Collected,
    *,
    weight: Literal["snapshot", "token_hour"] = "snapshot",
    lo: float = DEFAULT_LO,
    hi: float = DEFAULT_HI,
    width: float = DEFAULT_WIDTH,
) -> pl.DataFrame:
    """Band x phase summary of a :func:`collect` result for one weight mode.

    Every band and output phase is present; a cell with no data has zero counts
    and null statistics.  An empty collection gives an empty frame with the schema.
    """
    if weight not in WEIGHTS:
        raise ValueError(f"weight must be one of {WEIGHTS}: {weight!r}")
    nb = _validate_grid(lo, hi, width)
    if col.empty:
        return pl.DataFrame(schema=dict(OUTPUT_COLUMNS))

    if weight == "snapshot":
        by_phase = col.rows.group_by(["band", "phase"]).agg(
            pl.len().alias("n_snapshots"), pl.col("token_code").n_unique().alias("n_tokens"), *_quantile_exprs()
        )
        by_all = (
            col.rows.group_by("band")
            .agg(pl.len().alias("n_snapshots"), pl.col("token_code").n_unique().alias("n_tokens"), *_quantile_exprs())
            .with_columns(pl.lit(_ALL, dtype=pl.Int8).alias("phase"))
            .select(by_phase.columns)
        )
        stats = pl.concat([by_phase, by_all], how="vertical")
    else:
        # Cells already carry phase code 4 ("all") for the cross-phase value.
        stats = col.cells.group_by(["band", "phase"]).agg(
            pl.col("n").sum().alias("n_snapshots"), pl.col("token_code").n_unique().alias("n_tokens"), *_quantile_exprs()
        )

    def _excl(status: str, name: str) -> pl.DataFrame:
        # Counts are per phase (0..3); "all" sums every phase, post included.
        scoped = col.counts.filter(pl.col("status") == status)
        per_phase = scoped.group_by(["band", "phase"]).agg(pl.col("n").sum().alias(name))
        per_all = (
            scoped.group_by("band")
            .agg(pl.col("n").sum().alias(name))
            .with_columns(pl.lit(_ALL, dtype=pl.Int8).alias("phase"))
            .select(per_phase.columns)
        )
        return pl.concat([per_phase, per_all], how="vertical")

    wide = _excl("wide", "n_excluded_wide")
    invalid = _excl("invalid", "n_excluded_invalid")

    grid = pl.DataFrame(
        {
            "band": [b for b in range(nb) for _ in OUTPUT_PHASES],
            "phase": [_PHASE_CODE[p] for _ in range(nb) for p in OUTPUT_PHASES],
            "order": [i for _ in range(nb) for i in range(len(OUTPUT_PHASES))],
        },
        schema={"band": pl.Int8, "phase": pl.Int8, "order": pl.Int64},
    )
    out = (
        grid.join(stats.cast({"band": pl.Int8, "phase": pl.Int8}), on=["band", "phase"], how="left")
        .join(wide.cast({"band": pl.Int8, "phase": pl.Int8}), on=["band", "phase"], how="left")
        .join(invalid.cast({"band": pl.Int8, "phase": pl.Int8}), on=["band", "phase"], how="left")
        .with_columns(
            pl.col("n_snapshots").fill_null(0).cast(pl.Int64),
            pl.col("n_tokens").fill_null(0).cast(pl.Int64),
            pl.col("n_excluded_wide").fill_null(0).cast(pl.Int64),
            pl.col("n_excluded_invalid").fill_null(0).cast(pl.Int64),
            pl.col("phase").replace_strict(_PHASE_NAME, return_dtype=pl.Utf8),
            (pl.lit(lo) + pl.col("band").cast(pl.Float64) * width).round(10).alias("band_lo"),
            (pl.lit(lo) + (pl.col("band").cast(pl.Float64) + 1.0) * width).round(10).alias("band_hi"),
            pl.lit(weight).alias("weight_mode"),
            pl.lit(",".join(col.months)).alias("months"),
        )
        .sort(["band", "order"])
        .select([name for name, _ in OUTPUT_COLUMNS])
        .cast(dict(OUTPUT_COLUMNS))
    )
    return out


def half_spread_bands(
    months: Sequence[str],
    *,
    books_dir: Path | None = None,
    leagues: Sequence[str] = DEFAULT_LEAGUES,
    lo: float = DEFAULT_LO,
    hi: float = DEFAULT_HI,
    width: float = DEFAULT_WIDTH,
    weight: Literal["snapshot", "token_hour"] = "snapshot",
    kickoff_ms_by_match: Mapping[str, int] | None = None,
) -> pl.DataFrame:
    """Measured half-spread per mid-price band for ``months``.

    ``kickoff_ms_by_match=None`` means no kickoff is known, so every row is
    ``phase = "unknown"``.  The CLI resolves kickoffs from ``match_lifecycle``.
    """
    col = collect(
        months,
        books_dir=books_dir,
        leagues=leagues,
        lo=lo,
        hi=hi,
        width=width,
        kickoff_ms_by_match=kickoff_ms_by_match,
    )
    return summarise(col, weight=weight, lo=lo, hi=hi, width=width)
