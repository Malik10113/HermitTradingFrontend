"""Attribution (atom B3, plan §3.4).

Reads the frozen copy-trade entry-attribution artifact (read-only) and maps its
copied trades onto ``ATTRIBUTION_SCHEMA``; then decomposes edge, splits costs
and summarises markouts with match-cluster (and wallet-cluster) bootstrap CIs.

Facts about the artifact (``var/factors/copy_trade_entry_attribution_trades.parquet``,
probed 2026-12-15; 87,404 rows, 49 columns, no match_key, no token symbol, no
phase, no fee, no markout columns):

* ``token_key`` = ``condition_id:token_id``.  ``token_id`` is the artifact's own
  integer id; the artifact carries no YES/NO symbol, so the contract's
  ``{condition_id}:{YES|NO}`` key is not reproduced here (reported).
* ``match_key`` is joined from the trader tape (``condition_id -> match_key``,
  unique and complete for all 4,012 conditions); an unmapped condition fails
  closed.
* ``phase`` is not in the artifact and is left null (no per-row join was
  established); ``anticipated`` is null for copied rows (contract).
* ``cost_delay = copy_entry_raw_vwap - signal_price`` (executable ask minus the
  price at decision time).  ``cost_spread_impact = copy_entry_vwap -
  copy_entry_raw_vwap`` (the Conservative profile slippage, 10 bps with a 0.001
  floor).  ``cost_fee`` is null: the tape has no fee column.
* ``edge_settle = gross_pnl_usd / shares`` on rows that were held to settlement
  with no wallet sell and no unresolved shares (i.e. settlement payoff minus the
  paid price, fee excluded).  Other rows are null (unfilled for this measure).
* Markouts are not in the artifact; they are null.

Inference: all intervals are cluster bootstraps.  ``decompose`` is a registered
numpy stand-in for the plan's random-effects model: plain OLS with fixed effects,
with CIs from cluster bootstraps over ``match_key`` and over ``wallet``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Sequence

import numpy as np
import polars as pl

from backend.config import VAR_DIR
from backend.data.copy_trade.edge import contracts as C

BUILDER_VERSION = "edge.attribution.v1"

ARTIFACT_NAME = "copy_trade_entry_attribution_trades.parquet"
MANIFEST_SUFFIX = "_trades.parquet"
TAPE_PATH = VAR_DIR / "factors" / "trader_tape_events.parquet"
MARKOUT_HORIZONS = (30, 60, 300, 900)

_ARTIFACT_COLUMNS = [
    "cohort", "delay_seconds", "condition_id", "token_id", "wallet", "league", "entry_ts",
    "signal_price", "copy_entry_vwap", "copy_entry_raw_vwap", "shares", "shares_sold",
    "shares_unresolved", "gross_pnl_usd", "net_pnl_excl_fees_usd", "slippage_cost_usd",
]


def _default_artifact() -> Path:
    return VAR_DIR / "factors" / ARTIFACT_NAME


def _read_manifest(artifact: Path) -> dict[str, Any]:
    """The artifact's own JSON manifest (``copy_trade_entry_attribution.json``)."""

    stem = artifact.name.removesuffix(MANIFEST_SUFFIX)
    manifest = artifact.with_name(stem + ".json")
    if not manifest.exists():
        raise FileNotFoundError(f"attribution manifest missing: {manifest}")
    return json.loads(manifest.read_text())


def _condition_match_map(tape: Path) -> pl.DataFrame:
    """``condition_id -> match_key`` from the trader tape (two projected columns)."""

    mapping = (
        pl.scan_parquet(tape).select(["condition_id", "match_key"]).drop_nulls().unique().collect()
    )
    dup = (
        mapping.group_by("condition_id").agg(pl.len().alias("n"))
        .filter(pl.col("n") > 1)
    )
    if dup.height:
        raise ValueError(f"condition_id maps to several match_keys in {tape}: {dup.height} conditions")
    return mapping.unique(subset=["condition_id"], keep="any", maintain_order=True)


def _reproduction_check(frame: pl.DataFrame, manifest: dict[str, Any] | None = None) -> dict[str, Any]:
    """Verify a mapped frame against the artifact's own numbers.

    ``frame`` is the intermediate frame from :func:`load_copied_trades` and must
    carry ``design`` (cohort), ``delay_seconds`` and, for the net check, ``gross_pnl_usd``,
    ``slippage_cost_usd`` and ``net_pnl_excl_fees_usd``.  Counts by (design, delay) are
    compared with the manifest's ``cohorts[*].by_delay[*].filled``; the stored net
    column is compared with ``gross_pnl_usd - slippage_cost_usd`` within 1e-9 and the
    null pattern must match.  ``ok`` is False on any mismatch.
    """

    result: dict[str, Any] = {"ok": True, "n_rows": frame.height}

    got = {
        (str(c), int(d)): int(n)
        for c, d, n in frame.group_by(["design", "delay_seconds"]).agg(pl.len().alias("n")).iter_rows()
    }
    if manifest is None:
        result["count_check"] = "skipped"
        result["count_mismatches"] = []
    else:
        want = {
            (cohort, int(block["delay_seconds"])): int(block["filled"])
            for cohort, body in manifest["cohorts"].items()
            for block in body["by_delay"]
        }
        # an absent (design, delay) group is a count of 0 rows, not a missing value
        mismatches = [
            {"design": c, "delay_s": d, "got": got.get((c, d), 0), "want": want.get((c, d), 0)}
            for c, d in sorted(set(got) | set(want), key=lambda k: (k[0], k[1]))
            if got.get((c, d), 0) != want.get((c, d), 0)
        ]
        result["count_check"] = "done"
        result["count_mismatches"] = mismatches
        if mismatches:
            result["ok"] = False

    needed = {"gross_pnl_usd", "slippage_cost_usd", "net_pnl_excl_fees_usd"}
    if needed <= set(frame.columns):
        recomputed = pl.col("gross_pnl_usd") - pl.col("slippage_cost_usd")
        both = frame.select(recomputed.alias("re"), pl.col("net_pnl_excl_fees_usd").alias("net"))
        valid = both.filter(pl.col("re").is_not_null() & pl.col("net").is_not_null())
        max_err = (
            float((valid["re"] - valid["net"]).abs().max()) if valid.height else 0.0
        )
        null_mismatch = int(
            both.filter(pl.col("re").is_null() != pl.col("net").is_null()).height
        )
        result["net_check"] = "done"
        result["net_checked"] = valid.height
        result["max_net_abs_err"] = max_err
        result["net_null_mismatches"] = null_mismatch
        if max_err > 1e-9 or null_mismatch:
            result["ok"] = False
    else:
        result["net_check"] = "skipped"
    return result


def load_copied_trades(path: Path | None = None) -> pl.DataFrame:
    """Read var/factors/copy_trade_entry_attribution_trades.parquet read-only; reproduce its trade
    set (count by design/delay matches the artifact) as copied rows.

    Raises ``ValueError`` if the reproduction check fails, if a condition cannot be
    mapped to a match, or if the trade-set counts differ from the manifest.
    """

    artifact = Path(path) if path is not None else _default_artifact()
    raw = pl.read_parquet(artifact, columns=_ARTIFACT_COLUMNS)
    manifest = _read_manifest(artifact)
    matches = _condition_match_map(TAPE_PATH)
    joined = raw.join(matches, on="condition_id", how="left", validate="m:1")
    unmapped = joined.filter(pl.col("match_key").is_null()).height
    if unmapped:
        raise ValueError(f"{unmapped} artifact rows have a condition_id with no tape match_key")

    settled = (
        (pl.col("shares_sold") == 0)
        & (pl.col("shares_unresolved") == 0)
        & (pl.col("shares") > 0)
        & pl.col("gross_pnl_usd").is_not_null()
    )
    frame = joined.select(
        pl.col("cohort").alias("design"),
        "delay_seconds",
        pl.lit("copied").alias("trade_set"),
        (pl.col("condition_id") + ":" + pl.col("token_id").cast(pl.Utf8)).alias("token_key"),
        "match_key",
        "wallet",
        pl.col("entry_ts").alias("ts_s"),
        "league",
        pl.lit(None, dtype=pl.Utf8).alias("phase"),
        (pl.col("copy_entry_vwap") / (1.0 - pl.col("copy_entry_vwap"))).log().alias("logit_price"),
        pl.lit(None, dtype=pl.Boolean).alias("anticipated"),
        pl.when(settled).then(pl.col("gross_pnl_usd") / pl.col("shares")).otherwise(None)
        .cast(pl.Float64).alias("edge_settle"),
        (pl.col("copy_entry_raw_vwap") - pl.col("signal_price")).alias("cost_delay"),
        (pl.col("copy_entry_vwap") - pl.col("copy_entry_raw_vwap")).alias("cost_spread_impact"),
        pl.lit(None, dtype=pl.Float64).alias("cost_fee"),
        pl.lit(None, dtype=pl.Float64).alias("markout_30s"),
        pl.lit(None, dtype=pl.Float64).alias("markout_60s"),
        pl.lit(None, dtype=pl.Float64).alias("markout_300s"),
        pl.lit(None, dtype=pl.Float64).alias("markout_900s"),
        "gross_pnl_usd",
        "slippage_cost_usd",
        "net_pnl_excl_fees_usd",
    )
    check = _reproduction_check(frame, manifest)
    if not check["ok"]:
        raise ValueError(f"attribution reproduction check failed: {check}")
    out = C.conform(frame, C.ATTRIBUTION_SCHEMA).sort(["ts_s", "token_key", "wallet"], nulls_last=True)
    C.check_schema(out, C.ATTRIBUTION_SCHEMA)
    return out


# ---------------------------------------------------------------------------
# Cluster-bootstrap helpers (private; numpy only).
# ---------------------------------------------------------------------------


def _cluster_codes(keys: Sequence[Any]) -> np.ndarray:
    """Integer cluster codes.  A null key is its own singleton cluster."""

    labels = np.array([str(k) if k is not None else f"__row{i}" for i, k in enumerate(keys)])
    _, codes = np.unique(labels, return_inverse=True)
    return codes.astype(np.int64)


def _boot_ols(X: np.ndarray, y: np.ndarray, codes: np.ndarray, n_boot: int, seed: int) -> np.ndarray:
    """Cluster bootstrap of OLS coefficients from per-cluster sufficient statistics."""

    n_clusters = int(codes.max()) + 1
    k = X.shape[1]
    gram = np.zeros((n_clusters, k, k))
    moment = np.zeros((n_clusters, k))
    for i in range(k):
        moment[:, i] = np.bincount(codes, weights=X[:, i] * y, minlength=n_clusters)
        for j in range(i, k):
            v = np.bincount(codes, weights=X[:, i] * X[:, j], minlength=n_clusters)
            gram[:, i, j] = v
            gram[:, j, i] = v
    rng = np.random.default_rng(seed)
    out = np.empty((n_boot, k))
    for b in range(n_boot):
        draws = rng.integers(0, n_clusters, size=n_clusters)
        counts = np.bincount(draws, minlength=n_clusters).astype(np.float64)
        out[b] = np.linalg.pinv(np.tensordot(counts, gram, axes=1)) @ (counts @ moment)
    return out


def _cluster_mean_ci(values: np.ndarray, codes: np.ndarray, n_boot: int, seed: int) -> dict[str, Any]:
    """Mean of non-NaN ``values`` with a cluster-bootstrap percentile CI (95%).

    Returns ``mean/lo/hi`` as None when there is no non-missing value (never 0).
    """

    valid = ~np.isnan(values)
    n_rows = int(valid.sum())
    if n_rows == 0:
        return {"mean": None, "lo": None, "hi": None, "n_clusters": 0, "n_rows": 0}
    n_clusters = int(codes.max()) + 1
    sums = np.bincount(codes, weights=np.where(valid, values, 0.0), minlength=n_clusters)
    counts = np.bincount(codes, weights=valid.astype(np.float64), minlength=n_clusters)
    rng = np.random.default_rng(seed)
    boot = np.empty(n_boot)
    for b in range(n_boot):
        draws = np.bincount(rng.integers(0, n_clusters, size=n_clusters), minlength=n_clusters)
        den = float(draws @ counts)
        boot[b] = float(draws @ sums) / den if den > 0 else np.nan
    lo, hi = np.nanquantile(boot, [0.025, 0.975])
    return {
        "mean": float(sums.sum() / counts.sum()),
        "lo": float(lo),
        "hi": float(hi),
        "n_clusters": int((counts > 0).sum()),
        "n_rows": n_rows,
    }


def _floats(frame: pl.DataFrame, column: str) -> np.ndarray:
    return frame[column].cast(pl.Float64).fill_null(float("nan")).to_numpy()


def _trade_sets(rows: pl.DataFrame) -> list[str]:
    return sorted(rows["trade_set"].drop_nulls().unique().to_list())


# ---------------------------------------------------------------------------
# Public API.
# ---------------------------------------------------------------------------


def decompose(rows: pl.DataFrame, *, n_boot: int = C.BOOTSTRAP_N, seed: int = C.SEED) -> dict[str, Any]:
    """Per-trade OLS of edge_settle on logit price, league, phase, anticipated (fixed effects) with
    cluster bootstrap by match and by wallet (numpy only; registered stand-in for random effects).

    This is a numpy OLS with fixed-effect dummies and cluster-bootstrap intervals; it is the
    registered stand-in for the plan's random-effects model, not that model.

    Design per trade set: intercept, ``logit_price``, league dummies (first sorted level dropped),
    phase dummies (first level dropped; rows with a null phase are excluded when any phase is
    present), ``anticipated`` (0/1) and ``anticipated_null`` (indicator for null) when
    ``anticipated`` has any non-null value.  Constant non-intercept columns are dropped.
    Rows with null edge_settle, logit_price or league are excluded.  Bootstrap seeds: ``seed``
    for match clusters, ``seed + 1`` for wallet clusters.

    Returns ``{trade_set: {"coef": {name: {est, lo_match, hi_match, lo_wallet, hi_wallet}},
    "n", "n_matches", "n_wallets", "k"}}``; ``lo_wallet``/``hi_wallet`` are None when no wallet
    is present.  A trade set with too few rows or clusters returns ``coef = {}`` and a
    ``skipped`` reason.
    """

    report: dict[str, Any] = {}
    for trade_set in _trade_sets(rows):
        sub = rows.filter(pl.col("trade_set") == trade_set)
        sub = sub.filter(
            pl.col("edge_settle").is_not_null()
            & pl.col("logit_price").is_not_null()
            & pl.col("league").is_not_null()
        )
        phase_levels = sorted(sub["phase"].drop_nulls().unique().to_list())
        if phase_levels:
            sub = sub.filter(pl.col("phase").is_not_null())
        n = sub.height
        if n == 0:
            report[trade_set] = {"coef": {}, "n": 0, "n_matches": 0, "n_wallets": 0, "k": 0, "skipped": "no_rows"}
            continue

        match_codes = _cluster_codes(sub["match_key"].to_list())
        n_matches = int(match_codes.max()) + 1
        wallets = sub["wallet"].to_list()
        wallet_codes = _cluster_codes(wallets) if any(w is not None for w in wallets) else None
        n_wallets = int(wallet_codes.max()) + 1 if wallet_codes is not None else 0

        league_levels = sorted(sub["league"].unique().to_list())
        columns: dict[str, np.ndarray] = {
            "intercept": np.ones(n),
            "logit_price": sub["logit_price"].cast(pl.Float64).to_numpy(),
        }
        for level in league_levels[1:]:
            columns[f"league:{level}"] = (sub["league"] == level).cast(pl.Float64).to_numpy()
        for level in phase_levels[1:]:
            columns[f"phase:{level}"] = (sub["phase"] == level).cast(pl.Float64).to_numpy()
        anticipated = sub["anticipated"]
        if anticipated.drop_nulls().len() > 0:
            columns["anticipated"] = anticipated.fill_null(False).cast(pl.Float64).to_numpy()
            columns["anticipated_null"] = anticipated.is_null().cast(pl.Float64).to_numpy()

        names = list(columns)
        full = np.column_stack([columns[name] for name in names])
        kept = [0] + [i for i in range(1, full.shape[1]) if full[:, i].std() > 0]
        X = full[:, kept]
        names = [names[i] for i in kept]
        k = X.shape[1]
        if n <= k or n_matches < 2:
            report[trade_set] = {
                "coef": {}, "n": n, "n_matches": n_matches, "n_wallets": n_wallets, "k": k,
                "skipped": "too_few_rows_or_clusters",
            }
            continue

        y = sub["edge_settle"].cast(pl.Float64).to_numpy()
        beta = np.linalg.lstsq(X, y, rcond=None)[0]
        boot_m = _boot_ols(X, y, match_codes, n_boot, seed)
        boot_w = _boot_ols(X, y, wallet_codes, n_boot, seed + 1) if wallet_codes is not None else None
        coef: dict[str, Any] = {}
        for j, name in enumerate(names):
            lo_m, hi_m = np.quantile(boot_m[:, j], [0.025, 0.975])
            entry: dict[str, Any] = {
                "est": float(beta[j]),
                "lo_match": float(lo_m),
                "hi_match": float(hi_m),
                "lo_wallet": None,
                "hi_wallet": None,
            }
            if boot_w is not None:
                lo_w, hi_w = np.quantile(boot_w[:, j], [0.025, 0.975])
                entry["lo_wallet"] = float(lo_w)
                entry["hi_wallet"] = float(hi_w)
            coef[name] = entry
        report[trade_set] = {"coef": coef, "n": n, "n_matches": n_matches, "n_wallets": n_wallets, "k": k}
    return report


def cost_split(rows: pl.DataFrame) -> dict[str, Any]:
    """Mean delay / spread+impact / fee costs per trade set, with match-cluster CIs.

    Means are over non-null values only (a null is never 0).  ``unfilled_share`` is the share
    of all rows of the trade set whose edge_settle is null, with a match-cluster CI.  Returns
    ``{trade_set: {cost_delay|cost_spread_impact|cost_fee|unfilled_share: {mean, lo, hi,
    n_clusters, n_rows}}}``.
    """

    out: dict[str, Any] = {}
    for trade_set in _trade_sets(rows):
        sub = rows.filter(pl.col("trade_set") == trade_set)
        codes = _cluster_codes(sub["match_key"].to_list())
        block: dict[str, Any] = {}
        for name in ("cost_delay", "cost_spread_impact", "cost_fee"):
            block[name] = _cluster_mean_ci(_floats(sub, name), codes, C.BOOTSTRAP_N, C.SEED)
        unfilled = sub["edge_settle"].is_null().cast(pl.Float64).to_numpy()
        block["unfilled_share"] = _cluster_mean_ci(unfilled, codes, C.BOOTSTRAP_N, C.SEED)
        out[trade_set] = block
    return out


def markout_curves(rows: pl.DataFrame, *, by: Sequence[str] = ('trade_set', 'phase')) -> pl.DataFrame:
    """Mean markout at 30/60/300/900 s by state, with match-cluster CIs.

    Long frame ``[by..., horizon_s, mean, lo, hi, n]``; ``mean/lo/hi`` are null and ``n`` is 0
    when a group has no non-null markout at that horizon.  Groups are emitted in sorted key
    order.
    """

    by = list(by)
    schema: dict[str, pl.DataType] = {c: rows.schema[c] for c in by}
    schema.update({"horizon_s": pl.Int32, "mean": pl.Float64, "lo": pl.Float64, "hi": pl.Float64, "n": pl.Int64})
    records: list[dict[str, Any]] = []
    parts = rows.partition_by(by, as_dict=True, maintain_order=True)
    for key in sorted(parts, key=lambda k: tuple("" if v is None else str(v) for v in k)):
        group = parts[key]
        key_tuple = key if isinstance(key, tuple) else (key,)
        codes = _cluster_codes(group["match_key"].to_list())
        for horizon in MARKOUT_HORIZONS:
            stats = _cluster_mean_ci(_floats(group, f"markout_{horizon}s"), codes, C.BOOTSTRAP_N, C.SEED)
            record = dict(zip(by, key_tuple))
            record.update({"horizon_s": horizon, "mean": stats["mean"], "lo": stats["lo"], "hi": stats["hi"], "n": stats["n_rows"]})
            records.append(record)
    return pl.DataFrame(records, schema=schema)


def rank_candidates(report: dict[str, Any]) -> list[dict[str, Any]]:
    """Ranked candidate features/states (document only).

    Each non-intercept coefficient of a :func:`decompose` report becomes
    ``{name, effect, lo, hi, source}`` with the match-cluster CI.  Candidates whose CI excludes 0
    come first, each group by descending ``abs(effect)``, ties by name.
    """

    candidates: list[tuple[bool, dict[str, Any]]] = []
    for trade_set, block in report.items():
        for name, stats in (block.get("coef") or {}).items():
            if name == "intercept":
                continue
            lo, hi = stats["lo_match"], stats["hi_match"]
            significant = lo is not None and hi is not None and (lo > 0 or hi < 0)
            candidates.append(
                (
                    significant,
                    {
                        "name": f"{trade_set}:{name}",
                        "effect": stats["est"],
                        "lo": lo,
                        "hi": hi,
                        "source": f"decompose:{trade_set}",
                    },
                )
            )
    candidates.sort(key=lambda item: (not item[0], -abs(item[1]["effect"]), item[1]["name"]))
    return [entry for _, entry in candidates]
