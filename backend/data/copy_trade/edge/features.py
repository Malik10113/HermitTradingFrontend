"""Per-month feature tables (G3F): facade over the merged edge layers.

Output: ``base/features/<variant>/<ver16>/month=YYYY-MM/part-NNNNN.parquet`` plus a
``_SUCCESS`` marker written last.  Each part holds one chunk of ``chunk_matches``
matches; rows are ordered ``(match_key, token_key, ts_s)`` and the schema is
``contracts.feature_schema()`` (GRID, STATE, SKILL_FLOW, FEATURE_TAIL).

Strictness
----------
* GRID instants come from ``pipeline.build_grid_month``.
* STATE, SKILL_FLOW and the book quote are computed from data strictly before ``t``
  (``state.build_state``, ``skill_flow.skill_flow_features``, ``book.quotes_asof(strict=True)``).
* ``m`` = strict book mid, else the strict last print.  ``a_obs`` = strict best ask when
  the book is usable; otherwise the Conservative profile of the strict last print when it
  lies in the open interval (0, 1); otherwise null with ``a_obs_source = 'unfilled'``.
* ``label`` is the play label (a future skilled BUY window); it is a target, not a feature.
* ``league`` and ``fee_obs`` (fee rate in force at ``ts``) are known at ``t``.
* ``y`` (settlement) is read only for months outside ``C.TEST_MONTHS`` /
  ``C.EXCLUDED_MONTHS``, or for a held-out month named by ``reveal.split``.  Otherwise
  ``y`` is null for every row of that month.

Conventions
-----------
* Months entirely before ``C.BOOK_COVERAGE`` start are not queried: book fields are null
  with ``book_null_reason = 'outside_coverage'``.
* Output is independent of ``chunk_matches``: chunks partition the month's matches and
  the parts concatenate to the same rows in the same order.
* The version hash covers the base version, the skill artifacts (file sha256) and the
  variant; ``chunk_matches`` is not part of it.
* Deterministic: no wall clock, no randomness.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

import polars as pl

from backend.data.copy_trade.edge import book as BK
from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge import grid as G
from backend.data.copy_trade.edge import match_events as ME
from backend.data.copy_trade.edge import pipeline as P
from backend.data.copy_trade.edge import plays as PL
from backend.data.copy_trade.edge import skill_flow as SF
from backend.data.copy_trade.edge import state as ST
from backend.data.copy_trade.edge import target as T
from backend.data.copy_trade.fee_regime import historical_sports_rate
from backend.data.copy_trade.model import profiled_price
from backend.data.copy_trade.research.io import atomic_write_json_indent, sha256_file

BUILDER_VERSION = "edge.features.v1+" + "+".join(
    (P.BUILDER_VERSION, G.BUILDER_VERSION, ST.BUILDER_VERSION, SF.BUILDER_VERSION,
     PL.BUILDER_VERSION, BK.BUILDER_VERSION, ME.BUILDER_VERSION, T.BUILDER_VERSION)
)
VARIANTS = P.GRID_VARIANTS
SKILL_FILE = "skill.parquet"
SKILLED_FILE = "skilled_buys.parquet"
DEFAULT_CHUNK_MATCHES = 40
SUCCESS_NAME = "_SUCCESS"

_MONTH_RE = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")
_BOOK_FROM = C.BOOK_COVERAGE[0][:7]  # "2026-01"
_BOOK_NULL_KEYS = [c for c in C.BOOK_QUOTE_SCHEMA if c not in ("token_key", "ts_s", "book_null_reason")]


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _check_month(month: str) -> str:
    if not isinstance(month, str) or not _MONTH_RE.match(month):
        raise ValueError(f"month must be 'YYYY-MM': {month!r}")
    return month


def _shift(month: str, k: int) -> str:
    _check_month(month)
    idx = int(month[:4]) * 12 + (int(month[5:7]) - 1) + k
    return f"{idx // 12:04d}-{idx % 12 + 1:02d}"


def _variant(variant: str) -> str:
    if variant not in VARIANTS:
        raise ValueError(f"variant must be one of {VARIANTS}: {variant!r}")
    return variant


def _read_json(path: Path) -> dict[str, Any]:
    if not Path(path).is_file():
        raise FileNotFoundError(f"base layer manifest missing: {path}; run the 'base' step first")
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _read_checked(path: Path, schema: C.Schema) -> pl.DataFrame:
    if not Path(path).is_file():
        raise FileNotFoundError(f"base layer table missing: {path}; run the 'base' step first")
    frame = pl.read_parquet(path)
    C.check_schema(frame, schema)
    return frame


def _skill_paths(skill_dir: Path) -> tuple[Path, Path]:
    skill = Path(skill_dir) / SKILL_FILE
    skilled = Path(skill_dir) / SKILLED_FILE
    for path in (skill, skilled):
        if not path.is_file():
            raise FileNotFoundError(f"skill artifact missing: {path} (produced by the skill step)")
    return skill, skilled


def _unique(name: str, frame: pl.DataFrame, keys: Sequence[str]) -> None:
    if frame.height and frame.select(list(keys)).is_duplicated().any():
        raise ValueError(f"{name} is not unique on {list(keys)}")


def _write_atomic(frame: pl.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    frame.write_parquet(tmp, compression="zstd", statistics=False)
    os.replace(tmp, path)


def features_version(base_dir: Path, variant: str, skill_dir: Path) -> str:
    """``sha256:<hex>`` over (base version, skill file digests, variant, builders)."""

    _variant(variant)
    manifest = _read_json(Path(base_dir) / "manifest.json")
    skill, skilled = _skill_paths(Path(skill_dir))
    return C.layer_version(
        "features",
        builder_version=BUILDER_VERSION,
        inputs={
            "base": manifest["version"],
            "skill": f"sha256:{sha256_file(skill)}",
            "skilled_buys": f"sha256:{sha256_file(skilled)}",
            "variant": variant,
        },
    )


def _y_allowed(month: str, reveal: C.RevealRecord | None) -> bool:
    held = month in C.TEST_MONTHS or month in C.EXCLUDED_MONTHS
    return (not held) or (reveal is not None and reveal.split == month)


def _book_outside(queries: pl.DataFrame) -> pl.DataFrame:
    """BOOK_QUOTE rows with no query to the book (month before the book window)."""

    cols = [pl.lit(None, dtype=C.BOOK_QUOTE_SCHEMA[c]).alias(c) for c in _BOOK_NULL_KEYS]
    out = queries.select("token_key", "ts_s").with_columns(
        *cols, pl.lit("outside_coverage", dtype=pl.Utf8).alias("book_null_reason")
    )
    return C.conform(out, C.BOOK_QUOTE_SCHEMA)


# ---------------------------------------------------------------------------
# month context
# ---------------------------------------------------------------------------


@dataclass
class _MonthCtx:
    month: str
    variant: str
    base: Path
    manifest: dict[str, Any]
    tokens: pl.DataFrame
    matches: pl.DataFrame          # full MATCHES table (state reads key and kickoff)
    token_map: pl.DataFrame
    spine: pl.DataFrame            # prev/month/next taker+maker rows of this month's matches
    skill: pl.DataFrame            # full skill table (SKILL_SCHEMA)
    skilled: pl.DataFrame          # SKILLED_BUYS of this month's matches (all months)
    events: pl.DataFrame
    covered: pl.DataFrame
    allow_y: bool
    book_on: bool


def _load_ctx(base: Path, month: str, variant: str, skill_dir: Path, reveal: C.RevealRecord | None,
              match_keys: list[str]) -> _MonthCtx:
    """Load the month's inputs once: spine window, skilled buys, events, tokens, matches."""

    manifest = _read_json(base / "manifest.json")
    written = set(manifest["months"])
    tokens = _read_checked(base / "tokens.parquet", C.TOKENS_SCHEMA)
    matches = _read_checked(base / "matches.parquet", C.MATCHES_SCHEMA)
    token_map = _read_checked(base / "token_map.parquet", BK.TOKEN_MAP_SCHEMA)

    spine_parts = []
    for m in (_shift(month, -1), month, _shift(month, 1)):
        if m in written:
            part = P.load_spine_months(base, [m])
            spine_parts.append(part.filter(pl.col("match_key").is_in(match_keys)))
    spine = pl.concat(spine_parts) if spine_parts else C.empty_frame(C.SPINE_SCHEMA)

    skill_path, skilled_path = _skill_paths(skill_dir)
    skill = _read_checked(skill_path, C.SKILL_SCHEMA)
    skilled = (
        pl.scan_parquet(skilled_path)
        .filter(pl.col("match_key").is_in(match_keys))
        .collect()
    )
    C.check_schema(skilled, C.SKILLED_BUYS_SCHEMA)

    events_path = Path(manifest["inputs"]["match_events"]["path"])
    fixture_path = Path(manifest["inputs"]["fixture_map"]["path"])
    events = ME.load_match_events(events_path, lag_s=C.ESPN_OBSERVATION_LAG_S)
    covered = ME.covered_matches(fixture_path)

    return _MonthCtx(
        month=month,
        variant=variant,
        base=base,
        manifest=manifest,
        tokens=tokens,
        matches=matches,
        token_map=token_map,
        spine=spine,
        skill=skill,
        skilled=skilled,
        events=events,
        covered=covered,
        allow_y=_y_allowed(month, reveal),
        book_on=month >= _BOOK_FROM,
    )


def _grid_month(base: Path, month: str, variant: str, skill_dir: Path) -> pl.DataFrame:
    """Grid of the month's matches; dense adds skilled-fill triggers of the month."""

    extra = None
    if variant == "base60_dense":
        matches_m = _read_checked(base / "matches.parquet", C.MATCHES_SCHEMA).filter(pl.col("month") == month)
        keys = matches_m["match_key"].to_list()
        _, skilled_path = _skill_paths(skill_dir)
        sb = (
            pl.scan_parquet(skilled_path)
            .filter(pl.col("match_key").is_in(keys))
            .collect()
        )
        C.check_schema(sb, C.SKILLED_BUYS_SCHEMA)
        extra = SF.skilled_fill_triggers(sb)
    grid = P.build_grid_month(base, month, variant=variant, extra_triggers=extra)
    return C.conform(grid, C.GRID_SCHEMA)


# ---------------------------------------------------------------------------
# one chunk
# ---------------------------------------------------------------------------


def _chunk_frame(ctx: _MonthCtx, grid_c: pl.DataFrame) -> pl.DataFrame:
    tok = ctx.tokens.select("token_key", "token_symbol", "leg", "league", "y")
    g = grid_c.join(tok, on="token_key", how="left", validate="m:1")
    if g.get_column("league").null_count() or g.get_column("leg").null_count():
        raise AssertionError("grid token_key missing from tokens layer")
    keys = ["token_key", "ts_s"]

    if ctx.book_on:
        book = BK.quotes_asof(
            g.select("token_key", "ts_s"),
            token_map=ctx.token_map,
            books_dir=Path(ctx.manifest["books_dir"]),
            strict=True,
        )
    else:
        book = _book_outside(g)
    book = C.conform(book, C.BOOK_QUOTE_SCHEMA)

    events_state = ME.events_state_asof(
        g.select("token_key", "ts_s", "match_key", "leg", "token_symbol"), ctx.events, ctx.covered
    )
    chunk_keys = g["match_key"].unique().to_list()
    spine_c = ctx.spine.filter(pl.col("match_key").is_in(chunk_keys))
    skilled_c = ctx.skilled.filter(pl.col("match_key").is_in(chunk_keys))

    state = ST.build_state(
        grid_c,
        spine=spine_c,
        tokens=ctx.tokens,
        matches=ctx.matches,
        book_quotes=book,
        events_state=events_state,
    )
    flow = SF.skill_flow_features(
        g.select("token_key", "match_key", "ts_s"),
        spine=spine_c,
        skill=ctx.skill,
        skilled=skilled_c,
    )
    labels = PL.play_labels(grid_c, skilled_c, neg_rate=1.0).select("token_key", "ts_s", "label")

    out = (
        g.join(state, on=keys, how="left", validate="1:1")
        .join(flow, on=keys, how="left", validate="1:1")
        .join(labels, on=keys, how="left", validate="1:1")
        .join(book.select("token_key", "ts_s", "best_ask"), on=keys, how="left", validate="1:1")
    )
    if out.height != g.height:
        raise AssertionError(f"feature rows {out.height} != grid rows {g.height}")
    if out.get_column("label").null_count():
        raise AssertionError("play label missing for some grid rows")

    # Observable ask: strict book, else Conservative on the strict last print, else unfilled.
    last = out.get_column("last_price").to_list()
    best_ask = out.get_column("best_ask").to_list()
    reason = out.get_column("book_null_reason").to_list()
    a_obs: list[float | None] = []
    a_src: list[str] = []
    for ask, why, px in zip(best_ask, reason, last):
        if why is None and ask is not None:
            a_obs.append(float(ask))
            a_src.append("book")
        elif px is not None and 0.0 < px < 1.0:
            a_obs.append(
                profiled_price(
                    px,
                    is_buy=True,
                    slippage_bps=C.CONSERVATIVE_SLIPPAGE_BPS,
                    min_abs_slippage=C.CONSERVATIVE_MIN_ABS,
                )
            )
            a_src.append("conservative_fallback")
        else:
            a_obs.append(None)
            a_src.append("unfilled")

    # Fee rate in force at ts for the league; one lookup per distinct (league, ts).
    pairs = list(zip(out.get_column("league").to_list(), out.get_column("ts_s").to_list()))
    rate_cache: dict[tuple[str, int], float | None] = {}
    for pair in pairs:
        if pair not in rate_cache:
            rate_cache[pair] = historical_sports_rate(int(pair[1]), pair[0])
    fee_obs = [T.fee_per_share(a, rate_cache[p]) for a, p in zip(a_obs, pairs)]

    m_val = out.select(pl.coalesce([pl.col("mid"), pl.col("last_price")])).to_series()
    y_col = out.get_column("y") if ctx.allow_y else pl.Series("y", [None] * out.height, dtype=pl.Float64)

    out = out.with_columns(
        m_val.alias("m"),
        pl.Series("a_obs", a_obs, dtype=pl.Float64),
        pl.Series("a_obs_source", a_src, dtype=pl.Utf8),
        pl.Series("fee_obs", fee_obs, dtype=pl.Float64),
        y_col.alias("y"),
    )
    out = out.sort(["match_key", "token_key", "ts_s"])
    return C.conform(out, C.feature_schema())


# ---------------------------------------------------------------------------
# public API
# ---------------------------------------------------------------------------


def build_features_month(
    base_dir: Path,
    month: str,
    *,
    variant: str,
    skill_dir: Path,
    reveal: C.RevealRecord | None = None,
    chunk_matches: int = DEFAULT_CHUNK_MATCHES,
) -> Path:
    """Write the feature parts of ``month`` (match-month) and return the month directory.

    Skipped when the month directory already holds a ``_SUCCESS`` marker.  ``reveal`` must
    name ``month`` as its split for ``y`` to be filled in a held-out month.
    """

    _variant(variant)
    _check_month(month)
    if not isinstance(chunk_matches, int) or isinstance(chunk_matches, bool) or chunk_matches < 1:
        raise ValueError(f"chunk_matches must be a positive int: {chunk_matches!r}")
    base = Path(base_dir)
    version = features_version(base, variant, Path(skill_dir))
    out_dir = base / "features" / variant / version[7:23] / f"month={month}"
    y_filled = _y_allowed(month, reveal)
    success = out_dir / SUCCESS_NAME
    if success.is_file():
        # Reused only when the settlement state matches: a reveal changes ``y``, not the version.
        done = json.loads(success.read_text(encoding="utf-8"))
        if done.get("y_filled") == y_filled:
            return out_dir

    manifest = _read_json(base / "manifest.json")
    if month not in set(manifest["months"]):
        raise ValueError(f"month {month} is not in the base layer")
    matches_all = _read_checked(base / "matches.parquet", C.MATCHES_SCHEMA)
    matches_m = matches_all.filter(pl.col("month") == month)
    keys = sorted(matches_m["match_key"].to_list())

    grid = _grid_month(base, month, variant, Path(skill_dir))
    _unique("grid", grid, ["token_key", "ts_s"])
    if grid.height and not set(grid["match_key"].unique().to_list()) <= set(keys):
        raise AssertionError("grid rows reference matches outside the month")

    ctx = _load_ctx(base, month, variant, Path(skill_dir), reveal, keys)

    parts: list[pl.DataFrame] = []
    starts = range(0, len(keys), chunk_matches) if keys else [0]
    for start in starts:
        chunk_keys = keys[start:start + chunk_matches]
        grid_c = grid.filter(pl.col("match_key").is_in(chunk_keys))
        if grid_c.height == 0:
            frame = C.empty_frame(C.feature_schema())
        else:
            frame = _chunk_frame(ctx, grid_c)
        parts.append(frame)

    total = 0
    for i, frame in enumerate(parts):
        _write_atomic(frame, out_dir / f"part-{i:05d}.parquet")
        total += frame.height
    for stale in sorted(out_dir.glob("part-*.parquet")):
        if int(stale.stem.split("-")[1]) >= len(parts):
            stale.unlink()
    atomic_write_json_indent(
        success,
        {
            "month": month,
            "variant": variant,
            "version": version,
            "parts": len(parts),
            "rows": total,
            "y_filled": y_filled,
        },
    )
    return out_dir


def read_features(base_dir: Path, variant: str, months: Sequence[str], columns: Sequence[str] | None = None) -> pl.LazyFrame:
    """Lazy scan of the complete feature parts for ``months`` (one version only)."""

    _variant(variant)
    ordered = sorted({_check_month(m) for m in months})
    if not ordered:
        raise ValueError("months must not be empty")
    root = Path(base_dir) / "features" / variant
    versions: set[str] | None = None
    for m in ordered:
        found = {p.parent.parent.name for p in root.glob(f"*/month={m}/{SUCCESS_NAME}")}
        if not found:
            raise FileNotFoundError(f"no complete features for {m} under {root}; run build_features_month")
        versions = found if versions is None else versions & found
    if not versions or len(versions) != 1:
        raise ValueError(f"features for {ordered} do not share exactly one version: {sorted(versions or [])}")
    (ver,) = versions
    paths: list[str] = []
    for m in ordered:
        paths.extend(str(p) for p in sorted((root / ver / f"month={m}").glob("part-*.parquet")))
    lf = pl.scan_parquet(paths)
    return lf.select(list(columns)) if columns is not None else lf
