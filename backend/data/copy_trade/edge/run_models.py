"""Registered R3 run driver (G3E): play model, edge model, baselines, evaluation, reveal, attribution.

Facade over the merged edge modules (``harness``, ``play_model``, ``q_model``, ``baselines``,
``pipeline``, ``evaluate``, ``ledger``, ``attribution``, ``feedback``, ``spine``) and the frozen
``contracts``.  Nothing here re-implements a layer; the module chooses folds, windows the feature
tables month by month, applies the registered decision rules and writes the results.

Inputs
------
* ``base_dir``: the base layer written by ``pipeline.build_base`` (``manifest.json``,
  ``matches.parquet``, ``tokens.parquet``, ``token_map.parquet``, ``spine/...``).
* ``feat_dirs``: grid variant -> directory holding ``month=YYYY-MM/*.parquet`` parts of the
  feature table (``C.feature_schema()``).  Read only by path; this module never writes them.
* ``skill_dir``: directory holding ``skilled_buys.parquet`` (``C.SKILLED_BUYS_SCHEMA``).
* ``registration_path``: the R3 registration JSON; its canonical hash names the reveal key.

Fold procedure (per grid variant and test month, plan §3.2 / §3.3 / §5, R3)
-------------------------------------------------------------------------
1. Train rows: feature rows of training matches (``harness.split_matches``, embargo applied)
   with ``y`` and ``m`` not null.  Optional deterministic subsample ``train_rate``; kept rows
   get ``weight / train_rate``.
2. Play model: ``play_model.fit_play_model`` on rows with a label; hazard for train and test.
3. Edge model: ``q_model.fit_q_model`` on ``MODEL_FEATURES + hazard`` with price ``m``; ``q`` for
   test rows.
4. Decisions on test rows: ``q_model.decide``; ``ungated`` and ``hazard_gated`` (cut = weighted
   lower 90th percentile of the TRAIN hazard).
5. Realised edge of acted decisions via ``edge_rows_fn`` (``pipeline.edge_rows_month`` in a run).
   Sensitivity delays only for the primary model.
6. Baselines on the same test month: price level, momentum, copy-all.
7. Matched random entries for each model variant; paired edge differences.
8. Weighted log-loss of ``q`` and of the market price ``m`` on test rows with ``y``.

Every outcome read on a test month happens after ``get_or_record_reveal`` for that month.

Determinism: no wall clock except the ``now_utc`` argument (CLI supplies it); seeds come only
from ``seed`` (default ``C.SEED``).
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import math
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import numpy as np
import polars as pl

from backend.data.copy_trade.edge import attribution as A
from backend.data.copy_trade.edge import baselines as B
from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge import evaluate as E
from backend.data.copy_trade.edge import feedback as FB
from backend.data.copy_trade.edge import harness as H
from backend.data.copy_trade.edge import ledger as L
from backend.data.copy_trade.edge import pipeline as P
from backend.data.copy_trade.edge import play_model as PM
from backend.data.copy_trade.edge import q_model as Q
from backend.data.copy_trade.edge import spine as S
from backend.data.copy_trade.research.io import atomic_write_json_indent

BUILDER_VERSION = "edge.run_models.v1"
UNIVERSE = "polymarket_football_moneyline_big4"
BASE_GRID = "base60"
DENSE_GRID = "base60_dense"
GRID_VARIANTS = (BASE_GRID, DENSE_GRID)
MODEL_VARIANTS = ("ungated", "hazard_gated")
HAZARD_QUANTILE = 0.9
LL_CLIP = 1e-6
LOGIT_CLIP = 1e-4
_NOT_AVAILABLE = "not_available"

_KEY_COLS = ("token_key", "match_key", "ts_s", "month", "phase", "weight")
_LOAD_COLS: tuple[str, ...] = tuple(
    dict.fromkeys((*_KEY_COLS, *C.FEATURE_TAIL_SCHEMA, *C.MODEL_FEATURES))
)
_FEATURE_DTYPES = C.feature_schema()
_LOAD_SCHEMA: dict[str, pl.DataType] = {c: _FEATURE_DTYPES[c] for c in _LOAD_COLS}

EdgeFn = Callable[..., pl.DataFrame]
SpineFn = Callable[[Path, Sequence[str]], pl.DataFrame]


# ---------------------------------------------------------------------------
# registration, reveal (private copies; the ledger module is used, not another atom's helper)
# ---------------------------------------------------------------------------


def registration_hash(path: Path) -> str:
    """``sha256:`` over the canonical JSON of the registration file (content, not mtime)."""

    registration = _load_registration(path)
    return "sha256:" + hashlib.sha256(C.canonical_json(registration).encode("utf-8")).hexdigest()


def _load_registration(path: Path) -> dict[str, Any]:
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(f"registration file missing: {path}")
    obj = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(obj, dict):
        raise ValueError(f"registration must be a JSON object: {path}")
    return obj


def get_or_record_reveal(
    ledger_path: Path | None,
    *,
    registration_hash: str,
    split: str,
    variant: str,
    code_sha: str,
    code_dirty: bool,
    now_utc: str,
) -> C.RevealRecord:
    """Return the first record for (UNIVERSE, registration_hash, split); append one if none exists.

    A re-run finds the record written by the first run and appends nothing.
    """

    for record in L.read_ledger(ledger_path):
        if record.universe == UNIVERSE and record.registration_hash == registration_hash and record.split == split:
            return record
    return L.record_reveal(
        UNIVERSE,
        registration_hash,
        split,
        variant=variant,
        code_sha=code_sha,
        code_dirty=code_dirty,
        now_utc=now_utc,
        path=ledger_path,
    )


def _code_state() -> tuple[str, bool]:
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
        return sha, bool(status.strip())
    except (OSError, subprocess.SubprocessError):
        # Unknown code state is recorded as such and treated as dirty.
        return _NOT_AVAILABLE, True


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------


def _shift_month(month: str, k: int) -> str:
    idx = int(month[:4]) * 12 + (int(month[5:7]) - 1) + k
    return f"{idx // 12:04d}-{idx % 12 + 1:02d}"


def _month_start_s(month: str) -> int:
    return int(datetime(int(month[:4]), int(month[5:7]), 1, tzinfo=timezone.utc).timestamp())


def _jsonable(obj: Any) -> Any:
    """JSON-safe copy: non-finite floats become null (the note prints 'not available')."""

    if isinstance(obj, dict):
        return {str(k): _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_jsonable(v) for v in obj]
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, np.integer):
        return int(obj)
    if isinstance(obj, np.floating):
        obj = float(obj)
    if isinstance(obj, float) and not math.isfinite(obj):
        return None
    return obj


def _concat(frames: Sequence[pl.DataFrame], schema: C.Schema) -> pl.DataFrame:
    frames = [f for f in frames if f.height]
    if not frames:
        return C.empty_frame(schema)
    return pl.concat(frames)


def _write_parquet(frame: pl.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    frame.write_parquet(tmp, compression="zstd", statistics=False)
    os.replace(tmp, path)


def weighted_quantile(values: np.ndarray, weights: np.ndarray, q: float) -> float | None:
    """Lower weighted quantile: smallest value whose cumulative weight reaches ``q`` of the total.

    Non-finite values and non-positive weights are dropped.  Empty input gives None.
    """

    if not 0.0 <= q <= 1.0:
        raise ValueError(f"quantile must be in [0, 1]: {q}")
    v = np.asarray(values, dtype=np.float64)
    w = np.asarray(weights, dtype=np.float64)
    keep = np.isfinite(v) & np.isfinite(w) & (w > 0.0)
    if not keep.any():
        return None
    v = v[keep]
    w = w[keep]
    order = np.argsort(v, kind="mergesort")
    v = v[order]
    cum = np.cumsum(w[order])
    idx = int(np.searchsorted(cum, q * cum[-1], side="left"))
    return float(v[min(idx, v.size - 1)])


def _feature_partitions(feat_dir: Path, month: str) -> list[Path]:
    month_dir = Path(feat_dir) / f"month={month}"
    parts = sorted(month_dir.glob("*.parquet")) if month_dir.is_dir() else []
    if not parts:
        raise FileNotFoundError(
            f"feature partition for {month} missing: expected {month_dir}/*.parquet "
            "(dataset 'edge feature table'; build it with the features step)"
        )
    return parts


def load_features(feat_dir: Path, month: str) -> pl.DataFrame:
    """One month of the feature table, projected to the columns R3 uses, typed by the contract."""

    frames: list[pl.DataFrame] = []
    for path in _feature_partitions(feat_dir, month):
        present = set(pl.scan_parquet(path).collect_schema().names())
        missing = [c for c in _LOAD_COLS if c not in present]
        if missing:
            raise KeyError(f"feature part {path} missing columns: {missing}")
        frames.append(pl.read_parquet(path, columns=list(_LOAD_COLS)))
    return C.conform(pl.concat(frames), _LOAD_SCHEMA)


def _train_frame(
    feat_dir: Path,
    months: Sequence[str],
    train_matches: set[str],
    *,
    train_rate: float,
    seed: int,
    max_train_rows: int | None = None,
) -> tuple[pl.DataFrame, float]:
    """Training rows: matches in ``train_matches``, ``y`` and ``m`` not null; optional subsample.

    The subsample is a deterministic hash of (token_key, ts_s) — independent of labels and
    features — applied per month before concatenation; kept rows get ``weight / rate``.
    With ``max_train_rows`` the rate is ``min(train_rate, max_train_rows / n_eligible)``
    (memory bound).  Returns ``(frame, effective_rate)``.
    """

    keep_keys = sorted(train_matches)
    keep = pl.col("match_key").is_in(keep_keys) & pl.col("y").is_not_null() & pl.col("m").is_not_null()
    rate = float(train_rate)
    if max_train_rows is not None:
        n_eligible = 0
        for month in months:
            for path in _feature_partitions(feat_dir, month):
                n_eligible += int(
                    pl.scan_parquet(path).select("match_key", "y", "m").filter(keep).select(pl.len()).collect().item()
                )
        if n_eligible > max_train_rows:
            rate = min(rate, float(max_train_rows) / float(n_eligible))
    threshold = rate * float(2**64)
    parts: list[pl.DataFrame] = []
    for month in months:
        frame = load_features(feat_dir, month).filter(keep)
        if rate < 1.0 and frame.height:
            draw = pl.concat_str([pl.col("token_key"), pl.col("ts_s").cast(pl.Utf8)]).hash(seed=seed)
            frame = frame.filter(draw.cast(pl.Float64) < threshold).with_columns(
                (pl.col("weight") / rate).alias("weight")
            )
        if frame.height:
            parts.append(frame)
    if not parts:
        return C.conform(pl.DataFrame(schema=_LOAD_SCHEMA), _LOAD_SCHEMA), rate
    return pl.concat(parts), rate


def _check_no_leak(train: pl.DataFrame, fold: C.Fold, test_matches: set[str]) -> None:
    months = set(train["month"].drop_nulls().unique().to_list()) if train.height else set()
    if fold.test_month in months:
        raise RuntimeError(f"leakage: test month {fold.test_month} appears in the training frame")
    if train.height and set(train["match_key"].unique().to_list()) & test_matches:
        raise RuntimeError("leakage: a test match appears in the training frame")


def _decision_input(test: pl.DataFrame, hazard: pl.Expr | None = None) -> pl.DataFrame:
    """Columns ``decide`` reads: token_key, match_key, ts_s, month, q, a, fee, hazard."""

    frame = test.with_columns(
        pl.col("a_obs").cast(pl.Float64).alias("a"),
        pl.col("fee_obs").cast(pl.Float64).alias("fee"),
    )
    if hazard is not None:
        frame = frame.with_columns(hazard.alias("hazard"))
    return frame.select("token_key", "match_key", "ts_s", "month", "q", "a", "fee", "hazard")


def _acted_keys(decided: pl.DataFrame) -> pl.DataFrame:
    return decided.filter(pl.col("acted")).select("token_key", "match_key", "ts_s")


def _edge(edge_fn: EdgeFn, base_dir: Path, month: str, keys: pl.DataFrame, *, delay_s: int, reveal: C.RevealRecord) -> pl.DataFrame:
    frame = edge_fn(base_dir, month, keys.select("token_key", "match_key", "ts_s"), delay_s=int(delay_s), reveal=reveal)
    return C.conform(frame, C.EDGE_ROW_SCHEMA)


def _delay_block(edges: pl.DataFrame, delay_s: int) -> dict[str, Any]:
    ci = H.cluster_bootstrap(edges.select("match_key", "edge_settle"), "edge_settle", cluster_col="match_key")
    return {
        "delay_s": int(delay_s),
        "n_decisions": int(edges.height),
        "n_settled": int(edges["edge_settle"].drop_nulls().len()),
        "mean": ci.mean,
        "lo": ci.lo,
        "hi": ci.hi,
        "n_clusters": int(ci.n_clusters),
    }


def _markouts(spine_win: pl.DataFrame, keys: pl.DataFrame, coverage_end: int) -> pl.DataFrame:
    """markout_<h>s = last print strictly before ts+h, minus ``a``; null when no print or beyond coverage."""

    out = keys.select("token_key", "ts_s")
    if keys.height == 0:
        for h in A.MARKOUT_HORIZONS:
            out = out.with_columns(pl.lit(None, dtype=pl.Float64).alias(f"markout_{h}s"))
        return out
    for h in A.MARKOUT_HORIZONS:
        queries = keys.select("token_key", (pl.col("ts_s") + h).alias("ts_s"))
        last = S.last_print_asof(spine_win, queries)["last_price"]
        tmp = keys.select(
            pl.col("ts_s"),
            pl.col("a").cast(pl.Float64),
            (pl.col("ts_s") + h).alias("_q"),
            last.alias("_lp"),
        )
        value = (
            pl.when((pl.col("_q") < coverage_end) & pl.col("_lp").is_not_null() & pl.col("a").is_not_null())
            .then(pl.col("_lp") - pl.col("a"))
            .otherwise(None)
            .cast(pl.Float64)
        )
        out = out.with_columns(tmp.select(value.alias(f"markout_{h}s")).to_series())
    return out


def _attribution_rows(
    trade_set: str,
    decisions: pl.DataFrame,
    edges: pl.DataFrame,
    spine_win: pl.DataFrame,
    coverage_end: int,
) -> pl.DataFrame:
    """ATTRIBUTION_SCHEMA rows for simulated trades (acted or random).

    ``cost_delay = a - m`` (executable ask at t+delay minus the market price at t, the schema's
    definition).  ``cost_spread_impact`` is not separable from an EDGE row and is null.
    ``cost_fee`` is the edge row's fee.  ``anticipated`` is the play label at the decision row.
    """

    joined = decisions.join(
        edges.select("token_key", "ts_s", "a", "fee", "edge_settle"), on=["token_key", "ts_s"], how="inner"
    )
    if joined.height == 0:
        return C.empty_frame(C.ATTRIBUTION_SCHEMA)
    markouts = _markouts(spine_win, joined.select("token_key", "ts_s", "a"), coverage_end)
    m_clip = pl.col("m").cast(pl.Float64).clip(LOGIT_CLIP, 1.0 - LOGIT_CLIP)
    rows = joined.with_columns(
        pl.lit(trade_set).alias("trade_set"),
        pl.lit(None, dtype=pl.Utf8).alias("wallet"),
        (m_clip / (1.0 - m_clip)).log().alias("logit_price"),
        pl.when(pl.col("label").is_null())
        .then(pl.lit(None, dtype=pl.Boolean))
        .otherwise(pl.col("label") == 1)
        .alias("anticipated"),
        (pl.col("a").cast(pl.Float64) - pl.col("m").cast(pl.Float64)).alias("cost_delay"),
        pl.lit(None, dtype=pl.Float64).alias("cost_spread_impact"),
        pl.col("fee").cast(pl.Float64).alias("cost_fee"),
    ).join(markouts, on=["token_key", "ts_s"], how="left")
    return C.conform(rows, C.ATTRIBUTION_SCHEMA)


def _coverage_end(manifest_months: set[str], month: str) -> int:
    nxt = _shift_month(month, 1)
    if nxt in manifest_months:
        return _month_start_s(_shift_month(nxt, 1))
    return _month_start_s(nxt)


def _window_months(manifest_months: set[str], month: str) -> list[str]:
    prev, nxt = _shift_month(month, -1), _shift_month(month, 1)
    return [m for m in (prev, month, nxt) if m in manifest_months]


def _log_loss_rows(test: pl.DataFrame) -> pl.DataFrame:
    """Per-row weighted terms for q and the market price on test rows with y, m and q."""

    rows = test.filter(pl.col("y").is_not_null() & pl.col("m").is_not_null() & pl.col("q").is_not_null())
    y = pl.col("y").cast(pl.Float64)
    pq = pl.col("q").cast(pl.Float64).clip(LL_CLIP, 1.0 - LL_CLIP)
    pm = pl.col("m").cast(pl.Float64).clip(LL_CLIP, 1.0 - LL_CLIP)
    return rows.select(
        "match_key",
        pl.col("weight").cast(pl.Float64).alias("w"),
        (-(y * pq.log() + (1.0 - y) * (1.0 - pq).log())).alias("ll_q"),
        (-(y * pm.log() + (1.0 - y) * (1.0 - pm).log())).alias("ll_market"),
    )


def _logloss_summary(parts: Sequence[pl.DataFrame]) -> dict[str, Any]:
    if not parts:
        per = pl.DataFrame(schema={"match_key": pl.Utf8, "ll_q": pl.Float64, "ll_market": pl.Float64})
        return {"q": None, "market": None, "n": 0, "per_match": per}
    allrows = pl.concat(parts)
    if allrows.height == 0:
        per = pl.DataFrame(schema={"match_key": pl.Utf8, "ll_q": pl.Float64, "ll_market": pl.Float64})
        return {"q": None, "market": None, "n": 0, "per_match": per}
    total_w = float(allrows["w"].sum())
    q_mean = float((allrows["ll_q"] * allrows["w"]).sum()) / total_w
    m_mean = float((allrows["ll_market"] * allrows["w"]).sum()) / total_w
    per = (
        allrows.group_by("match_key")
        .agg(
            ((pl.col("ll_q") * pl.col("w")).sum() / pl.col("w").sum()).alias("ll_q"),
            ((pl.col("ll_market") * pl.col("w")).sum() / pl.col("w").sum()).alias("ll_market"),
        )
        .sort("match_key")
    )
    return {"q": q_mean, "market": m_mean, "n": int(allrows.height), "per_match": per}


# ---------------------------------------------------------------------------
# feature directory resolution
# ---------------------------------------------------------------------------


def resolve_feature_dir(features_root: Path, variant: str) -> Path | None:
    """``features_root/<variant>`` when it holds month partitions, else the single ``<ver16>``
    subdirectory of it that does.  None when no partition exists; ambiguity raises."""

    base = Path(features_root) / variant
    if not base.is_dir():
        return None
    if any(p.is_dir() and p.name.startswith("month=") for p in base.iterdir()):
        return base
    candidates = sorted(
        p for p in base.iterdir() if p.is_dir() and any(c.name.startswith("month=") for c in p.iterdir())
    )
    if not candidates:
        return None
    if len(candidates) > 1:
        raise ValueError(f"several feature versions under {base}; pin one: {[c.name for c in candidates]}")
    return candidates[0]


# ---------------------------------------------------------------------------
# the run
# ---------------------------------------------------------------------------

_MATCHED_SCHEMA: C.Schema = {
    "match_key": pl.Utf8,
    "token_key": pl.Utf8,
    "edge_settle_model": pl.Float64,
    "edge_settle_random": pl.Float64,
    "ts_s": pl.Int64,
    "rnd_ts_s": pl.Int64,
}


def _new_bucket() -> dict[str, Any]:
    return {
        "acted_edge": [],
        "matched": [],
        "random_attr": [],
        "acted_attr": [],
        "baseline_edge": {"price_level": [], "momentum": [], "copy_all": []},
        "folds": [],
        "matched_stats": [],
        "sensitivity": [],
    }


def _has_months(path: Path) -> bool:
    return any(p.is_dir() and p.name.startswith("month=") for p in Path(path).iterdir())


def _check_utc(value: str) -> None:
    if not isinstance(value, str) or not value.endswith("Z"):
        raise ValueError(f"now_utc must be a UTC ISO-8601 string ending in 'Z': {value!r}")


def _load_skilled(skill_dir: Path, month: str) -> pl.DataFrame:
    path = Path(skill_dir) / "skilled_buys.parquet"
    if not path.is_file():
        raise FileNotFoundError(f"skilled buys missing: {path} (dataset 'skilled_buys'; run the skill step)")
    frame = C.conform(pl.read_parquet(path), C.SKILLED_BUYS_SCHEMA)
    return frame.filter(pl.col("month") == month)


def _spine_for(
    spine_fn: SpineFn, base_dir: Path, month: str, written: set[str], cache: dict[str, pl.DataFrame]
) -> pl.DataFrame:
    if month not in cache:
        cache.clear()  # memory: hold one month's spine window at a time
        cache[month] = spine_fn(base_dir, _window_months(written, month))
    return cache[month]


def _attribution_report(rows: pl.DataFrame) -> dict[str, Any]:
    if rows.height == 0:
        return {"decompose": {}, "cost_split": {}, "markout_curves": [], "trade_sets": []}
    return {
        "decompose": A.decompose(rows),
        "cost_split": A.cost_split(rows),
        "markout_curves": A.markout_curves(rows).to_dicts(),
        "trade_sets": sorted(rows["trade_set"].unique().to_list()),
    }


def run_r3(
    *,
    base_dir: Path,
    feat_dirs: Mapping[str, Path],
    skill_dir: Path,
    registration_path: Path,
    out_dir: Path,
    ledger_path: Path | None,
    now_utc: str,
    variants: Sequence[str] = GRID_VARIANTS,
    train_rate: float = 1.0,
    max_train_rows: int | None = None,
    seed: int = C.SEED,
    edge_rows_fn: EdgeFn = P.edge_rows_month,
    spine_fn: SpineFn = P.load_spine_months,
    n_test_matches: int | None = None,
    copied_trades: pl.DataFrame | None = None,
    fee_regime: str = (
        "fee_regime.historical_sports_rate evaluated at exec_ts per league; "
        "fee per share = rate * a * (1 - a) (target.build_edge_rows)"
    ),
) -> dict[str, Any]:
    """Run the registered R3 procedure and write results under ``out_dir/r3/``.

    ``feat_dirs`` maps grid variant to a directory of ``month=YYYY-MM/*.parquet`` parts; a
    variant without partitions is skipped and recorded.  ``n_test_matches`` defaults to
    ``pipeline.power_check``.  Returns the summary dict that is also written to
    ``<out_dir>/r3/summary.json``.
    """

    base_dir = Path(base_dir)
    out_root = Path(out_dir) / "r3"
    if not (0.0 < float(train_rate) <= 1.0):
        raise ValueError(f"train_rate must be in (0, 1]: {train_rate}")
    _check_utc(now_utc)
    reg = _load_registration(Path(registration_path))
    reg_hash = registration_hash(Path(registration_path))

    base_manifest = json.loads((base_dir / "manifest.json").read_text(encoding="utf-8"))
    written = set(base_manifest["months"])
    matches = C.conform(pl.read_parquet(base_dir / "matches.parquet"), C.MATCHES_SCHEMA)
    folds = H.make_folds(matches)
    if not folds:
        raise ValueError("no test folds: no test month present in the matches layer")

    available: dict[str, Path] = {}
    skipped: dict[str, str] = {}
    for variant in variants:
        if variant not in GRID_VARIANTS:
            raise ValueError(f"unknown grid variant {variant!r}; expected one of {GRID_VARIANTS}")
        path = feat_dirs.get(variant)
        if path is not None and Path(path).is_dir() and _has_months(Path(path)):
            available[variant] = Path(path)
        else:
            skipped[variant] = f"feature table for {variant} absent: no month=YYYY-MM partitions found"
    if not available:
        raise FileNotFoundError(f"no feature table available for variants {list(variants)}: {skipped}")

    primary_grid = DENSE_GRID if DENSE_GRID in available else BASE_GRID
    primary_fallback = (
        {"requested": DENSE_GRID, "used": BASE_GRID, "reason": skipped.get(DENSE_GRID, "dense features absent")}
        if DENSE_GRID in variants and primary_grid != DENSE_GRID
        else None
    )
    n_variants = len(available) * len(MODEL_VARIANTS) + len(C.DELAY_SENSITIVITY_S)
    variant_label = f"r3_all_registered:{n_variants}"
    code_sha, code_dirty = _code_state()

    # Reveals first: one record per test month, before any test-month outcome is read.
    reveals: dict[str, C.RevealRecord] = {
        fold.test_month: get_or_record_reveal(
            ledger_path,
            registration_hash=reg_hash,
            split=fold.test_month,
            variant=variant_label,
            code_sha=code_sha,
            code_dirty=code_dirty,
            now_utc=now_utc,
        )
        for fold in folds
    }

    if n_test_matches is None:
        n_test_matches = int(P.power_check(base_dir)["n_test_matches"])
    power = H.power_verdict(int(n_test_matches))
    spine_cache: dict[str, pl.DataFrame] = {}
    results_by_cell: dict[tuple[str, str], list[C.EvalResult]] = {}
    primary_attr: list[pl.DataFrame] = []
    cells: list[dict[str, Any]] = []

    for grid, feat_dir in available.items():
        is_primary = grid == primary_grid
        buckets = {mv: _new_bucket() for mv in MODEL_VARIANTS}
        ll_parts: list[pl.DataFrame] = []

        for fold in folds:
            test_month = fold.test_month
            reveal = reveals[test_month]
            split = H.split_matches(matches, fold, embargo_s=C.EMBARGO_S)
            train, eff_rate = _train_frame(
                feat_dir,
                list(fold.train_months),
                split["train"],
                train_rate=train_rate,
                seed=seed,
                max_train_rows=max_train_rows,
            )
            if train.height == 0:
                raise ValueError(f"fold {test_month}: no training rows after purge and embargo")
            _check_no_leak(train, fold, split["test"])
            test = load_features(feat_dir, test_month)
            if test.height == 0:
                raise ValueError(f"fold {test_month}: test month has no feature rows")

            # 2. play model (hazard for train and test), 3. edge model.
            # Plan §7 G2: with no skilled set there are no positive play labels; the play model
            # cannot be fitted, hazard is null (dropped by fit_q_model as an all-null feature)
            # and the hazard-gated variant has no decisions ('not_available').
            labelled = train.filter(pl.col("label").is_not_null())
            play_status = "ok"
            if labelled.height == 0 or int(labelled["label"].sum()) in (0, labelled.height):
                play_status = "no_positive_labels" if labelled.height == 0 or int(labelled["label"].sum()) == 0 else "single_class"
                train = train.with_columns(pl.lit(None, dtype=pl.Float64).alias("hazard"))
                test = test.with_columns(pl.lit(None, dtype=pl.Float64).alias("hazard"))
            else:
                play = PM.fit_play_model(labelled, list(C.MODEL_FEATURES))
                train = train.with_columns(PM.predict_hazard(play, train).alias("hazard"))
                test = test.with_columns(PM.predict_hazard(play, test).alias("hazard"))
            qmod = Q.fit_q_model(train, [*C.MODEL_FEATURES, "hazard"], price_col="m")
            test = test.with_columns(Q.predict_q(qmod, test, price_col="m").alias("q"))

            # 4. decisions; the gate is fixed on training hazards only.
            dec_in = _decision_input(test)
            decided = {"ungated": Q.decide(dec_in, theta=C.THETA, model_id=f"edge_q:{grid}:ungated")}
            cut = None
            if play_status == "ok":
                cut = weighted_quantile(train["hazard"].to_numpy(), train["weight"].to_numpy(), HAZARD_QUANTILE)
            if cut is None:
                gated = Q.decide(dec_in, theta=C.THETA, model_id=f"edge_q:{grid}:hazard_gated")
                decided["hazard_gated"] = gated.with_columns(pl.lit(False).alias("acted"))
            else:
                decided["hazard_gated"] = Q.decide(
                    dec_in,
                    theta=C.THETA,
                    hazard_quantile=HAZARD_QUANTILE,
                    hazard_cut=cut,
                    model_id=f"edge_q:{grid}:hazard_gated",
                )
            meta = test.select("token_key", "ts_s", "match_key", "league", "phase", "label", "m", "a_obs", "fee_obs")
            meta_nm = meta.drop("match_key")

            # 6. baselines (ungated, same test month).
            no_hazard = pl.lit(None, dtype=pl.Float64)
            pl_model = B.fit_price_level(train, price_col="m", y_col="y", weight_col="weight")
            mo_model = B.fit_momentum(train, price_col="m", y_col="y", weight_col="weight")
            base_frame = test.select("token_key", "match_key", "ts_s", "month", "a_obs", "fee_obs", "m")
            base_dec = {
                "price_level": _acted_keys(
                    Q.decide(
                        _decision_input(base_frame.with_columns(B.predict_price_level(pl_model, test, price_col="m").alias("q")), no_hazard),
                        theta=C.THETA,
                        model_id=f"baseline:{grid}:price_level",
                    )
                ),
                "momentum": _acted_keys(
                    Q.decide(
                        _decision_input(base_frame.with_columns(B.predict_momentum(mo_model, test, price_col="m").alias("q")), no_hazard),
                        theta=C.THETA,
                        model_id=f"baseline:{grid}:momentum",
                    )
                ),
                "copy_all": B.copy_all_decisions(_load_skilled(skill_dir, test_month)),
            }

            # 8. log-loss terms (test rows with y).
            ll_parts.append(_log_loss_rows(test))

            # 5./7. realised edge, matched random entries and attribution, per model variant.
            for mv in MODEL_VARIANTS:
                bucket = buckets[mv]
                acted_keys = _acted_keys(decided[mv])
                acted_meta = acted_keys.join(meta_nm, on=["token_key", "ts_s"], how="left")
                acted_edge = _edge(edge_rows_fn, base_dir, test_month, acted_keys, delay_s=C.DELAY_PRIMARY_S, reveal=reveal)
                bucket["acted_edge"].append(acted_edge)

                acted_p = acted_meta.select("token_key", "match_key", "ts_s", "phase", pl.col("a_obs").alias("price"))
                cand = meta.filter(pl.col("m").is_not_null()).select(
                    "token_key", "match_key", "ts_s", "phase", pl.col("m").alias("price")
                )
                matched = B.matched_random_entries(acted_p, cand, seed=seed)
                rnd_keys = matched.select("token_key", "match_key", "ts_s")
                rnd_edge = _edge(edge_rows_fn, base_dir, test_month, rnd_keys, delay_s=C.DELAY_PRIMARY_S, reveal=reveal)
                pairs = (
                    matched.select("token_key", "match_key", pl.col("ts_s").alias("rnd_ts_s"), pl.col("source_ts_s").alias("ts_s"))
                    .join(
                        rnd_edge.select("token_key", pl.col("ts_s").alias("rnd_ts_s"), pl.col("edge_settle").alias("edge_settle_random")),
                        on=["token_key", "rnd_ts_s"],
                        how="left",
                    )
                    .join(
                        acted_edge.select("token_key", "ts_s", pl.col("edge_settle").alias("edge_settle_model")),
                        on=["token_key", "ts_s"],
                        how="inner",
                    )
                    .select(list(_MATCHED_SCHEMA))
                )
                bucket["matched"].append(pairs)
                bucket["matched_stats"].append(
                    {
                        "test_month": test_month,
                        "n_acted": int(acted_keys.height),
                        "n_matched": int(pairs.height),
                        "n_acted_without_candidate": int(acted_p.drop_nulls().height - matched.height),
                    }
                )

                if is_primary and mv == "ungated":
                    spine_win = _spine_for(spine_fn, base_dir, test_month, written, spine_cache)
                    cov_end = _coverage_end(written, test_month)
                    bucket["acted_attr"].append(
                        _attribution_rows("acted", acted_meta, acted_edge, spine_win, cov_end)
                    )
                    rnd_meta = rnd_keys.join(meta_nm, on=["token_key", "ts_s"], how="left")
                    bucket["random_attr"].append(
                        _attribution_rows("random", rnd_meta, rnd_edge, spine_win, cov_end)
                    )

            # Baseline edge rows are the same for both model variants (ungated decisions).
            for name, keys in base_dec.items():
                edges = _edge(edge_rows_fn, base_dir, test_month, keys, delay_s=C.DELAY_PRIMARY_S, reveal=reveal)
                for mv in MODEL_VARIANTS:
                    buckets[mv]["baseline_edge"][name].append(edges)

            # 5. delay sensitivity: primary model only.
            if is_primary:
                primary_keys = _acted_keys(decided["ungated"])
                for delay in C.DELAY_SENSITIVITY_S:
                    edges = _edge(edge_rows_fn, base_dir, test_month, primary_keys, delay_s=int(delay), reveal=reveal)
                    buckets["ungated"]["sensitivity"].append({"test_month": test_month, **_delay_block(edges, int(delay))})

            for mv in MODEL_VARIANTS:
                buckets[mv]["folds"].append(
                    {
                        "test_month": test_month,
                        "model_variant": mv,
                        "train_months": list(fold.train_months),
                        "n_train_rows": int(train.height),
                        "n_train_matches": int(train["match_key"].n_unique()),
                        "n_test_rows": int(test.height),
                        "n_test_rows_with_y": int(test["y"].drop_nulls().len()),
                        "purged_matches": len(split["purged"]),
                        "embargoed_matches": len(split["embargoed"]),
                        "train_rate": float(train_rate),
                        "effective_train_rate": float(eff_rate),
                        "max_train_rows": max_train_rows,
                        "hazard_cut": cut,
                        "play_status": play_status,
                        "play": (
                            {
                                "n_train": play["n_train"],
                                "base_rate": play["base_rate"],
                                "all_null": play["all_null"],
                                "c": play["c"],
                                "coef": play["coef"],
                                "features": play["features"],
                            }
                            if play_status == "ok"
                            else None
                        ),
                        "q": {
                            "features": qmod["features"],
                            "dropped_features": qmod["dropped_features"],
                            "n_train": qmod["n_train"],
                            "n_dropped": qmod["n_dropped"],
                            "c": qmod["c"],
                            "coef": qmod["coef"],
                        },
                        "price_level_coef": pl_model["coef"],
                        "momentum_coef": mo_model["coef"],
                        "baseline_decisions": {k: int(v.height) for k, v in base_dec.items()},
                    }
                )

        logloss = _logloss_summary(ll_parts)
        ll_per = logloss["per_match"]
        for mv in MODEL_VARIANTS:
            bucket = buckets[mv]
            acted_all = _concat(bucket["acted_edge"], C.EDGE_ROW_SCHEMA)
            matched_all = _concat(bucket["matched"], _MATCHED_SCHEMA)
            baselines_all = {name: _concat(parts, C.EDGE_ROW_SCHEMA) for name, parts in bucket["baseline_edge"].items()}
            cell_dir = out_root / grid / mv
            _write_parquet(acted_all, cell_dir / "acted_edge_rows.parquet")
            for name, frame in baselines_all.items():
                _write_parquet(frame, cell_dir / "baselines" / f"{name}.parquet")
            _write_parquet(matched_all, cell_dir / "matched.parquet")
            _write_parquet(ll_per, cell_dir / "logloss.parquet")

            results = E.evaluate_registration(
                acted_all,
                matched=matched_all.select("match_key", "token_key", "edge_settle_model", "edge_settle_random"),
                baselines=baselines_all,
                logloss={"q": logloss["q"], "market": logloss["market"], "n": logloss["n"], "per_match": ll_per},
                n_test_matches=int(n_test_matches),
                registration_hash=reg_hash,
            )
            primary_cell = is_primary and mv == "ungated"
            extra = {
                "generated_utc": now_utc,
                "data_versions": {
                    "base": base_manifest["version"],
                    "features": {g: str(p) for g, p in available.items()},
                    "skill_dir": str(skill_dir),
                },
                "fee_regime": fee_regime,
                "ledger_reveal": None,
                "reveals": [dataclasses.asdict(reveals[f.test_month]) for f in folds],
                "grid_variant": grid,
                "model_variant": mv,
                "primary": primary_cell,
                "primary_grid": primary_grid,
                "primary_fallback": primary_fallback,
                "skipped_grid_variants": skipped,
                "variant_label": variant_label,
                "n_variants": n_variants,
                "train_rate": float(train_rate),
                "seed": int(seed),
                "delay_primary_s": int(C.DELAY_PRIMARY_S),
                "delay_sensitivity": bucket["sensitivity"] if primary_cell else [],
                "folds": bucket["folds"],
                "matched_stats": bucket["matched_stats"],
                "hazard_cuts": {f["test_month"]: f["hazard_cut"] for f in bucket["folds"] if "hazard_cut" in f},
                "power": power,
                "logloss": {"q": logloss["q"], "market": logloss["market"], "n": logloss["n"]},
            }
            layer_versions = {
                "base": str(base_manifest["version"]),
                "spine": str(base_manifest["spine_version"]),
                "contracts": C.CONTRACTS_VERSION,
                "run_models": BUILDER_VERSION,
                "pipeline": P.BUILDER_VERSION,
                "play_model": PM.BUILDER_VERSION,
                "q_model": Q.BUILDER_VERSION,
                "baselines": B.BUILDER_VERSION,
                "harness": H.BUILDER_VERSION,
                "evaluate": E.BUILDER_VERSION,
            }
            manifest = E.build_manifest(
                registration=reg,
                layer_versions=layer_versions,
                results=results,
                exec_mix={s: int((acted_all["exec_source"] == s).sum()) for s in C.EXEC_SOURCES},
                extra=_jsonable(extra),
            )
            atomic_write_json_indent(cell_dir / "R3_manifest.json", manifest)
            (cell_dir / "R3_note.md").write_text(E.render_note(manifest), encoding="utf-8")
            results_by_cell[(grid, mv)] = results
            if primary_cell:
                primary_attr = bucket["acted_attr"] + bucket["random_attr"]
            cells.append({"grid_variant": grid, "model_variant": mv, "primary": primary_cell, "n_acted": acted_all.height})

    # Attribution and feedback: primary model, plus the copied-trade rows when supplied.
    attr_parts = [*primary_attr]
    if copied_trades is not None:
        attr_parts.append(C.conform(copied_trades, C.ATTRIBUTION_SCHEMA))
    attr_rows = _concat(attr_parts, C.ATTRIBUTION_SCHEMA)
    attribution_report = _attribution_report(attr_rows)
    feedback_report = FB.anticipated_vs_surprise(attr_rows) if attr_rows.height else {}
    candidates = A.rank_candidates(attribution_report["decompose"]) if attribution_report["decompose"] else []
    out_root.mkdir(parents=True, exist_ok=True)
    (out_root / "feedback.md").write_text(FB.render_feedback(feedback_report, candidates), encoding="utf-8")

    verdicts = [
        {
            "grid_variant": grid,
            "model_variant": mv,
            "primary": grid == primary_grid and mv == "ungated",
            "test": r.test,
            "verdict": r.verdict,
            "n_matches": r.n_matches,
            "n_decisions": r.n_decisions,
            "ci_mean": r.ci.mean if r.ci else None,
            "ci_lo": r.ci.lo if r.ci else None,
            "ci_hi": r.ci.hi if r.ci else None,
            "mde": r.mde,
            "registration_hash": r.registration_hash,
        }
        for (grid, mv), results in results_by_cell.items()
        for r in results
    ]
    summary = {
        "builder_version": BUILDER_VERSION,
        "registration_hash": reg_hash,
        "variant_label": variant_label,
        "n_variants": n_variants,
        "generated_utc": now_utc,
        "primary_grid": primary_grid,
        "primary_fallback": primary_fallback,
        "skipped_grid_variants": skipped,
        "cells": cells,
        "reveals": [dataclasses.asdict(reveals[f.test_month]) for f in folds],
        "power": power,
        "n_test_matches": int(n_test_matches),
        "verdicts": verdicts,
        "attribution": attribution_report,
        "feedback_report": feedback_report,
        "candidates": candidates,
    }
    atomic_write_json_indent(out_root / "summary.json", _jsonable(summary))
    return summary
