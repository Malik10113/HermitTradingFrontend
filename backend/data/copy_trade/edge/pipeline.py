"""Layer pipeline (G1P): month-by-month facade over the merged edge layers.

Composes ``spine`` (L0 fills), ``book`` (L0 order book), ``match_events`` (ESPN),
``grid`` (decision grid), ``target`` (edge rows), ``harness`` (CI, power),
``baselines`` and the frozen ``contracts``.  Nothing here re-implements a layer:
the module only chooses months, windows the inputs and writes the results.

Layout under ``base_dir`` (``out_root``)::

    spine/<ver16>/month=YYYY-MM.parquet   full SPINE_SCHEMA, one partition per month
    tokens.parquet, matches.parquet, token_map.parquet
    manifest.json                          versions, inputs, per-month counts
    grid/<variant>/<ver16>/month=YYYY-MM.parquet

Conventions
-----------
* Month-by-month: a call loads at most three spine partitions (previous, the
  month, next), projected to taker prints for as-of lookups.
* **As-of semantics.** ``spine.last_print_asof`` is strictly before its query
  instant.  "The price as of time X" is therefore the query ``ts_s = X``: every
  print with ``ts_s < X`` counts, a print at exactly ``X`` does not.
* **Lookback window.** A last print is searched in the previous, current and
  next months only.  When the search finds nothing and the previous month exists
  in the tape, the result is ``outside_coverage`` rather than ``no_prior_print``,
  because an earlier print cannot be ruled out.  ``no_prior_print`` is reported
  only when the previous month is absent from the tape altogether.
* **Outcome guard.** Anything that reads settlement ``y`` (edge rows, reference
  metrics) goes through ``_guard``: a month in ``C.TEST_MONTHS`` or
  ``C.EXCLUDED_MONTHS`` raises ``PermissionError`` unless a ``RevealRecord``
  whose ``split`` equals that month is passed.  R1 never passes one.
* Missing values are null with a reason from ``C.NULL_REASONS``; the JSON
  summaries print ``"not_available"`` where a number could not be computed.
* Deterministic: no wall clock in any output; the only randomness is the seeds
  already fixed in ``contracts``.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence

import polars as pl

from backend import config
from backend.data.copy_trade.edge import baselines as B
from backend.data.copy_trade.edge import book as BK
from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge import grid as G
from backend.data.copy_trade.edge import harness as H
from backend.data.copy_trade.edge import match_events as ME
from backend.data.copy_trade.edge import spine as S
from backend.data.copy_trade.edge import target as T
from backend.data.copy_trade.research.io import atomic_write_json_indent, sha256_file

BUILDER_VERSION = "edge.pipeline.v1"
GRID_VARIANTS = ("base60", "base60_dense")
NOT_AVAILABLE = "not_available"

_MONTH_RE = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")
_BASE_TABLES = ("tokens.parquet", "matches.parquet", "token_map.parquet")
_ACTED_SCHEMA: dict[str, pl.DataType] = {
    "token_key": pl.Utf8,
    "match_key": pl.Utf8,
    "ts_s": pl.Int64,
    "phase": pl.Utf8,
    "m": pl.Float64,
    "a": pl.Float64,
    "fee": pl.Float64,
    "q": pl.Float64,
    "net_edge_est": pl.Float64,
    "edge_settle": pl.Float64,
    "weight": pl.Float64,
    "acted": pl.Boolean,
}
_PAIR_SCHEMA: dict[str, pl.DataType] = {
    "token_key": pl.Utf8,
    "ts_s": pl.Int64,
    "source_ts_s": pl.Int64,
    "rnd_edge": pl.Float64,
    "match_key": pl.Utf8,
    "acted_edge": pl.Float64,
    "diff": pl.Float64,
}


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------


def _check_month(month: str) -> str:
    if not isinstance(month, str) or not _MONTH_RE.match(month):
        raise ValueError(f"month must be 'YYYY-MM': {month!r}")
    return month


def _shift(month: str, k: int) -> str:
    _check_month(month)
    idx = int(month[:4]) * 12 + (int(month[5:7]) - 1) + k
    return f"{idx // 12:04d}-{idx % 12 + 1:02d}"


def _month_start_s(month: str) -> int:
    _check_month(month)
    return int(datetime(int(month[:4]), int(month[5:7]), 1, tzinfo=timezone.utc).timestamp())


def _guard(months: Iterable[str], reveal: C.RevealRecord | None = None) -> None:
    """Raise ``PermissionError`` for outcome access to a held-out month without a reveal."""

    for month in months:
        if month in C.TEST_MONTHS or month in C.EXCLUDED_MONTHS:
            if reveal is None or reveal.split != month:
                raise PermissionError(
                    f"outcome access to held-out month {month} needs a RevealRecord with split={month!r}"
                )


def _require_file(path: Path, dataset: str) -> Path:
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(f"dataset {dataset!r} not found at {path}; see docs/DATA_REGISTER.md")
    return path


def _write_parquet_atomic(frame: pl.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    frame.write_parquet(tmp, compression="zstd", statistics=False)
    os.replace(tmp, path)


def _read_manifest(base_dir: Path) -> dict[str, Any]:
    path = Path(base_dir) / "manifest.json"
    if not path.is_file():
        raise FileNotFoundError(f"base layer manifest missing: {path}; run the 'base' step first")
    return json.loads(path.read_text(encoding="utf-8"))


def _read_table(path: Path, schema: C.Schema) -> pl.DataFrame:
    if not Path(path).is_file():
        raise FileNotFoundError(f"base layer table missing: {path}; run the 'base' step first")
    frame = pl.read_parquet(path)
    C.check_schema(frame, schema)
    return frame


def _read_partition(base_dir: Path, manifest: dict[str, Any], month: str) -> pl.DataFrame:
    path = Path(base_dir) / "spine" / manifest["spine_ver16"] / f"month={month}.parquet"
    if not path.is_file():
        raise FileNotFoundError(f"spine partition for {month} missing: {path}")
    frame = pl.read_parquet(path)
    C.check_schema(frame, C.SPINE_SCHEMA)
    return frame


def load_spine_months(base_dir: Path, months: Sequence[str]) -> pl.DataFrame:
    """Concatenate spine partitions for ``months`` (in the order given, sorted by month)."""

    manifest = _read_manifest(Path(base_dir))
    ordered = sorted({_check_month(m) for m in months})
    if not ordered:
        return C.empty_frame(C.SPINE_SCHEMA)
    return pl.concat([_read_partition(Path(base_dir), manifest, m) for m in ordered])


def _window(base_dir: Path, manifest: dict[str, Any], month: str) -> tuple[pl.DataFrame, dict[str, Any]]:
    """Taker prints of previous, current and next month, plus coverage flags."""

    written = set(manifest["months"])
    tape = set(manifest["tape_months"])
    if month not in written:
        raise FileNotFoundError(f"month {month} is not in the base layer (written: {sorted(written)})")
    prev, nxt = _shift(month, -1), _shift(month, 1)
    loaded = [m for m in (prev, month, nxt) if m in written]
    prints = pl.concat(
        [_read_partition(Path(base_dir), manifest, m).filter(pl.col("role") == "taker") for m in loaded]
    )
    cov = {
        "prev_in_tape": prev in tape,
        "next_in_tape": nxt in tape,
        "next_loaded": nxt in written,
        "next_start_s": _month_start_s(nxt),
    }
    return prints, cov


def _last_prints(prints: pl.DataFrame, cov: dict[str, Any], queries: pl.DataFrame) -> pl.DataFrame:
    """LAST_PRINT rows aligned with ``queries`` (token_key, ts_s); query order is kept.

    Nulls carry a reason.  See the module docstring for the lookback rule.
    """

    res = S.last_print_asof(prints, queries.select(pl.col("token_key"), pl.col("ts_s")))
    lost_flag = cov["next_in_tape"] and not cov["next_loaded"]
    lost = (pl.col("ts_s") >= cov["next_start_s"]) if lost_flag else pl.lit(False)
    not_found = pl.col("last_price").is_null()
    out = res.with_columns(
        pl.when(lost).then(pl.lit(None, dtype=pl.Float64)).otherwise(pl.col("last_price")).alias("last_price"),
        pl.when(lost).then(pl.lit(None, dtype=pl.Int64)).otherwise(pl.col("last_print_ts_s")).alias("last_print_ts_s"),
        pl.when(lost)
        .then(pl.lit("outside_coverage"))
        .when(not_found & pl.lit(bool(cov["prev_in_tape"])))
        .then(pl.lit("outside_coverage"))
        .when(not_found)
        .then(pl.lit("no_prior_print"))
        .otherwise(pl.lit(None, dtype=pl.Utf8))
        .alias("print_null_reason"),
    )
    return C.conform(out, C.LAST_PRINT_SCHEMA)


def _decisions(decisions: pl.DataFrame) -> pl.DataFrame:
    for col in ("token_key", "match_key", "ts_s"):
        if col not in decisions.columns:
            raise KeyError(f"decisions are missing column {col!r}")
    d = decisions.select(
        pl.col("token_key").cast(pl.Utf8),
        pl.col("match_key").cast(pl.Utf8),
        pl.col("ts_s").cast(pl.Int64),
    )
    if d.null_count().row(0) != (0, 0, 0):
        raise ValueError("decisions must not contain nulls in token_key, match_key or ts_s")
    if d.height and d.select(["token_key", "ts_s"]).is_duplicated().any():
        raise ValueError("decisions must be unique per (token_key, ts_s)")
    return d


def _stat(frame: pl.DataFrame, value_col: str, *, weight_col: str | None = None) -> dict[str, Any]:
    """Cluster-bootstrap mean (clusters = match_key) as a JSON-safe block."""

    kept = frame.select(
        pl.col("match_key"),
        pl.col(value_col).cast(pl.Float64),
        *( [pl.col(weight_col).cast(pl.Float64)] if weight_col else [] ),
    ).drop_nulls()
    if kept.height == 0:
        return {"mean": NOT_AVAILABLE, "lo": NOT_AVAILABLE, "hi": NOT_AVAILABLE, "n_matches": 0, "n_rows": 0}
    ci = H.cluster_bootstrap(
        kept, value_col, cluster_col="match_key", weight_col=weight_col, n_boot=C.BOOTSTRAP_N, seed=C.SEED
    )
    return {
        "mean": _num(ci.mean),
        "lo": _num(ci.lo),
        "hi": _num(ci.hi),
        "n_matches": int(ci.n_clusters),
        "n_rows": int(ci.n_rows),
    }


def _num(value: Any) -> Any:
    """Float that is finite, else ``"not_available"``; ``None`` is never 0."""

    if value is None:
        return NOT_AVAILABLE
    if isinstance(value, bool):
        return value
    if isinstance(value, float) and not math.isfinite(value):
        return NOT_AVAILABLE
    return value


def _json_safe(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {str(k): _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_json_safe(v) for v in obj]
    if obj is None:
        return NOT_AVAILABLE
    if isinstance(obj, float):
        return _num(obj)
    return obj


# ---------------------------------------------------------------------------
# 1. base layer
# ---------------------------------------------------------------------------


def _tape_months(events: Path) -> list[str]:
    frame = (
        pl.scan_parquet(events)
        .select(((pl.col("timestamp").cast(pl.Int64) * 1_000_000).cast(pl.Datetime("us")).dt.strftime("%Y-%m")).alias("m"))
        .unique()
        .collect(engine="streaming")
    )
    return sorted(frame["m"].drop_nulls().to_list())


def build_base(
    out_root: Path,
    *,
    events_path: Path | None = None,
    lifecycle_path: Path | None = None,
    match_events_path: Path | None = None,
    fixture_map_path: Path | None = None,
    books_dir: Path | None = None,
    months: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Write spine partitions, tokens, matches, the book token map and ``manifest.json``.

    Per month the spine is loaded with ``spine.load_spine(months=[m])`` and written as
    ``spine/<ver16>/month=YYYY-MM.parquet``; an existing partition of the same version is
    reused.  Tokens and matches are built per month and merged (first month wins, months
    in ascending order), so a match of unknown kickoff keeps the month of its first fill.
    ``months`` restricts the build; neighbouring months outside it are then unloaded.
    """

    out = Path(out_root)
    tape = _require_file(Path(events_path or config.TRADER_TAPE_EVENTS_PATH), "trader_tape_events")
    life = _require_file(Path(lifecycle_path or config.LIFECYCLE_PATH), "match_lifecycle")
    mev = _require_file(Path(match_events_path or config.MATCH_EVENTS), "match_events")
    fmap = _require_file(Path(fixture_map_path or config.FIXTURE_MAP), "espn_fixture_map")
    books = Path(books_dir or config.BOOKS_DIR)
    markets = Path(config.MARKETS)

    tape_sha = sha256_file(tape)
    life_sha = sha256_file(life)
    spine_version = C.layer_version(
        "spine",
        builder_version=S.BUILDER_VERSION,
        inputs={"trader_tape_events": f"sha256:{tape_sha}", "match_lifecycle": f"sha256:{life_sha}"},
    )
    ver16 = spine_version[7:23]

    tape_months = _tape_months(tape)
    selected = sorted({_check_month(m) for m in months}) if months else list(tape_months)
    unknown = [m for m in selected if m not in tape_months]
    if unknown:
        raise ValueError(f"months not present in trader_tape_events: {unknown}")

    base_version = C.layer_version(
        "base",
        builder_version=BUILDER_VERSION,
        inputs={"spine": spine_version},
        params={"months": selected, "spine_builder": S.BUILDER_VERSION, "book_builder": BK.BUILDER_VERSION},
    )

    lifecycle = S.load_lifecycle_frame(life)
    token_parts: list[pl.DataFrame] = []
    match_parts: list[pl.DataFrame] = []
    per_month: dict[str, dict[str, int]] = {}
    for month in selected:
        part = out / "spine" / ver16 / f"month={month}.parquet"
        if part.is_file():
            spine_m = pl.read_parquet(part)
            C.check_schema(spine_m, C.SPINE_SCHEMA)
        else:
            spine_m = S.load_spine(tape, months=[month])
            _write_parquet_atomic(spine_m, part)
        token_parts.append(S.build_tokens(spine_m, tape))
        match_parts.append(S.build_matches(spine_m, lifecycle))
        per_month[month] = {
            "spine_rows": spine_m.height,
            "taker_fills": spine_m.filter(pl.col("role") == "taker").height,
            "tokens_in_month": spine_m["token_key"].n_unique(),
            "matches_in_month": spine_m["match_key"].n_unique(),
        }
        del spine_m

    tokens = (
        pl.concat(token_parts)
        .unique(subset=["token_key"], keep="first", maintain_order=True)
        .sort("token_key")
    )
    tokens = C.conform(tokens, C.TOKENS_SCHEMA)
    matches = (
        pl.concat(match_parts)
        .unique(subset=["match_key"], keep="first", maintain_order=True)
        .sort("match_key")
    )
    matches = C.conform(matches, C.MATCHES_SCHEMA)
    token_map = BK.map_tokens(tokens, books_dir=books)
    C.check_schema(token_map, BK.TOKEN_MAP_SCHEMA)

    _write_parquet_atomic(tokens, out / "tokens.parquet")
    _write_parquet_atomic(matches, out / "matches.parquet")
    _write_parquet_atomic(token_map, out / "token_map.parquet")

    manifest: dict[str, Any] = {
        "version": base_version,
        "layer": "base",
        "builder_version": BUILDER_VERSION,
        "contracts_version": C.CONTRACTS_VERSION,
        "spine_version": spine_version,
        "spine_ver16": ver16,
        "months": selected,
        "tape_months": tape_months,
        "inputs": {
            "trader_tape_events": {"path": str(tape), "sha256": tape_sha},
            "match_lifecycle": {"path": str(life), "sha256": life_sha},
            "match_events": {"path": str(mev), "sha256": sha256_file(mev)},
            "fixture_map": {"path": str(fmap), "sha256": sha256_file(fmap)},
            "markets": {"path": str(markets)},
        },
        "books_dir": str(books),
        "counts": {
            "per_month": per_month,
            "tokens": tokens.height,
            "tokens_unresolved": tokens.filter(~pl.col("resolved")).height,
            "matches": matches.height,
            "matches_observed": matches.filter(pl.col("lifecycle_status") == "observed").height,
            "matches_without_lifecycle": matches.filter(pl.col("lifecycle_status") == "unknown").height,
            "token_map_rows": token_map.height,
            "token_map_tokens": token_map["token_key"].n_unique() if token_map.height else 0,
        },
        "outputs": {name: sha256_file(out / name) for name in _BASE_TABLES},
    }
    atomic_write_json_indent(out / "manifest.json", manifest)
    return manifest


# ---------------------------------------------------------------------------
# 2. grids
# ---------------------------------------------------------------------------


def _grid_version(manifest: dict[str, Any], variant: str, extra_digest: str | None) -> str:
    return C.layer_version(
        "grid",
        builder_version=f"{G.BUILDER_VERSION}+{BUILDER_VERSION}",
        inputs={"base": manifest["version"], "match_events": f"sha256:{manifest['inputs']['match_events']['sha256']}"},
        params={
            "variant": variant,
            "start_before_s": C.PREMATCH_GRID_START_S,
            "price_move_threshold": C.PRICE_MOVE_TRIGGER_ABS,
            "price_move_window_s": C.PRICE_MOVE_WINDOW_S,
            "espn_lag_s": C.ESPN_OBSERVATION_LAG_S,
            "net_disallowed_goals": ME.NET_DISALLOWED_GOALS,
            "extra_triggers": extra_digest,
        },
    )


def build_grid_month(
    base_dir: Path,
    month: str,
    *,
    variant: str,
    extra_triggers: pl.DataFrame | None = None,
) -> pl.DataFrame:
    """GRID_SCHEMA rows of the matches whose kickoff month is ``month``.

    ``base60``: 60 s instants only.  ``base60_dense``: adds kickoff, ESPN event
    (goal / red card / VAR / penalty), price-move triggers (computed on the previous
    and the current month's prints) and ``extra_triggers`` (TRIGGER_SCHEMA).  Grid
    months are match months; no outcome is read, so test months may be built.
    """

    if variant not in GRID_VARIANTS:
        raise ValueError(f"variant must be one of {GRID_VARIANTS}: {variant!r}")
    _check_month(month)
    base = Path(base_dir)
    manifest = _read_manifest(base)
    tokens = _read_table(base / "tokens.parquet", C.TOKENS_SCHEMA)
    matches = _read_table(base / "matches.parquet", C.MATCHES_SCHEMA).filter(pl.col("month") == month)
    empty_triggers = C.empty_frame(C.TRIGGER_SCHEMA)
    if matches.height == 0:
        return C.empty_frame(C.GRID_SCHEMA)
    if variant == "base60":
        frame = G.build_grid(tokens, matches, empty_triggers, dense=False)
        return C.conform(frame, C.GRID_SCHEMA)

    keys = matches["match_key"].to_list()
    parts = [G.kickoff_triggers(matches)]
    events = ME.load_match_events(Path(manifest["inputs"]["match_events"]["path"]), lag_s=C.ESPN_OBSERVATION_LAG_S)
    events = events.filter(pl.col("match_key").is_in(keys))
    if events.height:
        parts.append(ME.event_triggers(events))
    # Price moves are read from prints of the previous and the current month: a grid
    # instant of a match can precede its kickoff month boundary by up to 6 h.
    written = set(manifest["months"])
    window_months = [m for m in (_shift(month, -1), month) if m in written]
    moves = G.price_move_triggers(load_spine_months(base, window_months))
    parts.append(moves.filter(pl.col("match_key").is_in(keys)))
    if extra_triggers is not None:
        parts.append(C.conform(extra_triggers, C.TRIGGER_SCHEMA))
    triggers = C.conform(pl.concat(parts), C.TRIGGER_SCHEMA)
    frame = G.build_grid(tokens, matches, triggers, dense=True)
    return C.conform(frame, C.GRID_SCHEMA)


def write_grid_month(
    base_dir: Path,
    month: str,
    *,
    variant: str,
    extra_triggers: pl.DataFrame | None = None,
) -> dict[str, Any]:
    """Write ``grid/<variant>/<ver16>/month=YYYY-MM.parquet`` unless it already exists.

    Returns ``{path, version, rows, built}``; ``built`` is False when the partition was reused.
    """

    base = Path(base_dir)
    manifest = _read_manifest(base)
    extra_digest = C.frame_digest(C.conform(extra_triggers, C.TRIGGER_SCHEMA)) if extra_triggers is not None else None
    version = _grid_version(manifest, variant, extra_digest)
    path = base / "grid" / variant / version[7:23] / f"month={month}.parquet"
    if path.is_file():
        existing = pl.read_parquet(path)
        return {"path": str(path), "version": version, "rows": existing.height, "built": False}
    frame = build_grid_month(base, month, variant=variant, extra_triggers=extra_triggers)
    _write_parquet_atomic(frame, path)
    return {"path": str(path), "version": version, "rows": frame.height, "built": True}


# ---------------------------------------------------------------------------
# 3. edge rows, state prints
# ---------------------------------------------------------------------------


def edge_rows_month(
    base_dir: Path,
    month: str,
    decisions: pl.DataFrame,
    *,
    delay_s: int = C.DELAY_PRIMARY_S,
    reveal: C.RevealRecord | None = None,
) -> pl.DataFrame:
    """EDGE_ROW_SCHEMA for ``decisions`` (token_key, match_key, ts_s) of match month ``month``.

    Book fills are read at ``ts + delay_s``; last prints at ``ts + delay_s``, ``ts + 900`` and
    the match kickoff (``< kickoff``).  Outcome-dependent: guarded by ``month`` (and the
    decisions' ``month`` column when present).  ``reveal`` must name ``month`` as its split.
    """

    _guard([month], reveal)
    d = _decisions(decisions)
    if "month" in decisions.columns:
        _guard(decisions["month"].drop_nulls().unique().to_list(), reveal)
    if d.height == 0:
        return C.empty_frame(C.EDGE_ROW_SCHEMA)

    base = Path(base_dir)
    manifest = _read_manifest(base)
    tokens = _read_table(base / "tokens.parquet", C.TOKENS_SCHEMA)
    matches = _read_table(base / "matches.parquet", C.MATCHES_SCHEMA)
    token_map = _read_table(base / "token_map.parquet", BK.TOKEN_MAP_SCHEMA)
    missing = set(d["token_key"].to_list()) - set(tokens["token_key"].to_list())
    if missing:
        raise ValueError(f"decisions reference {len(missing)} tokens absent from the tokens layer")

    delay = int(delay_s)
    prints, cov = _window(base, manifest, month)
    ts = d["ts_s"]

    exec_q = d.select(pl.col("token_key"), (pl.col("ts_s") + delay).alias("ts_s"))
    lp_exec = _last_prints(prints, cov, exec_q).with_columns(pl.Series("ts_s", ts.to_list(), dtype=pl.Int64))

    book_fills = BK.fills_asof(
        exec_q,
        token_map=token_map,
        stake_usd=C.STAKE_USD,
        books_dir=Path(manifest["books_dir"]),
    )

    q15 = d.select(pl.col("token_key"), (pl.col("ts_s") + C.EDGE_H_HORIZON_S).alias("ts_s"))
    lp15 = _last_prints(prints, cov, q15).with_columns(pl.Series("ts_s", ts.to_list(), dtype=pl.Int64))

    kick = d.join(matches.select(pl.col("match_key"), pl.col("kickoff_s")), on="match_key", how="left")
    kq = (
        kick.filter(pl.col("kickoff_s").is_not_null())
        .select(pl.col("token_key"), pl.col("kickoff_s").alias("ts_s"))
        .unique()
    )
    if kq.height:
        kp = _last_prints(prints, cov, kq).select(
            pl.col("token_key"), pl.col("ts_s").alias("kickoff_s"), pl.col("last_price").alias("_kick_price")
        )
    else:
        kp = pl.DataFrame(schema={"token_key": pl.Utf8, "kickoff_s": pl.Int64, "_kick_price": pl.Float64})
    lp_kick = (
        kick.join(kp, on=["token_key", "kickoff_s"], how="left")
        .with_columns(
            pl.when(pl.col("kickoff_s").is_not_null() & (pl.col("ts_s") < pl.col("kickoff_s")))
            .then(pl.col("_kick_price"))
            .otherwise(None)
            .cast(pl.Float64)
            .alias("last_price")
        )
        .select(pl.col("token_key"), pl.col("ts_s"), pl.col("last_price"))
    )

    out = T.build_edge_rows(
        d,
        tokens=tokens,
        matches=matches,
        book_fills=book_fills,
        last_prints_exec=lp_exec,
        last_prints_15m=lp15,
        last_prints_kickoff=lp_kick,
        delay_s=delay,
    )
    return out


def state_prints(base_dir: Path, month: str, decisions: pl.DataFrame) -> pl.DataFrame:
    """Last print as of ``t`` (``m``), ``t-60`` and ``t-300``, and the changes over 60 s / 300 s.

    Columns: token_key, ts_s, m, m_60s, m_300s, chg_60s, chg_300s, m_null_reason.
    Feature inputs only; no settlement is read.
    """

    _check_month(month)
    d = _decisions(decisions).select("token_key", "ts_s")
    base = Path(base_dir)
    manifest = _read_manifest(base)
    prints, cov = _window(base, manifest, month)
    r0 = _last_prints(prints, cov, d)
    r60 = _last_prints(prints, cov, d.select(pl.col("token_key"), (pl.col("ts_s") - 60).alias("ts_s")))
    r300 = _last_prints(prints, cov, d.select(pl.col("token_key"), (pl.col("ts_s") - 300).alias("ts_s")))
    out = d.with_columns(
        r0["last_price"].alias("m"),
        r0["print_null_reason"].alias("m_null_reason"),
        r60["last_price"].alias("m_60s"),
        r300["last_price"].alias("m_300s"),
    )
    out = out.with_columns(
        (pl.col("m") - pl.col("m_60s")).alias("chg_60s"),
        (pl.col("m") - pl.col("m_300s")).alias("chg_300s"),
    )
    return out.select(
        "token_key",
        "ts_s",
        "m",
        "m_60s",
        "m_300s",
        "chg_60s",
        "chg_300s",
        "m_null_reason",
    )


# ---------------------------------------------------------------------------
# 4. power check
# ---------------------------------------------------------------------------


def power_check(base_dir: Path) -> dict[str, Any]:
    """Count test-month matches with an observed kickoff and at least one resolved, book-mappable token.

    Counts only: no outcome value is read.  The count restricted to matches with a book
    snapshot inside their grid window is omitted, because it needs a book scan per match.
    """

    base = Path(base_dir)
    manifest = _read_manifest(base)
    tokens = _read_table(base / "tokens.parquet", C.TOKENS_SCHEMA)
    matches = _read_table(base / "matches.parquet", C.MATCHES_SCHEMA)
    token_map = _read_table(base / "token_map.parquet", BK.TOKEN_MAP_SCHEMA)
    usable = (
        tokens.filter(pl.col("resolved"))
        .join(token_map.select("token_key"), on="token_key", how="inner")
        .select("match_key")
        .unique()
    )
    observed = matches.filter(pl.col("lifecycle_status") == "observed").select("match_key", "month")
    counted = observed.join(usable, on="match_key", how="inner")
    per_month = {m: 0 for m in C.TEST_MONTHS}
    for row in counted.group_by("month").agg(pl.len().alias("n")).iter_rows(named=True):
        if row["month"] in per_month:
            per_month[row["month"]] = int(row["n"])
    n = sum(per_month.values())
    return {
        "n_test_matches": n,
        "per_month": per_month,
        "verdict": H.power_verdict(n),
        "book_coverage": list(C.BOOK_COVERAGE),
        "months_loaded": manifest["months"],
        "omitted": "matches with a book snapshot inside their grid window (not computed; needs a book scan)",
    }


# ---------------------------------------------------------------------------
# 5. R1 reference numbers (training months only)
# ---------------------------------------------------------------------------


_BASE_COLS = [
    "token_key",
    "match_key",
    "ts_s",
    "weight",
    "phase",
    "month",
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
    "m",
    "m_null_reason",
    "m_60s",
    "m_300s",
    "chg_60s",
    "chg_300s",
]


def _schema_of_base() -> dict[str, pl.DataType]:
    """Column types of a base60 row (grid + edge + state), keyed by ``_BASE_COLS``."""

    grid_part = {
        "token_key": pl.Utf8,
        "match_key": pl.Utf8,
        "ts_s": pl.Int64,
        "weight": pl.Float64,
        "phase": pl.Utf8,
        "month": pl.Utf8,
    }
    edge_part = {c: t for c, t in C.EDGE_ROW_SCHEMA.items() if c not in ("token_key", "match_key", "ts_s")}
    state_part = {
        "m": pl.Float64,
        "m_60s": pl.Float64,
        "m_300s": pl.Float64,
        "chg_60s": pl.Float64,
        "chg_300s": pl.Float64,
        "m_null_reason": pl.Utf8,
    }
    merged = {**grid_part, **edge_part, **state_part}
    return {c: merged[c] for c in _BASE_COLS}


def _base60_rows(base: Path, month: str) -> pl.DataFrame:
    """Every base60 decision of match month ``month`` with edge, state and grid columns (BASE_COLS)."""

    grid = build_grid_month(base, month, variant="base60")
    if grid.height == 0:
        return C.empty_frame(_schema_of_base())
    dec = grid.select("token_key", "match_key", "ts_s")
    er = edge_rows_month(base, month, dec, reveal=None).drop("match_key")
    st = state_prints(base, month, dec)
    rows = grid.select("token_key", "match_key", "ts_s", "weight", "phase", "month")
    joined = rows.join(er, on=["token_key", "ts_s"], how="left", validate="1:1").join(
        st, on=["token_key", "ts_s"], how="left", validate="1:1"
    )
    return joined.select(_BASE_COLS)


def _copy_all_rows(base: Path, months: Sequence[str], reveal: C.RevealRecord | None) -> pl.DataFrame:
    """First taker BUY per token by any wallet, across the months in order (one decision per token)."""

    manifest = _read_manifest(base)
    seen: set[str] = set()
    parts: list[pl.DataFrame] = []
    for month in months:
        spine_m = _read_partition(base, manifest, month).filter(
            (pl.col("role") == "taker") & (pl.col("side") == "BUY")
        )
        buys = spine_m.select(
            "wallet",
            "token_key",
            "match_key",
            "ts_s",
            "price",
            "usd",
            pl.lit(1.0).alias("weight"),
            pl.col("month"),
        )
        dec = B.copy_all_decisions(buys).filter(~pl.col("token_key").is_in(sorted(seen)))
        seen.update(dec["token_key"].to_list())
        if dec.height:
            parts.append(edge_rows_month(base, month, dec, reveal=reveal))
    if not parts:
        return C.empty_frame(C.EDGE_ROW_SCHEMA)
    return pl.concat(parts)


def _walk_forward(kind: str, months: Sequence[str], rows: dict[str, pl.DataFrame]) -> dict[str, Any]:
    """Expanding-window walk-forward inside training months: test on months[3:] (4th on).

    Returns the acted rows, the matched-random pairs and per-fold status.
    """

    fit, predict = (
        (B.fit_price_level, B.predict_price_level) if kind == "price_level" else (B.fit_momentum, B.predict_momentum)
    )
    folds: list[dict[str, Any]] = []
    acted_parts: list[pl.DataFrame] = []
    pair_parts: list[pl.DataFrame] = []
    n_random_dropped = 0
    for k in range(C.SKILL_BURNIN_MONTHS, len(months)):
        test_month = months[k]
        train = pl.concat([rows[m] for m in months[:k]])
        test = rows[test_month]
        try:
            model = fit(train, price_col="m", y_col="y", weight_col="weight")
        except (ValueError, RuntimeError) as exc:
            folds.append({"test_month": test_month, "status": "fit_failed", "error": str(exc)[:200]})
            continue
        q = predict(model, test, price_col="m")
        dec = test.with_columns(q.alias("q")).with_columns(
            (pl.col("q") - pl.col("a") - pl.col("fee")).alias("net_edge_est")
        )
        dec = C.first_act_per_token(dec.select("token_key", "match_key", "ts_s", "phase", "m", "a", "fee", "q", "net_edge_est", "edge_settle", "weight"))
        acted = dec.filter(pl.col("acted"))
        folds.append({"test_month": test_month, "status": "ok", "n_acted": acted.height, "model_kind": kind})
        acted_parts.append(acted)

        cand = test.filter(pl.col("m").is_not_null()).select(
            "token_key", "match_key", "ts_s", "phase", pl.col("m").alias("price")
        )
        acted_p = acted.select("token_key", "match_key", "ts_s", "phase", pl.col("m").alias("price"))
        if kind == "price_level" and acted.height and cand.height:
            rnd = B.matched_random_entries(acted_p, cand, seed=C.SEED)
            n_random_dropped += acted.height - rnd.height
            if rnd.height:
                rnd_edge = rnd.select("token_key", "ts_s", "source_ts_s").join(
                    test.select("token_key", "ts_s", pl.col("edge_settle").alias("rnd_edge")),
                    on=["token_key", "ts_s"],
                    how="left",
                )
                acted_edge = acted.select(
                    "token_key",
                    pl.col("ts_s").alias("source_ts_s"),
                    pl.col("match_key"),
                    pl.col("edge_settle").alias("acted_edge"),
                )
                pair = rnd_edge.join(acted_edge, on=["token_key", "source_ts_s"], how="inner").with_columns(
                    (pl.col("acted_edge") - pl.col("rnd_edge")).alias("diff")
                )
                pair_parts.append(pair)
    acted_all = pl.concat(acted_parts) if acted_parts else pl.DataFrame(schema=_ACTED_SCHEMA)
    pairs_all = pl.concat(pair_parts) if pair_parts else pl.DataFrame(schema=_PAIR_SCHEMA)
    return {
        "folds": folds,
        "acted": acted_all,
        "pairs": pairs_all,
        "n_random_dropped": n_random_dropped,
    }


def r1_reference(
    base_dir: Path,
    out_dir: Path,
    *,
    months: Sequence[str] | None = None,
    registration: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Reference numbers over training months only (every settled month up to ``TRAIN_MONTHS_END``).

    Writes ``out_dir/r1_reference.json`` and returns the same dict.  Each statistic is a
    match-cluster bootstrap (``harness.cluster_bootstrap``, weight = grid weight where the
    grid has one).  Nothing here is evaluated on test or excluded months: the guard raises
    if one is requested.
    """

    base = Path(base_dir)
    manifest = _read_manifest(base)
    present = [m for m in manifest["months"] if m <= C.TRAIN_MONTHS_END]
    requested = sorted({_check_month(m) for m in months}) if months else present
    _guard(requested)
    selected = [m for m in requested if m in present]
    if not selected:
        raise ValueError(f"no training months available in the base layer (<= {C.TRAIN_MONTHS_END})")

    rows = {m: _base60_rows(base, m) for m in selected}
    base_all = pl.concat([rows[m] for m in selected])
    copy_all = _copy_all_rows(base, selected, reveal=None)
    price = _walk_forward("price_level", selected, rows)
    momentum = _walk_forward("momentum", selected, rows)

    exec_counts = base_all.group_by("exec_source").agg(pl.len().alias("n")).sort("exec_source").iter_rows(named=True)
    mix = {str(r["exec_source"]): int(r["n"]) for r in exec_counts}
    priced = sum(mix.get(k, 0) for k in ("book", "book_partial", "conservative_fallback"))
    fallback_rate = (
        mix.get("conservative_fallback", 0) / priced if priced else NOT_AVAILABLE
    )

    calib_m15 = T.calibration_test(base_all.select("m_15m", "y", "match_key"), price_col="m_15m", y_col="y", cluster_col="match_key")
    calib_m = T.calibration_test(base_all.select("m", "y", "match_key"), price_col="m", y_col="y", cluster_col="match_key")

    numbers = {
        "a_always_buy_base60": _stat(base_all, "edge_settle", weight_col="weight"),
        "b_copy_all_taker_buys": _stat(copy_all, "edge_settle"),
        "c_price_level": {
            "folds": price["folds"],
            "acted": _stat(price["acted"], "edge_settle"),
            "n_random_dropped": price["n_random_dropped"],
        },
        "d_momentum": {
            "folds": momentum["folds"],
            "acted": _stat(momentum["acted"], "edge_settle"),
        },
        "e_matched_random_for_price_level": {
            "acted_minus_random": _stat(price["pairs"], "diff") if price["pairs"].height else _stat(pl.DataFrame(schema={"match_key": pl.Utf8, "diff": pl.Float64}), "diff"),
        },
        "f_calibration_m15": calib_m15,
        "f_calibration_m": calib_m,
        "g_exec_source_mix": {
            "counts": mix,
            "fallback_rate": fallback_rate,
            "book_window": list(C.BOOK_COVERAGE),
            "note": "training months are before the book window; conservative_fallback is expected",
        },
        "h_power_check": power_check(base),
    }
    git = _code_state()
    reg_hash = (
        "sha256:" + hashlib.sha256(C.canonical_json(registration).encode()).hexdigest()
        if registration is not None
        else NOT_AVAILABLE
    )
    result = {
        "months": selected,
        "train_months_end": C.TRAIN_MONTHS_END,
        "n_rows_base60": base_all.height,
        "n_matches_base60": base_all["match_key"].n_unique(),
        "n_rows_copy_all": copy_all.height,
        "code": git,
        "layer_versions": {
            "base": manifest["version"],
            "spine": manifest["spine_version"],
            "contracts": C.CONTRACTS_VERSION,
        },
        "registration_hash": reg_hash,
        "registration": registration if registration is not None else NOT_AVAILABLE,
        "numbers": _json_safe(numbers),
    }
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_json_indent(out_dir / "r1_reference.json", result)
    return result


def _code_state() -> dict[str, Any]:
    root = Path(__file__).resolve().parents[4]
    try:
        sha = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True, timeout=30, check=True
        ).stdout.strip()
        status = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=no"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        ).stdout
        return {"code_sha": sha, "dirty": bool(status.strip())}
    except (OSError, subprocess.SubprocessError):
        return {"code_sha": NOT_AVAILABLE, "dirty": NOT_AVAILABLE}
