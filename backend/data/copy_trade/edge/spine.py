"""L0 fill spine (atom A1): trader_tape_events -> SPINE / TOKENS / MATCHES.

Signatures are frozen; see ``contracts.py``.  Every frame produced here conforms to
its schema (``C.conform`` + ``C.check_schema``).  Inputs are read read-only; the only
write is ``write_spine`` into its own ``out_root``.

Conventions
-----------
* One SPINE row per (fill, wallet role): trader_tape_events already carries two rows
  per fill (maker and taker).  ``price`` is the token price, ``shares``/``usd`` are
  absolute values, ``y`` is the token settlement or null.
* Dedupe key: ``(wallet, ts_s, condition_id, token_symbol, role, log_index,
  tx_fingerprint)``.  The first occurrence in file order is kept.
* A missing input raises ``FileNotFoundError`` naming the dataset.  Nothing falls
  back to another source.
* Deterministic: no wall clock, no randomness.  ``write_spine`` output is
  byte-identical for identical inputs.
"""

from __future__ import annotations

import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

import polars as pl

from backend import config
from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.research.io import atomic_write_json_indent, sha256_file

BUILDER_VERSION = "edge.spine.v1"

_TAPE_COLUMNS = [
    "wallet", "role", "side", "condition_id", "token_symbol", "match_key", "leg", "league",
    "timestamp", "log_index", "tx_fingerprint", "exec_price", "token_amount", "cost_usd",
    "token_settlement", "settlement_known",
]
_DEDUPE_KEY = ["wallet", "ts_s", "condition_id", "token_symbol", "role", "log_index", "tx_fingerprint"]
_SPINE_SORT = ["ts_s", "tx_fingerprint", "log_index", "role", "wallet", "token_key"]
_MONTH_RE = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _require_file(path: Path, dataset: str) -> Path:
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(
            f"dataset {dataset!r} not found at {path}; see its entry in docs/DATA_REGISTER.md"
        )
    return path


def _tape_path(events_path: Path | None) -> Path:
    raw = config.TRADER_TAPE_EVENTS_PATH if events_path is None else events_path
    return _require_file(Path(raw), "trader_tape_events")


def _lifecycle_path(path: Path | None) -> Path:
    raw = config.LIFECYCLE_PATH if path is None else path
    return _require_file(Path(raw), "match_lifecycle")


def _month_bounds(month: str) -> tuple[int, int]:
    """UTC epoch seconds ``[start, end)`` of a ``YYYY-MM`` month."""

    match = _MONTH_RE.match(month)
    if match is None:
        raise ValueError(f"month must be 'YYYY-MM': {month!r}")
    year, mon = int(match.group(1)), int(match.group(2))
    end_year, end_mon = (year + 1, 1) if mon == 12 else (year, mon + 1)
    start = datetime(year, mon, 1, tzinfo=timezone.utc)
    end = datetime(end_year, end_mon, 1, tzinfo=timezone.utc)
    return int(start.timestamp()), int(end.timestamp())


def _month_expr(col: str) -> pl.Expr:
    """UTC ``YYYY-MM`` of an epoch-seconds column (naive wall clock == UTC here)."""

    return (pl.col(col) * 1_000_000).cast(pl.Datetime("us")).dt.strftime("%Y-%m")


def _check_enums(frame: pl.DataFrame) -> None:
    for col, allowed in (("role", C.ROLES), ("side", C.SIDES), ("token_symbol", C.TOKEN_SYMBOLS)):
        bad = frame.filter(pl.col(col).is_null() | ~pl.col(col).is_in(list(allowed)))
        if bad.height:
            sample = bad[col].unique().to_list()[:5]
            raise ValueError(f"trader_tape_events.{col} must be in {allowed}; found {sample}")


def _write_parquet_atomic(frame: pl.DataFrame, path: Path) -> None:
    """Fixed-settings Parquet written to a sibling temp file, then replaced."""

    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    frame.write_parquet(temporary, compression="zstd", statistics=False)
    os.replace(temporary, path)


# ---------------------------------------------------------------------------
# public API
# ---------------------------------------------------------------------------


def load_spine(events_path: Path | None = None, *, months: Sequence[str] | None = None) -> pl.DataFrame:
    """Read trader_tape_events read-only (default ``backend.config.TRADER_TAPE_EVENTS_PATH``) and return SPINE_SCHEMA rows.

    Dedupe on ``panel.FILL_IDENTITY``; keep maker and taker rows; ``y`` = token_settlement when
    settlement_known else null.  Sorted by (ts_s, tx_fingerprint, log_index, role, wallet).
    ``months`` filters on ``month``.  Missing path -> FileNotFoundError naming the dataset."""

    path = _tape_path(events_path)
    lf = pl.scan_parquet(path).select(_TAPE_COLUMNS)

    wanted: list[str] | None = None
    if months is not None:
        wanted = [str(m) for m in months]
        for month in wanted:
            _month_bounds(month)  # validates the format
        lo = min(_month_bounds(m)[0] for m in wanted)
        hi = max(_month_bounds(m)[1] for m in wanted)
        # Predicate on the raw column so Parquet row-group statistics can skip data.
        lf = lf.filter(pl.col("timestamp").is_between(lo, hi - 1))

    lf = lf.select(
        pl.col("wallet").cast(pl.Utf8),
        pl.col("role").cast(pl.Utf8),
        pl.col("side").cast(pl.Utf8),
        pl.col("condition_id").cast(pl.Utf8),
        pl.col("token_symbol").cast(pl.Utf8),
        pl.col("match_key").cast(pl.Utf8),
        pl.col("leg").cast(pl.Utf8),
        pl.col("league").cast(pl.Utf8),
        pl.col("timestamp").cast(pl.Int64).alias("ts_s"),
        pl.col("log_index").cast(pl.Int32),
        pl.col("tx_fingerprint").cast(pl.UInt64),
        pl.col("exec_price").cast(pl.Float64).alias("price"),
        pl.col("token_amount").abs().cast(pl.Float64).alias("shares"),
        pl.col("cost_usd").abs().cast(pl.Float64).alias("usd"),
        pl.when(pl.col("settlement_known"))
        .then(pl.col("token_settlement").cast(pl.Float64))
        .otherwise(pl.lit(None, dtype=pl.Float64))
        .alias("y"),
    )
    lf = lf.with_columns(
        pl.concat_str([pl.col("condition_id"), pl.col("token_symbol")], separator=":").alias("token_key"),
        _month_expr("ts_s").alias("month"),
    )
    if wanted is not None:
        lf = lf.filter(pl.col("month").is_in(wanted))
    lf = lf.unique(subset=_DEDUPE_KEY, keep="first", maintain_order=True)

    frame = lf.collect(engine="streaming")
    _check_enums(frame)
    frame = frame.sort(_SPINE_SORT)
    return C.conform(frame, C.SPINE_SCHEMA)


def load_lifecycle_frame(path: Path | None = None) -> pl.DataFrame:
    """Read match_lifecycle.parquet read-only (no auto-build) -> [match_key, kickoff_s, end_s]."""

    source = _lifecycle_path(path)
    lf = pl.scan_parquet(source)
    schema = lf.collect_schema()
    for col in ("match_key", "actual_kickoff_utc", "actual_end_utc"):
        if col not in schema:
            raise KeyError(f"match_lifecycle is missing column {col!r} ({source})")
    for col in ("actual_kickoff_utc", "actual_end_utc"):
        dtype = schema[col]
        if not isinstance(dtype, pl.Datetime) or dtype.time_zone != "UTC":
            raise ValueError(f"match_lifecycle.{col} must be a UTC-aware datetime; got {dtype}")
    frame = (
        lf.select(
            pl.col("match_key").cast(pl.Utf8),
            pl.col("actual_kickoff_utc").dt.epoch("s").cast(pl.Int64).alias("kickoff_s"),
            pl.col("actual_end_utc").dt.epoch("s").cast(pl.Int64).alias("end_s"),
        )
        .collect(engine="streaming")
    )
    dupes = frame.filter(pl.col("match_key").is_duplicated())
    if dupes.height:
        raise ValueError(f"match_lifecycle has duplicate match_key rows: {dupes['match_key'].unique().to_list()[:5]}")
    return frame.sort("match_key")


def build_tokens(spine: pl.DataFrame, events_path: Path | None = None) -> pl.DataFrame:
    """TOKENS_SCHEMA, one row per token_key; ``resolved_ts_s`` from the tape ``resolved_ts``."""

    C.check_schema(spine, C.SPINE_SCHEMA)
    base = spine.group_by("token_key").agg(
        pl.col("condition_id").n_unique().alias("_n_cid"),
        pl.col("condition_id").first(),
        pl.col("token_symbol").first(),
        pl.col("match_key").n_unique().alias("_n_match"),
        pl.col("match_key").first(),
        pl.col("leg").n_unique().alias("_n_leg"),
        pl.col("leg").first(),
        pl.col("league").n_unique().alias("_n_league"),
        pl.col("league").first(),
        pl.col("y").n_unique().alias("_n_y"),  # null counts as a value: y must be constant
        pl.col("y").first(),
    )
    for col in ("_n_cid", "_n_match", "_n_leg", "_n_league", "_n_y"):
        bad = base.filter(pl.col(col) > 1)
        if bad.height:
            raise ValueError(f"token attributes not constant within token_key ({col}): {bad['token_key'].to_list()[:5]}")

    path = _tape_path(events_path)
    tape = (
        pl.scan_parquet(path)
        .select("condition_id", "token_symbol", "resolved_ts")
        .group_by(["condition_id", "token_symbol"])
        .agg(
            pl.col("resolved_ts").drop_nulls().n_unique().alias("_n_resolved"),
            pl.col("resolved_ts").drop_nulls().first().alias("resolved_ts_s"),
        )
        .collect(engine="streaming")
    )
    bad_resolved = tape.filter(pl.col("_n_resolved") > 1)
    if bad_resolved.height:
        raise ValueError("tape resolved_ts is not constant within a token")

    joined = base.join(
        tape.select("condition_id", "token_symbol", "resolved_ts_s"),
        on=["condition_id", "token_symbol"],
        how="left",
    )
    out = joined.with_columns(
        pl.col("y").is_not_null().alias("resolved"),
    ).with_columns(
        pl.when(pl.col("resolved")).then(pl.col("resolved_ts_s")).otherwise(None).alias("resolved_ts_s"),
    )
    out = out.select(
        pl.col("token_key"),
        pl.col("condition_id"),
        pl.col("token_symbol"),
        pl.col("match_key"),
        pl.col("leg"),
        pl.col("league"),
        pl.col("y"),
        pl.col("resolved"),
        pl.col("resolved_ts_s"),
    ).sort("token_key")
    return C.conform(out, C.TOKENS_SCHEMA)


def build_matches(spine: pl.DataFrame, lifecycle: pl.DataFrame) -> pl.DataFrame:
    """MATCHES_SCHEMA; no lifecycle row -> kickoff_s/end_s null and lifecycle_status 'unknown'."""

    C.check_schema(spine, C.SPINE_SCHEMA)
    for col in ("match_key", "kickoff_s", "end_s"):
        if col not in lifecycle.columns:
            raise KeyError(f"lifecycle frame is missing column {col!r}")

    fills = spine.group_by("match_key").agg(
        pl.col("league").n_unique().alias("_n_league"),
        pl.col("league").first(),
        pl.col("ts_s").min().alias("first_ts_s"),
    )
    bad = fills.filter(pl.col("_n_league") > 1)
    if bad.height:
        raise ValueError(f"league not constant within match_key: {bad['match_key'].to_list()[:5]}")

    life = lifecycle.select(
        pl.col("match_key").cast(pl.Utf8),
        pl.col("kickoff_s").cast(pl.Int64),
        pl.col("end_s").cast(pl.Int64),
    )
    joined = fills.join(life, on="match_key", how="left")
    # observed only when both wallclock instants exist; otherwise both are null (never partial).
    observed = pl.col("kickoff_s").is_not_null() & pl.col("end_s").is_not_null()
    out = joined.with_columns(
        pl.when(observed).then(pl.col("kickoff_s")).otherwise(None).alias("kickoff_s"),
        pl.when(observed).then(pl.col("end_s")).otherwise(None).alias("end_s"),
        pl.when(observed).then(pl.lit("observed")).otherwise(pl.lit("unknown")).alias("lifecycle_status"),
        pl.when(observed)
        .then(_month_expr("kickoff_s"))
        .otherwise(_month_expr("first_ts_s"))
        .alias("month"),
    )
    return C.conform(out.sort("match_key"), C.MATCHES_SCHEMA)


def last_print_asof(spine: pl.DataFrame, queries: pl.DataFrame) -> pl.DataFrame:
    """LAST_PRINT_SCHEMA for each QUERY row: the last trade on the token with fill ts < ts_s.

    One print per fill (taker rows only, so a fill is not counted twice); the price is the
    token price.  No prior print -> nulls with print_null_reason 'no_prior_print'.  Output
    row order equals query order."""

    C.check_schema(spine, C.SPINE_SCHEMA)
    for col in ("token_key", "ts_s"):
        if col not in queries.columns:
            raise KeyError(f"queries are missing column {col!r}")
    q = queries.select(pl.col("token_key").cast(pl.Utf8), pl.col("ts_s").cast(pl.Int64))
    if q.null_count().row(0) != (0, 0):
        raise ValueError("queries must not contain null token_key or ts_s")

    # Ties inside one second: the print with the highest log_index is the last one.
    prints = (
        spine.filter(pl.col("role") == "taker")
        .select("token_key", "ts_s", "log_index", "price")
        .sort(["token_key", "ts_s", "log_index"])
        .unique(subset=["token_key", "ts_s"], keep="last", maintain_order=True)
        .select(
            "token_key",
            pl.col("ts_s").alias("print_ts_s"),
            pl.col("price").alias("last_price"),
        )
        .sort("print_ts_s")
    )
    # strictly before ts_s  <=>  print_ts_s <= ts_s - 1 (integer seconds)
    left = (
        q.with_row_index("_qi")
        .with_columns((pl.col("ts_s") - 1).alias("_asof"))
        .sort("_asof")
    )
    joined = left.join_asof(
        prints,
        left_on="_asof",
        right_on="print_ts_s",
        by="token_key",
        strategy="backward",
        # both sides are sorted on the as-of key above; polars cannot verify it with `by`
        check_sortedness=False,
    )
    out = joined.sort("_qi").with_columns(
        pl.col("print_ts_s").alias("last_print_ts_s"),
        pl.when(pl.col("last_price").is_null())
        .then(pl.lit("no_prior_print"))
        .otherwise(pl.lit(None, dtype=pl.Utf8))
        .alias("print_null_reason"),
    )
    return C.conform(out, C.LAST_PRINT_SCHEMA)


def reconcile(spine: pl.DataFrame, events_path: Path | None = None) -> dict[str, Any]:
    """Counts that tie the spine to trader_tape_events: rows, fills, unresolved rows/tokens, duplicates dropped.

    Tape counts are computed on the whole tape; ``spine_equals_tape_keys`` is only
    expected to hold for an unfiltered spine (no ``months``)."""

    C.check_schema(spine, C.SPINE_SCHEMA)
    path = _tape_path(events_path)
    tape = pl.scan_parquet(path)
    tape_rows = tape.select(pl.len()).collect(engine="streaming").item()
    tape_fills = tape.filter(pl.col("role") == "taker").select(pl.len()).collect(engine="streaming").item()
    tape_keys = (
        tape.select(
            pl.col("wallet").cast(pl.Utf8),
            pl.col("timestamp").cast(pl.Int64).alias("ts_s"),
            pl.col("condition_id").cast(pl.Utf8),
            pl.col("token_symbol").cast(pl.Utf8),
            pl.col("role").cast(pl.Utf8),
            pl.col("log_index").cast(pl.Int32),
            pl.col("tx_fingerprint").cast(pl.UInt64),
        )
        .unique(subset=_DEDUPE_KEY)
        .select(pl.len())
        .collect(engine="streaming")
        .item()
    )
    unresolved = spine.filter(pl.col("y").is_null())
    return {
        "tape_rows": int(tape_rows),
        "tape_fills": int(tape_fills),
        "tape_dedupe_keys": int(tape_keys),
        "duplicates_dropped": int(tape_rows - tape_keys),
        "spine_rows": spine.height,
        "spine_fills": spine.filter(pl.col("role") == "taker").height,
        "spine_tokens": spine["token_key"].n_unique(),
        "spine_matches": spine["match_key"].n_unique(),
        "unresolved_rows": unresolved.height,
        "unresolved_tokens": unresolved["token_key"].n_unique(),
        "spine_equals_tape_keys": spine.height == tape_keys,
    }


def write_spine(out_root: Path, *, events_path: Path | None = None, lifecycle_path: Path | None = None) -> dict[str, Any]:
    """Build and write spine.parquet, tokens.parquet, matches.parquet and manifest.json under
    ``out_root/<version[7:23]>/`` atomically; return the manifest (version, counts, digests).
    Rebuilding from the same inputs is byte-identical."""

    events = _tape_path(events_path)
    lifecycle = _lifecycle_path(lifecycle_path)
    tape_sha = sha256_file(events)
    life_sha = sha256_file(lifecycle)
    version = C.layer_version(
        "spine",
        builder_version=BUILDER_VERSION,
        inputs={"trader_tape_events": f"sha256:{tape_sha}", "match_lifecycle": f"sha256:{life_sha}"},
    )
    out_dir = Path(out_root) / version[7:23]

    spine = load_spine(events)
    lifecycle_frame = load_lifecycle_frame(lifecycle)
    tokens = build_tokens(spine, events)
    matches = build_matches(spine, lifecycle_frame)
    counts = reconcile(spine, events)
    counts["matches_observed"] = matches.filter(pl.col("lifecycle_status") == "observed").height
    counts["matches_unknown"] = matches.filter(pl.col("lifecycle_status") == "unknown").height
    counts["tokens"] = tokens.height

    outputs: dict[str, Any] = {}
    for name, frame in (("spine.parquet", spine), ("tokens.parquet", tokens), ("matches.parquet", matches)):
        target = out_dir / name
        _write_parquet_atomic(frame, target)
        outputs[name] = {"rows": frame.height, "sha256": sha256_file(target)}

    manifest: dict[str, Any] = {
        "version": version,
        "layer": "spine",
        "builder_version": BUILDER_VERSION,
        "contracts_version": C.CONTRACTS_VERSION,
        "inputs": {
            "trader_tape_events": {"file": events.name, "sha256": tape_sha},
            "match_lifecycle": {"file": lifecycle.name, "sha256": life_sha},
        },
        "counts": counts,
        "outputs": outputs,
    }
    atomic_write_json_indent(out_dir / "manifest.json", manifest)
    return manifest


# ---------------------------------------------------------------------------
# Edge v2 addition (roadmap 2026-12-15, DESIGN_V2 §2).  Stub in F1-S.
# ---------------------------------------------------------------------------


def match_leg_prices_asof(
    queries: pl.DataFrame,
    *,
    tokens: pl.DataFrame | None = None,
    prints: pl.DataFrame | None = None,
    quotes_fn: Any = None,
) -> pl.DataFrame:
    """For queries (match_key, ts_s): YES price of each leg (home, draw, away) at ts_s.

    Per leg the price is the book mid when the book is ``fresh`` (``book_age_s <= C.FRESH_BOOK_S``)
    or ``quiet`` (older, but no taker print on the token after the snapshot, age
    ``<= C.BOOK_QUIET_MAX_S``; ``book.book_state_expr``), else the last print strictly before ts_s on
    that leg's YES token (``last_print_asof``), else null with source ``none``.
    ``source_<leg>`` is one of ``book_mid`` (fresh) | ``book_mid_quiet`` (quiet) | ``last_print`` | ``none``.
    ``max_age_s`` is the largest age in seconds over the three legs (book age or print age), null if
    any leg price is null.  Output rows follow query order; no value is interpolated or defaulted to 0.

    Keyword-only seams (defaults read the real data lazily):
    ``tokens``: TOKENS_SCHEMA frame; ``prints``: SPINE_SCHEMA frame for last prints;
    ``quotes_fn(queries[token_key, ts_s]) -> BOOK_QUOTE_SCHEMA`` with one row per query, same order
    (the default binds ``book.quotes_asof`` with ``max_age_s=C.BOOK_QUIET_MAX_S``).
    More than one YES token for one (match_key, leg) raises ValueError (no guessing).
    """

    from backend.data.copy_trade.edge import book as _book

    legs_order = ("home", "draw", "away")
    schema: C.Schema = {
        "match_key": pl.Utf8,
        "ts_s": pl.Int64,
        "p_home": pl.Float64,
        "p_draw": pl.Float64,
        "p_away": pl.Float64,
        "source_home": pl.Utf8,
        "source_draw": pl.Utf8,
        "source_away": pl.Utf8,
        "max_age_s": pl.Float64,
    }

    for col in ("match_key", "ts_s"):
        if col not in queries.columns:
            raise KeyError(f"queries are missing column {col!r}")
    q = queries.select(pl.col("match_key").cast(pl.Utf8), pl.col("ts_s").cast(pl.Int64))
    if q.null_count().row(0) != (0, 0):
        raise ValueError("queries must not contain null match_key or ts_s")
    q = q.with_row_index("_qi")

    if tokens is None or prints is None:
        spine = load_spine()
        if tokens is None:
            tokens = build_tokens(spine)
        if prints is None:
            prints = spine
    C.check_schema(tokens, C.TOKENS_SCHEMA)
    C.check_schema(prints, C.SPINE_SCHEMA)

    yes = (
        tokens.filter((pl.col("token_symbol") == "YES") & pl.col("leg").is_in(list(legs_order)))
        .select("match_key", "leg", "token_key")
        .unique()
    )
    dupes = yes.group_by(["match_key", "leg"]).len().filter(pl.col("len") > 1)
    if dupes.height:
        raise ValueError(f"more than one YES token for a match leg: {dupes.head(5).to_dicts()}")

    if quotes_fn is None:
        token_map = _book.map_tokens(tokens)

        def quotes_fn(qq: pl.DataFrame) -> pl.DataFrame:
            return _book.quotes_asof(qq, token_map=token_map, max_age_s=C.BOOK_QUIET_MAX_S)

    out = q
    for leg in legs_order:
        legmap = yes.filter(pl.col("leg") == leg).select("match_key", "token_key")
        sub = (
            q.join(legmap, on="match_key", how="left")
            .filter(pl.col("token_key").is_not_null())
            .select("_qi", "token_key", "ts_s")
        )
        if sub.height:
            qq = sub.select("token_key", "ts_s")
            bq = quotes_fn(qq)
            C.check_schema(bq, C.BOOK_QUOTE_SCHEMA)
            if (
                bq.height != qq.height
                or not (bq["token_key"] == qq["token_key"]).all()
                or not (bq["ts_s"] == qq["ts_s"]).all()
            ):
                raise ValueError("quotes_fn must return one BOOK_QUOTE_SCHEMA row per query, in query order")
            lp = last_print_asof(prints, qq)
            part = pl.DataFrame(
                {
                    "_qi": sub["_qi"],
                    "ts_s": sub["ts_s"],
                    "book_mid": bq["mid"].cast(pl.Float64),
                    "book_age_s": bq["book_age_s"].cast(pl.Float64),
                    "last_price": lp["last_price"],
                    "last_print_ts_s": lp["last_print_ts_s"],
                }
            )
            # Quiet-book rule: book state at ts_s from the snapshot time and the last taker print
            # strictly before ts_s (same classification as book.book_state_expr everywhere else).
            part = part.with_columns(
                (pl.col("ts_s").cast(pl.Float64) - pl.col("book_age_s")).alias("_book_ts_s"),
            ).with_columns(
                _book.book_state_expr("ts_s", "_book_ts_s", "last_print_ts_s").alias("_state"),
            )
            has_mid = pl.col("book_mid").is_not_null()
            fresh = (has_mid & (pl.col("_state") == "fresh")).fill_null(False)
            quiet = (has_mid & (pl.col("_state") == "quiet")).fill_null(False)
            usable = fresh | quiet
            has_print = pl.col("last_price").is_not_null()
            part = part.select(
                "_qi",
                pl.when(usable)
                .then(pl.col("book_mid"))
                .when(has_print)
                .then(pl.col("last_price"))
                .otherwise(None)
                .cast(pl.Float64)
                .alias(f"p_{leg}"),
                pl.when(fresh)
                .then(pl.lit("book_mid"))
                .when(quiet)
                .then(pl.lit("book_mid_quiet"))
                .when(has_print)
                .then(pl.lit("last_print"))
                .otherwise(pl.lit("none"))
                .alias(f"source_{leg}"),
                pl.when(usable)
                .then(pl.col("book_age_s"))
                .when(has_print)
                .then((pl.col("ts_s") - pl.col("last_print_ts_s")).cast(pl.Float64))
                .otherwise(None)
                .cast(pl.Float64)
                .alias(f"age_{leg}"),
            )
            out = out.join(part, on="_qi", how="left")
        else:
            out = out.with_columns(
                pl.lit(None, dtype=pl.Float64).alias(f"p_{leg}"),
                pl.lit(None, dtype=pl.Utf8).alias(f"source_{leg}"),
                pl.lit(None, dtype=pl.Float64).alias(f"age_{leg}"),
            )

    all_priced = pl.all_horizontal([pl.col(f"p_{leg}").is_not_null() for leg in legs_order])
    out = out.with_columns(
        *[pl.col(f"source_{leg}").fill_null("none") for leg in legs_order],
        pl.when(all_priced)
        .then(pl.max_horizontal([pl.col(f"age_{leg}") for leg in legs_order]))
        .otherwise(None)
        .cast(pl.Float64)
        .alias("max_age_s"),
    )
    res = out.sort("_qi").select(*schema)
    return C.conform(res, schema)
