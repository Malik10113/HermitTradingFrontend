"""Attribution (atom B3, plan §3.4).

Reads the frozen copy-trade entry-attribution artifact (read-only) and maps its
copied trades onto ``ATTRIBUTION_SCHEMA``; then decomposes edge, splits costs
and summarises markouts with match-cluster (and wallet-cluster) bootstrap CIs.

Facts about the artifact (``var/factors/copy_trade_entry_attribution_trades.parquet``,
87,404 rows, probed 2026-12-15):

* ``token_symbol`` is recovered from ``token_id`` parity.  ``model.add_token_ids``
  defines ``token_id = condition_code * 2 + (token_symbol == "NO")``, so odd is NO
  and even is YES.  Probe: 5,000 sampled rows joined to the trader tape on
  (wallet, condition_id, signal_ts) with side BUY; every matched row agrees with its
  parity symbol (100 %).  ``token_key = contracts.token_key(condition_id, symbol)``.
* ``match_key`` comes from the trader tape per ``condition_id``; a condition with no
  tape match fails closed.
* ``y`` (token settlement) and the tape league fallback come from ``trader_tape_events``
  per ``(condition_id, token_symbol)``.  Unresolved ``y`` keeps the row with a null edge.
* ``edge_settle = y - copy_entry_vwap - fee``; ``fee = target.fee_per_share(copy_entry_vwap,
  fee_regime.historical_sports_rate(entry_ts, league))``.  Held to settlement: policy exits
  are not netted out.
* ``phase`` is read from ``match_lifecycle`` at ``signal_ts``.
* ``cost_delay = copy_entry_raw_vwap - signal_price`` (price drift over the delay) and
  ``cost_spread_impact = copy_entry_vwap - copy_entry_raw_vwap`` (execution slippage), so the
  two are additive: ``cost_delay + cost_spread_impact = copy_entry_vwap - signal_price``.
* Markouts are not in the artifact; they stay null.  ``anticipated`` is null for copied rows.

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

from backend import config
from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge import target as T

BUILDER_VERSION = "edge.attribution.v1"

ARTIFACT_NAME = "copy_trade_entry_attribution_trades.parquet"
MANIFEST_SUFFIX = "_trades.parquet"
TAPE_NAME = "trader_tape_events.parquet"
MARKOUT_HORIZONS = (30, 60, 300, 900)

_ARTIFACT_COLUMNS = [
    "cohort", "delay_seconds", "condition_id", "token_id", "wallet", "league", "signal_ts", "entry_ts",
    "signal_price", "copy_entry_vwap", "copy_entry_raw_vwap", "gross_pnl_usd", "slippage_cost_usd",
    "net_pnl_excl_fees_usd",
]
_LIFECYCLE_COLUMNS = ["match_key", "actual_kickoff_utc", "actual_end_utc"]


def _default_artifact() -> Path:
    """Resolved at call time so ``config.VAR_DIR`` can be redirected (tests, probes)."""

    return Path(config.VAR_DIR) / "factors" / ARTIFACT_NAME


def _tape_path() -> Path:
    return Path(config.VAR_DIR) / "factors" / TAPE_NAME


def _lifecycle_path() -> Path:
    return Path(config.LIFECYCLE_PATH)


def _require(path: Path, dataset: str) -> Path:
    """Fail with a message naming the dataset (AGENTS §4: no silent fallback)."""

    if not path.exists():
        raise FileNotFoundError(f"{dataset} missing: {path}")
    return path


def _read_manifest(artifact: Path) -> dict[str, Any]:
    """The artifact's own JSON manifest (``copy_trade_entry_attribution.json``)."""

    stem = artifact.name.removesuffix(MANIFEST_SUFFIX)
    manifest = artifact.with_name(stem + ".json")
    if not manifest.exists():
        raise FileNotFoundError(f"attribution manifest missing: {manifest}")
    return json.loads(manifest.read_text())


def _tape_tokens(tape: Path) -> pl.DataFrame:
    """[condition_id, token_symbol, match_key, league, y] per token, from one streaming projection.

    ``y`` is the token settlement where ``settlement_known`` and null otherwise.  A token
    whose tape rows disagree on match, league or settlement raises ``ValueError``; so does a
    condition that maps to several matches.
    """

    _require(tape, "trader_tape_events")
    known = pl.col("settlement_known").fill_null(False)
    grouped = (
        pl.scan_parquet(tape)
        .select(["condition_id", "token_symbol", "match_key", "league", "token_settlement", "settlement_known"])
        .filter(pl.col("condition_id").is_not_null() & pl.col("token_symbol").is_not_null())
        .group_by(["condition_id", "token_symbol"])
        .agg(
            pl.col("match_key").drop_nulls().n_unique().alias("_n_match"),
            pl.col("match_key").drop_nulls().first().alias("match_key"),
            pl.col("league").drop_nulls().n_unique().alias("_n_league"),
            pl.col("league").drop_nulls().first().alias("league"),
            pl.col("token_settlement").filter(known).drop_nulls().n_unique().alias("_n_y"),
            pl.col("token_settlement").filter(known).drop_nulls().first().alias("y"),
        )
        .collect(engine="streaming")
    )
    bad = grouped.filter((pl.col("_n_match") > 1) | (pl.col("_n_league") > 1) | (pl.col("_n_y") > 1))
    if bad.height:
        raise ValueError(
            f"trader_tape_events has conflicting match/league/settlement for {bad.height} tokens in {tape}"
        )
    multi = (
        grouped.filter(pl.col("match_key").is_not_null())
        .group_by("condition_id")
        .agg(pl.col("match_key").n_unique().alias("n"))
        .filter(pl.col("n") > 1)
    )
    if multi.height:
        raise ValueError(f"condition_id maps to several match_keys in {tape}: {multi.height} conditions")
    return grouped.select(["condition_id", "token_symbol", "match_key", "league", "y"]).with_columns(
        pl.col("y").cast(pl.Float64)
    )


def _condition_match(tokens: pl.DataFrame) -> pl.DataFrame:
    """``condition_id -> match_key`` from the per-token tape projection (unique by condition)."""

    return (
        tokens.filter(pl.col("match_key").is_not_null())
        .select(["condition_id", "match_key"])
        .unique(subset=["condition_id"], keep="any", maintain_order=True)
    )


def _lifecycle_bounds(path: Path) -> pl.DataFrame:
    """match_lifecycle read directly -> [match_key, kickoff_s, end_s] (UTC epoch seconds)."""

    _require(path, "match_lifecycle")
    raw = pl.read_parquet(path, columns=_LIFECYCLE_COLUMNS)
    for col in ("actual_kickoff_utc", "actual_end_utc"):
        dtype = raw.schema[col]
        if not isinstance(dtype, pl.Datetime) or dtype.time_zone != "UTC":
            raise ValueError(f"match_lifecycle.{col} must be a UTC-aware datetime; got {dtype}")
    frame = raw.select(
        pl.col("match_key").cast(pl.Utf8),
        pl.col("actual_kickoff_utc").dt.epoch("s").cast(pl.Int64).alias("kickoff_s"),
        pl.col("actual_end_utc").dt.epoch("s").cast(pl.Int64).alias("end_s"),
    )
    dupes = frame.filter(pl.col("match_key").is_duplicated())
    if dupes.height:
        raise ValueError(f"match_lifecycle has duplicate match_key rows: {dupes['match_key'].unique().to_list()[:5]}")
    return frame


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
    """Read the entry-attribution artifact read-only and map its trades onto ATTRIBUTION_SCHEMA.

    Per row: ``token_symbol`` from ``token_id`` parity; ``token_key``; ``match_key`` and the
    settlement ``y`` from the trader tape; ``league`` from the artifact, else the tape; ``fee``
    from ``target.attach_fees`` at ``entry_ts``; ``phase`` from ``match_lifecycle`` at
    ``signal_ts``.  ``ts_s`` is ``entry_ts``.  Unresolved settlement keeps the row with a null
    ``edge_settle``.

    Raises ``FileNotFoundError`` naming the dataset when the artifact, the tape or the lifecycle
    is missing.  Raises ``ValueError`` if a condition cannot be mapped to a match, if a null
    ``token_id`` makes the symbol unrecoverable, or if the reproduction check (trade-set counts
    by cohort/delay against the manifest, and the net-PnL identity) fails.
    """

    artifact = _require(Path(path) if path is not None else _default_artifact(), "copy_trade_entry_attribution_trades")
    raw = pl.read_parquet(artifact, columns=_ARTIFACT_COLUMNS)
    manifest = _read_manifest(artifact)

    null_ids = raw.filter(pl.col("token_id").is_null()).height
    if null_ids:
        raise ValueError(f"{null_ids} artifact rows have a null token_id; token_symbol cannot be recovered")

    tokens = _tape_tokens(_tape_path())
    conditions = _condition_match(tokens)
    rows = (
        raw.with_columns(
            pl.when(pl.col("token_id") % 2 == 1).then(pl.lit("NO")).otherwise(pl.lit("YES")).alias("token_symbol")
        )
        .join(conditions, on="condition_id", how="left", validate="m:1")
    )
    unmapped = rows.filter(pl.col("match_key").is_null()).height
    if unmapped:
        raise ValueError(f"{unmapped} artifact rows have a condition_id with no tape match_key")
    rows = rows.join(
        tokens.select(["condition_id", "token_symbol", pl.col("league").alias("tape_league"), "y"]),
        on=["condition_id", "token_symbol"],
        how="left",
        validate="m:1",
    )

    priced = rows.with_columns(
        pl.concat_str([pl.col("condition_id"), pl.col("token_symbol")], separator=":").alias("token_key"),
        pl.coalesce([pl.col("league"), pl.col("tape_league")]).alias("league_resolved"),
        pl.col("entry_ts").alias("exec_ts_s"),
        pl.col("copy_entry_vwap").alias("a"),
    )
    # fee per share = rate(entry_ts, league) * a * (1 - a); attach_fees is target's own rule.
    priced = T.attach_fees(priced, league_col="league_resolved")
    priced = priced.join(_lifecycle_bounds(_lifecycle_path()), on="match_key", how="left", validate="m:1")

    ts = pl.col("signal_ts")
    phase = (
        pl.when(ts.is_null() | pl.col("kickoff_s").is_null() | pl.col("end_s").is_null())
        .then(pl.lit("unknown"))
        .when(ts < pl.col("kickoff_s"))
        .then(pl.lit("pre_match"))
        .when(ts < pl.col("end_s"))
        .then(pl.lit("in_play"))
        .otherwise(pl.lit("post_match"))
    )
    vwap = pl.col("copy_entry_vwap")
    frame = priced.select(
        pl.col("cohort").alias("design"),
        "delay_seconds",
        pl.lit("copied").alias("trade_set"),
        "token_key",
        "match_key",
        "wallet",
        pl.col("entry_ts").alias("ts_s"),
        pl.col("league_resolved").alias("league"),
        phase.alias("phase"),
        (vwap / (1.0 - vwap)).log().alias("logit_price"),
        pl.lit(None, dtype=pl.Boolean).alias("anticipated"),
        pl.when(pl.col("y").is_not_null() & pl.col("fee").is_not_null() & vwap.is_not_null())
        .then(pl.col("y") - vwap - pl.col("fee"))
        .otherwise(None)
        .cast(pl.Float64)
        .alias("edge_settle"),
        (pl.col("copy_entry_raw_vwap") - pl.col("signal_price")).alias("cost_delay"),
        (vwap - pl.col("copy_entry_raw_vwap")).alias("cost_spread_impact"),
        pl.col("fee").cast(pl.Float64).alias("cost_fee"),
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


# ---------------------------------------------------------------------------
# Edge v2 addition (roadmap 2026-12-15, DESIGN_V2 §2).  Stub in F1-S.
# ---------------------------------------------------------------------------


LEDGER_IDENTITY_TOL = 1e-9
_LEDGER_NUMERIC_INPUTS = (
    "y", "entry_price", "own_fee", "price_before", "price_at", "footprint", "residual",
    "clock_drift", "news_jump", "fill_price", "resp_fee", "realised_edge",
)


def ledger_rows(events: pl.DataFrame, picture: pl.DataFrame, response: pl.DataFrame) -> pl.DataFrame:
    """ATTRIB_LEDGER_SCHEMA rows: one per taker hold that was acted, filled and resolved.

    Selection: ``response`` rows with ``action == 'take_hold'``, ``acted`` true and
    ``realised_edge`` not null, joined to ``picture`` on ``(event_id, delay_s)`` and to
    ``events`` on ``event_id``.  Per share, with ``own_fee = target.fee_per_share(entry_price,
    rate)`` where ``rate = fee_regime.historical_sports_rate(t0_s, league)`` (via
    ``target.attach_fees``):

        own_edge      = y - entry_price - own_fee
        absorbed      = (price_before - entry_price) + footprint + residual
        clock_news    = clock_drift + news_jump
        spread_impact = fill_price - price_at
        fee           = response.fee - own_fee

    The identity ``realised_edge = own_edge - absorbed - clock_news - spread_impact - fee`` is
    asserted to ``LEDGER_IDENTITY_TOL`` on every kept row; a violation raises ``AssertionError``
    naming the offending event_id(s).  ``realised_edge`` is taken from the response, so the check
    tests the decomposition, not a recomputation of the outcome.

    Missing data is never filled.  A selected response row is DROPPED (not zero-filled and not
    identity-checked) when it has no picture row at its delay or when any of the twelve numeric
    inputs in ``_LEDGER_NUMERIC_INPUTS`` is null (including a null t0_s or league, which leaves
    the fee rate unknown).  The schema is fixed, so no drop count is carried; callers can compare
    row counts with the selected response count.  Nullable metadata (wallet, p_skilled, phase,
    price_band, moment_type) is carried as-is.

    Output conforms to ATTRIB_LEDGER_SCHEMA, sorted by (event_id, delay_s).
    """

    ev = C.conform(events, C.SKILL_EVENT_SCHEMA)
    pic = C.conform(picture, C.PICTURE_SCHEMA)
    rsp = C.conform(response, C.RESPONSE_SCHEMA)

    taken = rsp.filter(
        (pl.col("action") == "take_hold") & pl.col("acted").fill_null(False) & pl.col("realised_edge").is_not_null()
    ).select(
        "event_id",
        "delay_s",
        pl.col("fee").alias("resp_fee"),
        "fill_price",
        "realised_edge",
    )
    # The kickoff row's delay_s (seconds to kickoff) can coincide with a numeric delay; the
    # ledger joins response delays, so only numeric-delay picture rows take part.
    pic_cols = pic.filter(pl.col("delay_label") != C.PICTURE_KICKOFF_LABEL).select(
        "event_id", "delay_s", "moment_type", "price_before", "price_at",
        "clock_drift", "news_jump", "footprint", "residual",
    )
    ev_cols = ev.select(
        "event_id", "wallet", "p_skilled", "phase", "price_band", "t0_s", "league", "entry_price", "y",
    )
    own_fee = (
        T.attach_fees(
            ev_cols.select(
                "event_id",
                pl.col("t0_s").alias("exec_ts_s"),
                pl.col("entry_price").alias("a"),
                "league",
            ),
            league_col="league",
        )
        .select("event_id", pl.col("fee").alias("own_fee"))
    )

    joined = (
        taken.join(pic_cols, on=["event_id", "delay_s"], how="left", validate="m:1")
        .join(ev_cols, on="event_id", how="left", validate="m:1")
        .join(own_fee, on="event_id", how="left", validate="m:1")
    )
    kept = joined.filter(pl.all_horizontal([pl.col(c).is_not_null() for c in _LEDGER_NUMERIC_INPUTS]))

    frame = kept.select(
        "event_id",
        "wallet",
        "p_skilled",
        "moment_type",
        "phase",
        "delay_s",
        "price_band",
        (pl.col("y") - pl.col("entry_price") - pl.col("own_fee")).alias("own_edge"),
        (
            (pl.col("price_before") - pl.col("entry_price")) + pl.col("footprint") + pl.col("residual")
        ).alias("absorbed"),
        (pl.col("clock_drift") + pl.col("news_jump")).alias("clock_news"),
        (pl.col("fill_price") - pl.col("price_at")).alias("spread_impact"),
        (pl.col("resp_fee") - pl.col("own_fee")).alias("fee"),
        "realised_edge",
    )
    gap = (
        pl.col("own_edge") - pl.col("absorbed") - pl.col("clock_news") - pl.col("spread_impact")
        - pl.col("fee") - pl.col("realised_edge")
    ).abs()
    broken = frame.with_columns(gap.alias("_gap")).filter(pl.col("_gap") > LEDGER_IDENTITY_TOL)
    if broken.height:
        worst = broken.sort("_gap", descending=True)
        ids = worst["event_id"].head(5).to_list()
        raise AssertionError(
            f"attribution identity violated (tol {LEDGER_IDENTITY_TOL}) for {broken.height} rows; "
            f"event_id {ids[0]} has |gap|={float(worst['_gap'][0]):.3e}; first ids {ids}"
        )

    out = C.conform(frame, C.ATTRIB_LEDGER_SCHEMA).sort(["event_id", "delay_s"])
    C.check_schema(out, C.ATTRIB_LEDGER_SCHEMA)
    return out
