"""R4 driver: skill v2 run (lots, point-in-time skill, diagnostics, Gate A, variants).

Composes ``spine`` (lazy tape scan, one month at a time), ``target`` (fees), ``skill`` (wallet
lots), ``skill_bayes`` (two-group fit, wash flags, Kyle variant), ``run_skill`` (reveal ledger
and code state), ``harness`` (match-clustered bootstrap) and ``contracts`` (schemas, versions).
No merged module is edited here; nothing re-implements a layer.

Rules
-----
* **Reveal before outcomes.** Every test month in the run is revealed (``run_skill.get_or_record_reveal``
  with this run's variant) before any lot, token settlement or ``y`` is read.
* **Excluded months** (``C.EXCLUDED_MONTHS``) are never read.
* **Point-in-time.** Month ``m`` uses lots resolved strictly before ``start(m)`` (``build_skill_v2``).
  The skill months start ``C.SKILL_BURNIN_MONTHS`` after the first processed month.
* **Maker share and wash share** are point-in-time too: maker share uses fills with ``ts_s`` before the
  month start; wash share uses the same usable lots as the fit.  Neither feeds ``p_skilled``.
* **No invented numbers.** A missing value is null (or ``not_available``), never 0.
* **Gate A** is recorded, never a stop: ``no_skilled_population_tripped`` when every processed skill
  month has ``near_zero`` true; the run continues.
* **Variants.** ``wash=True`` drops wash-flagged lots before the fit and labels the run ``r4_wash``.
  ``kyle=True`` writes the per-wallet price-sensitivity output (tape input only).

Layout under ``out_root``
-------------------------
``<layer_version hex16>/`` skill_v2.parquet, pi.parquet, diagnostics.json, manifest.json, note.md,
and price_sensitivity.parquet when ``kyle``.

Deterministic: no random draws; seeds only from ``contracts``.  The clock is read once, only to stamp
a reveal record when one is written and the manifest's ``generated_utc``.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

import numpy as np
import polars as pl

from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge import harness as H
from backend.data.copy_trade.edge.io import atomic_write_parquet
from backend.data.copy_trade.edge import pipeline as P
from backend.data.copy_trade.edge import run_skill as R
from backend.data.copy_trade.edge import skill as K
from backend.data.copy_trade.edge import skill_bayes as SB
from backend.data.copy_trade.edge import skill_select as SSEL
from backend.data.copy_trade.edge import spine as S
from backend.data.copy_trade.edge import target as T
from backend.data.copy_trade.research.io import atomic_write_json_indent, sha256_file

BUILDER_VERSION = "edge.run_r4.v1"
UNIVERSE = "polymarket_football_moneyline_big4"
DEFAULT_REGISTRATION = "docs/edge/R4_registration.json"
DEFAULT_OUT = "var/edge/r4"
VARIANT_DEFAULT = "r4_skill_v2"
VARIANT_WASH = "r4_wash"
VARIANT_V3_EXACT = "r4_skill_v3_exact"   # registered 2026-12-16
VARIANT_V3_FLOOR = "r4_skill_v3_floor"   # registered 2026-12-16
VARIANT_V4_GMODEL = "r4_skill_v4_gmodel"  # registered 2026-12-16 (F4-DOC)
GATE_A_TRIPPED = "no_skilled_population_tripped"
GATE_A_CLEAR = "clear"
GATE_A_NOT_AVAILABLE = "not_available"
GATE_A_NOT_AVAILABLE_REASON = "g-model has no pi interval"

_MONTH_RE = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")
_LOT_KEYS = ["wallet", "token_key", "ts_s", "price", "usd"]
_FILL_AGG_SCHEMA: dict[str, pl.DataType] = {
    "wallet": pl.Utf8, "month": pl.Utf8, "maker_usd": pl.Float64, "total_usd": pl.Float64,
}
_LOT_OUT_SCHEMA: dict[str, pl.DataType] = {
    "wallet": pl.Utf8, "token_key": pl.Utf8, "match_key": pl.Utf8, "ts_s": pl.Int64,
    "price": pl.Float64, "usd": pl.Float64, "y": pl.Float64, "resolved_ts_s": pl.Int64,
    "fee": pl.Float64, "wash": pl.Boolean,
}
_FIT_COLS = ["wallet", "token_key", "match_key", "ts_s", "price", "usd", "y", "resolved_ts_s", "fee"]
_KYLE_SCHEMA: dict[str, pl.DataType] = {
    "wallet": pl.Utf8, "beta": pl.Float64, "beta_se": pl.Float64, "n": pl.Int64, "month": pl.Utf8,
}


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _check_month(month: str) -> str:
    if not isinstance(month, str) or _MONTH_RE.match(month) is None:
        raise ValueError(f"month must be 'YYYY-MM': {month!r}")
    return month


def _shift(month: str, k: int) -> str:
    _check_month(month)
    idx = int(month[:4]) * 12 + (int(month[5:7]) - 1) + k
    return f"{idx // 12:04d}-{idx % 12 + 1:02d}"


def _month_expr() -> pl.Expr:
    """UTC ``YYYY-MM`` of ``ts_s``."""

    return pl.from_epoch(pl.col("ts_s"), time_unit="s").dt.strftime("%Y-%m")


def _months_of(frame: pl.DataFrame) -> list[str]:
    return sorted(frame.select(_month_expr().alias("m"))["m"].drop_nulls().unique().to_list())


def _jsonable(obj: Any) -> Any:
    return json.loads(json.dumps(obj, sort_keys=True, default=str, allow_nan=False))


def _write_parquet(frame: pl.DataFrame, path: Path) -> None:
    atomic_write_parquet(frame, path)


def _input_record(path: Path) -> dict[str, Any]:
    """Path, size, mtime_ns and row count of a parquet input (metadata reads only)."""

    st = Path(path).stat()
    rows = int(pl.scan_parquet(path).select(pl.len()).collect().item())
    return {"path": str(path), "size": int(st.st_size), "mtime_ns": int(st.st_mtime_ns), "rows": rows}


def _hash_expr() -> pl.Expr:
    """Deterministic 64-bit key hash of a lot (polars hash with the contracts seed, not Python hash)."""

    return pl.struct(_LOT_KEYS).hash(seed=C.SEED).alias("_h")


def _keep_top(kept: pl.DataFrame, new: pl.DataFrame, max_lots: int | None) -> pl.DataFrame:
    """Merge a month of lots into the kept set; with ``max_lots`` keep the smallest hashes only.

    Applied month by month, so at most ``max_lots`` plus one month of lots is ever held.  The
    selection is exact (a total order on hash then lot key) and the result is sorted by lot key.
    """

    combined = pl.concat([kept, new]) if kept.height else new
    if max_lots is None:
        return combined.sort(_LOT_KEYS, nulls_last=True)
    if max_lots < 1:
        raise ValueError("max_lots must be >= 1")
    if combined.height <= max_lots:
        return combined.sort(_LOT_KEYS, nulls_last=True)
    top = (
        combined.with_columns(_hash_expr())
        .sort(["_h", *_LOT_KEYS], nulls_last=True)
        .head(max_lots)
        .drop("_h")
    )
    return top.sort(_LOT_KEYS, nulls_last=True)


def _wash_flags(spine_m: pl.DataFrame, *, window_s: int = C.WASH_WINDOW_S) -> pl.Series:
    """Per spine row, the same flag as ``skill_bayes.wash_mask``, computed in linear time.

    ``wash_mask`` self-joins fills on (wallet, token_key), which is quadratic in a wallet's fills on
    one token and was OOM-killed on a real month.  Here: (a) for each fill, the nearest opposite-side
    fill of the same wallet, token and price (rounded to 1e-9) before and after it, by an asof join,
    flagged when either is within ``window_s``; (b) the same wallet with both sides on one
    (tx_fingerprint, log_index).  Both rows of a flagged pair are flagged, as in ``wash_mask``.
    """

    n = spine_m.height
    if n == 0:
        return pl.Series("wash", [], dtype=pl.Boolean)
    f = spine_m.with_row_index("_i").select(
        "_i", "wallet", "token_key", "side", "ts_s", "tx_fingerprint", "log_index",
        pl.col("price").round(9).alias("_p"),
    )
    flagged: list[pl.DataFrame] = []
    for side in ("BUY", "SELL"):
        left = f.filter(pl.col("side") == side).select("_i", "wallet", "token_key", "_p", "ts_s").sort("ts_s")
        right = (
            f.filter(pl.col("side") != side)
            .select(pl.col("ts_s").alias("_tr"), "wallet", "token_key", "_p")
            .sort("_tr")
        )
        by = ["wallet", "token_key", "_p"]
        back = left.join_asof(right, left_on="ts_s", right_on="_tr", by=by, strategy="backward")
        fwd = left.join_asof(right, left_on="ts_s", right_on="_tr", by=by, strategy="forward")
        near = (
            left.select("_i", "ts_s")
            .with_columns(back["_tr"].alias("_b"), fwd["_tr"].alias("_f"))
            .filter(
                ((pl.col("ts_s") - pl.col("_b")) <= window_s) | ((pl.col("_f") - pl.col("ts_s")) <= window_s)
            )
            .select("_i")
        )
        flagged.append(near)
    self_trade = (
        f.with_columns(
            pl.col("side").n_unique().over(["wallet", "tx_fingerprint", "log_index"]).alias("_ns")
        )
        .filter(pl.col("_ns") > 1)
        .select("_i")
    )
    flagged.append(self_trade)
    idx = pl.concat(flagged).unique().to_series().cast(pl.Int64).to_numpy()
    return pl.Series("wash", np.isin(np.arange(n, dtype=np.int64), idx), dtype=pl.Boolean)


def _build_tokens(tape: Path, months: Sequence[str]) -> pl.DataFrame:
    """TOKENS_SCHEMA over the processed months, built once from a projected lazy scan of the tape.

    Same rules as ``spine.build_tokens``: token attributes constant within a token_key, one
    resolved_ts per token, ``y`` from settlement when known.  The group_by keeps one row per token,
    so the tape is never collected whole.  Rows are restricted to the timestamp range of the months.
    """

    wanted = sorted({_check_month(m) for m in months})
    lo = min(S._month_bounds(m)[0] for m in wanted)
    hi = max(S._month_bounds(m)[1] for m in wanted)
    agg = (
        pl.scan_parquet(tape)
        .select(
            "condition_id", "token_symbol", "match_key", "leg", "league", "timestamp",
            "token_settlement", "settlement_known", "resolved_ts",
        )
        .filter(pl.col("timestamp").is_between(lo, hi - 1))
        .with_columns(
            pl.concat_str(
                [pl.col("condition_id").cast(pl.Utf8), pl.col("token_symbol").cast(pl.Utf8)], separator=":"
            ).alias("token_key"),
            pl.when(pl.col("settlement_known"))
            .then(pl.col("token_settlement").cast(pl.Float64))
            .otherwise(pl.lit(None, dtype=pl.Float64))
            .alias("y"),
        )
        .group_by("token_key")
        .agg(
            pl.col("condition_id").n_unique().alias("_n_cid"),
            pl.col("condition_id").cast(pl.Utf8).first(),
            pl.col("token_symbol").cast(pl.Utf8).first(),
            pl.col("match_key").n_unique().alias("_n_match"),
            pl.col("match_key").cast(pl.Utf8).first(),
            pl.col("leg").n_unique().alias("_n_leg"),
            pl.col("leg").cast(pl.Utf8).first(),
            pl.col("league").n_unique().alias("_n_league"),
            pl.col("league").cast(pl.Utf8).first(),
            pl.col("y").n_unique().alias("_n_y"),
            pl.col("y").first(),
            pl.col("resolved_ts").drop_nulls().n_unique().alias("_n_res"),
            pl.col("resolved_ts").drop_nulls().first().alias("_res"),
        )
        .collect(engine="streaming")
    )
    for col in ("_n_cid", "_n_match", "_n_leg", "_n_league", "_n_y"):
        bad = agg.filter(pl.col(col) > 1)
        if bad.height:
            raise ValueError(f"token attributes not constant within token_key ({col}): {bad['token_key'].to_list()[:5]}")
    bad_res = agg.filter(pl.col("_n_res") > 1)
    if bad_res.height:
        raise ValueError("tape resolved_ts is not constant within a token")
    out = agg.select(
        pl.col("token_key"),
        pl.col("condition_id"),
        pl.col("token_symbol"),
        pl.col("match_key"),
        pl.col("leg"),
        pl.col("league"),
        pl.col("y"),
        pl.col("y").is_not_null().alias("resolved"),
        pl.when(pl.col("y").is_not_null()).then(pl.col("_res")).otherwise(None).alias("resolved_ts_s"),
    ).sort("token_key")
    return C.conform(out, C.TOKENS_SCHEMA)


def _injected_lots(lots: pl.DataFrame, months: Sequence[str]) -> pl.DataFrame:
    """Validate an injected lots frame (fit columns + fee, optional wash flag) and keep ``months``."""

    missing = [c for c in _FIT_COLS if c not in lots.columns]
    if missing:
        raise KeyError(f"run_r4: injected lots missing columns {missing}")
    cols = list(_FIT_COLS) + (["wash"] if "wash" in lots.columns else [])
    out = lots.select(cols)
    if "wash" not in out.columns:
        out = out.with_columns(pl.lit(None, dtype=pl.Boolean).alias("wash"))
    out = C.conform(out, _LOT_OUT_SCHEMA)
    return out.filter(_month_expr().is_in(list(months)))


def _tape_lots(
    tape: Path, months: Sequence[str], tokens: pl.DataFrame, *, kyle: bool, max_lots: int | None
) -> tuple[pl.DataFrame, pl.DataFrame, pl.DataFrame | None, dict[str, int]]:
    """Kept lots (taker BUY, with fee and wash flag), per-wallet monthly fill totals, and Kyle rows.

    One month of spine at a time (``load_spine`` pushes the month predicate into the scan).  Only
    the fit columns of each lot are kept, and with ``max_lots`` the kept set is capped month by
    month (``_keep_top``).  ``tokens`` is built once by the caller, after the test-month reveals.
    """

    kept = C.empty_frame(_LOT_OUT_SCHEMA)
    stats = {"taker_buy_rows": 0, "excluded_zero_usd": 0, "excluded_price_out_of_domain": 0}
    fill_parts: list[pl.DataFrame] = []
    kyle_parts: list[pl.DataFrame] = []
    league_map = tokens.select("token_key", "league")
    for m in months:
        spine_m = S.load_spine(tape, months=[m])
        mask = _wash_flags(spine_m)
        spine_m = spine_m.with_columns(mask.alias("_wash"))
        flags = (
            spine_m.filter((pl.col("role") == "taker") & (pl.col("side") == "BUY"))
            .group_by(_LOT_KEYS)
            .agg(pl.col("_wash").any().alias("wash"))
        )
        lots_m = K.wallet_lots(spine_m, tokens)
        lots_m = lots_m.join(flags, on=_LOT_KEYS, how="left", validate="m:1")
        lots_m = lots_m.join(league_map, on="token_key", how="left", validate="m:1")
        lots_m = lots_m.with_columns(pl.col("ts_s").alias("exec_ts_s"), pl.col("price").alias("a"))
        lots_m = T.attach_fees(lots_m, league_col="league")
        lots_m = C.conform(lots_m, _LOT_OUT_SCHEMA)
        # A lot needs a stake and a price strictly inside (0, 1) (lot_units rejects both).  A taker BUY
        # whose USD cost rounds to 0 (tiny price) has zero shares and adds nothing to any edge sum, so it
        # is dropped here and counted in the manifest.  No value is imputed.
        zero_usd = int(lots_m.filter(pl.col("usd") <= 0).height)
        bad_price = int(lots_m.filter((pl.col("price") <= 0) | (pl.col("price") >= 1)).height)
        stats["taker_buy_rows"] += int(lots_m.height)
        stats["excluded_zero_usd"] += zero_usd
        stats["excluded_price_out_of_domain"] += bad_price
        lots_m = lots_m.filter((pl.col("usd") > 0) & (pl.col("price") > 0) & (pl.col("price") < 1))
        kept = _keep_top(kept, lots_m, max_lots)
        fill_parts.append(
            spine_m.group_by("wallet").agg(
                pl.col("usd").filter(pl.col("role") == "maker").sum().alias("maker_usd"),
                pl.col("usd").sum().alias("total_usd"),
            ).with_columns(pl.lit(m).alias("month"))
        )
        if kyle:
            fills_m = spine_m.select("wallet", "token_key", "ts_s", "side", "price", "usd")
            kyle_parts.append(SB.price_sensitivity(fills_m).with_columns(pl.lit(m).alias("month")))
        del spine_m, lots_m
    fill_agg = pl.concat(fill_parts) if fill_parts else C.empty_frame(_FILL_AGG_SCHEMA)
    kyle_df = (pl.concat(kyle_parts) if kyle_parts else C.empty_frame(_KYLE_SCHEMA)) if kyle else None
    return kept, fill_agg, kyle_df, stats


def _pit_shares(skill: pl.DataFrame, lots_all: pl.DataFrame, fill_agg: pl.DataFrame | None) -> pl.DataFrame:
    """Per (month, wallet): maker_share from fills before the month start, wash_share from usable lots.

    Either share is null when its input is absent (injected lots without a wash flag; no tape fills).
    """

    out_schema = {"month": pl.Utf8, "wallet": pl.Utf8, "maker_share": pl.Float64, "wash_share": pl.Float64}
    parts: list[pl.DataFrame] = []
    for m in sorted(skill["month"].unique().to_list()):
        start = K._month_start_s(m)
        base = skill.filter(pl.col("month") == m).select("month", "wallet")
        if lots_all.height and lots_all["wash"].null_count() < lots_all.height:
            usable = lots_all.filter(
                pl.col("y").is_not_null()
                & pl.col("resolved_ts_s").is_not_null()
                & (pl.col("resolved_ts_s") < start)
                & pl.col("wash").is_not_null()
            )
            wash_w = (
                usable.group_by("wallet")
                .agg(
                    (pl.col("usd") * pl.col("wash").cast(pl.Float64)).sum().alias("_num"),
                    pl.col("usd").sum().alias("_den"),
                )
                .with_columns(
                    pl.when(pl.col("_den") > 0).then(pl.col("_num") / pl.col("_den")).otherwise(None).alias("wash_share")
                )
                .select("wallet", "wash_share")
            )
        else:
            wash_w = pl.DataFrame(schema={"wallet": pl.Utf8, "wash_share": pl.Float64})
        if fill_agg is not None and fill_agg.height:
            maker_w = (
                fill_agg.filter(pl.col("month") < m)
                .group_by("wallet")
                .agg(pl.col("maker_usd").sum().alias("_num"), pl.col("total_usd").sum().alias("_den"))
                .with_columns(
                    pl.when(pl.col("_den") > 0).then(pl.col("_num") / pl.col("_den")).otherwise(None).alias("maker_share")
                )
                .select("wallet", "maker_share")
            )
        else:
            maker_w = pl.DataFrame(schema={"wallet": pl.Utf8, "maker_share": pl.Float64})
        parts.append(base.join(wash_w, on="wallet", how="left").join(maker_w, on="wallet", how="left"))
    if not parts:
        return pl.DataFrame(schema=out_schema)
    return pl.concat(parts).select(list(out_schema))


def _calibration(skill: pl.DataFrame, fit_lots: pl.DataFrame, months: Sequence[str]) -> list[dict[str, Any]]:
    """Own edge of each wallet's lots in month m, grouped by p_skilled decile (match-clustered 95% CI)."""

    rows: list[dict[str, Any]] = []
    for m in months:
        # Wallets with a null p_skilled (unconverged g-model month, S5-002) have no decile and are not grouped.
        sk = skill.filter(pl.col("month") == m).select("wallet", "p_skilled").drop_nulls("p_skilled")
        if sk.is_empty():
            continue
        lm = fit_lots.filter(
            (_month_expr() == m) & pl.col("y").is_not_null() & pl.col("resolved_ts_s").is_not_null()
        ).with_columns((pl.col("y") - pl.col("price") - pl.col("fee")).alias("own_edge"))
        joined = lm.join(sk, on="wallet", how="inner")
        if joined.is_empty():
            continue
        joined = joined.with_columns(
            (pl.col("p_skilled") * 10.0).floor().cast(pl.Int64).clip(0, 9).alias("decile")
        )
        for d in sorted(joined["decile"].unique().to_list()):
            sub = joined.filter(pl.col("decile") == d)
            ci = H.cluster_bootstrap(sub, "own_edge", cluster_col="match_key")
            rows.append(
                {
                    "month": m,
                    "p_skilled_decile": int(d),
                    "n_lots": sub.height,
                    "n_clusters": ci.n_clusters,
                    "own_edge_mean": ci.mean,
                    "ci95_lo": ci.lo,
                    "ci95_hi": ci.hi,
                }
            )
    return rows


def _r2_comparison(skill: pl.DataFrame, spec: dict[str, Any], months: Sequence[str]) -> Any:
    """Overlap of the R4 skilled set (p_skilled >= floor) with the R2 skilled set, if a path is registered."""

    path = spec.get("r2_skill_parquet")
    if not path:
        return "not_available"
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(f"registered r2_skill_parquet not found: {p}")
    r2 = pl.read_parquet(p, columns=["month", "wallet", "skilled"])
    out: list[dict[str, Any]] = []
    for m in months:
        r4 = set(
            skill.filter((pl.col("month") == m) & (pl.col("p_skilled") >= C.P_SKILLED_FLOOR))["wallet"].to_list()
        )
        r2s = set(r2.filter((pl.col("month") == m) & pl.col("skilled"))["wallet"].to_list())
        both = len(r4 & r2s)
        union = len(r4 | r2s)
        out.append(
            {
                "month": m,
                "n_r4_skilled": len(r4),
                "n_r2_skilled": len(r2s),
                "n_both": both,
                "jaccard": (both / union) if union else None,
            }
        )
    return out


def _floor_counts(
    fit_lots: pl.DataFrame, months: Sequence[str], *, min_lots: int, min_matches: int
) -> dict[str, dict[str, int]]:
    """Per skill month: wallets with usable lots, and how many the floor excluded (point-in-time)."""

    out: dict[str, dict[str, int]] = {}
    for m in months:
        start = K._month_start_s(m)
        usable = fit_lots.filter(
            pl.col("y").is_not_null() & pl.col("resolved_ts_s").is_not_null() & (pl.col("resolved_ts_s") < start)
        )
        if usable.height == 0:
            out[m] = {"n_wallets": 0, "n_excluded": 0}
            continue
        fw = SB.floor_wallets(SB.lot_cells(usable), min_lots=min_lots, min_matches=min_matches)
        out[m] = {"n_wallets": fw.height, "n_excluded": int((~fw["kept"]).sum())}
    return out


def _gate_a(near_zero_flags: Sequence[Any]) -> str:
    """Gate A: tripped iff there is at least one skill month and every one is ``near_zero`` true.

    A null (None) flag is a month without usable units and does not count as near zero.  The result
    is recorded and the run continues either way (owner instruction: continue through stop gates).
    """

    flags = list(near_zero_flags)
    if flags and all(v is True for v in flags):
        return GATE_A_TRIPPED
    return GATE_A_CLEAR


def _fmt(x: Any) -> str:
    return "not available" if x is None else f"{float(x):.4f}"


def _fit_summary_by_month(
    skill: pl.DataFrame, pi_rows: list[dict[str, Any]], *, q: float = C.SKILL_BFDR_Q
) -> dict[str, dict[str, Any]]:
    """Per skill month with rows: tau (pi row, null for the g-model), the g-model fit convergence
    (``fit_converged`` / ``fit_iter`` copied from the pi row; null for two_group), the expected skilled
    count, the number of wallets with p_skilled >= 0.5, and the Bayes-FDR selected count at ``q``.

    Null p_skilled is never counted and never summed; a month whose p_skilled are all null (for example an
    unconverged g-model fit, S5-002) gets null expected, ``n_p_skilled_ge_0_5`` and ``n_bfdr_q0_2`` counts.
    """

    pi_by_month = {r["month"]: r for r in pi_rows}
    out: dict[str, dict[str, Any]] = {}
    for m in sorted(skill["month"].unique().to_list()):
        rows = skill.filter(pl.col("month") == m).select("wallet", "p_skilled")
        if rows.height == 0:
            continue
        p = rows["p_skilled"]
        all_null = p.drop_nulls().len() == 0
        selected = SSEL.bayes_fdr_select(rows, q=q)
        pi_row = pi_by_month.get(m, {})
        out[m] = {
            "tau": pi_row.get("tau"),
            "fit_converged": pi_row.get("fit_converged"),
            "fit_iter": pi_row.get("fit_iter"),
            "expected_skilled": None if all_null else float(p.sum()),
            "n_p_skilled_ge_0_5": None if all_null else int((p >= 0.5).sum()),
            "n_bfdr_q0_2": None if all_null else int(selected.sum()),
            "bfdr_q": q,
        }
    return out


def _render_note(
    manifest: dict[str, Any],
    pi_rows: list[dict[str, Any]],
    calib: list[dict[str, Any]],
    fit_summary: dict[str, dict[str, Any]] | None = None,
) -> str:
    lines = [
        f"# R4 skill v2 run ({manifest['variant']})",
        "",
        f"Layer version: `{manifest['version']}`. Registration hash: `{manifest['registration_hash']}`.",
        f"Git sha: `{manifest['git']['sha']}` (working tree dirty: {manifest['git']['dirty']}).",
        f"Months processed: {', '.join(manifest['months_processed'])}. "
        f"Skill months: {', '.join(manifest['skill_months']) or 'none'}.",
        f"Test months revealed in this run: {', '.join(manifest['test_months']) or 'none'}.",
        f"Gate A: {manifest['gate']['gate_a']} (continue-through; recorded, not a stop).",
        "",
        "## Skilled share by month (two-group fit)" if manifest.get("model", "two_group") == "two_group"
        else "## Skilled share by month (g-model: no pi interval, no near-zero flag)",
        "",
        "| month | wallets | units | pi mean | pi 90% HPD lo | pi 90% HPD hi | mu | near zero |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in pi_rows:
        lines.append(
            f"| {r['month']} | {r['n_wallets']} | {r['n_units']} | {_fmt(r['pi_mean'])} | "
            f"{_fmt(r['pi_lo90'])} | {_fmt(r['pi_hi90'])} | {_fmt(r['mu'])} | "
            f"{'not available' if r['near_zero'] is None else r['near_zero']} |"
        )
    lines += ["", "## Calibration of P(skilled) against own edge (match-clustered 95% CI)", ""]
    if not calib:
        lines.append("not available (no skilled-month lots with an outcome).")
    else:
        lines += ["| month | p_skilled decile | lots | clusters | own edge mean | 95% CI |", "|---|---|---|---|---|---|"]
        for r in calib:
            ci = "not available" if r["ci95_lo"] is None else f"[{_fmt(r['ci95_lo'])}, {_fmt(r['ci95_hi'])}]"
            lines.append(
                f"| {r['month']} | {r['p_skilled_decile']} | {r['n_lots']} | {r['n_clusters']} | "
                f"{_fmt(r['own_edge_mean'])} | {ci} |"
            )
    if fit_summary is not None:
        lines += [
            "",
            "## Selection diagnostics by month (fit summary)",
            "",
            "| month | tau | fit converged | fit iter | expected skilled | n p_skilled >= 0.5 | n Bayes-FDR (q) | q |",
            "|---|---|---|---|---|---|---|---|",
        ]
        for m, s in fit_summary.items():
            converged = "not available" if s.get("fit_converged") is None else str(s["fit_converged"]).lower()
            n_iter = "not available" if s.get("fit_iter") is None else s["fit_iter"]
            lines.append(
                f"| {m} | {_fmt(s['tau'])} | {converged} | {n_iter} | {_fmt(s['expected_skilled'])} | "
                f"{'not available' if s['n_p_skilled_ge_0_5'] is None else s['n_p_skilled_ge_0_5']} | "
                f"{'not available' if s['n_bfdr_q0_2'] is None else s['n_bfdr_q0_2']} | {_fmt(s['bfdr_q'])} |"
            )
    lines += ["", "## Notes", ""]
    if manifest.get("model", "two_group") == "gmodel":
        lines.append(
            "Skill model: gmodel (smooth log-spline prior, Efron g-modelling, on the wallet shift). "
            f"Edge threshold: {_fmt(manifest['edge_threshold'])}. "
            f"Selection diagnostics use Bayes-FDR at q = {_fmt(C.SKILL_BFDR_Q)}."
        )
    else:
        lines.append("Skill model: two_group (mixture fit).")
    lines += [
        f"Variant: {manifest['variant']}. Wash-flagged lots dropped before the fit: {manifest['wash']}. "
        f"Kyle output: {manifest['kyle_status']}.",
        "This is a historical simulation diagnostic. It does not show that any wallet or strategy will be profitable.",
        "",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# driver
# ---------------------------------------------------------------------------


def run_r4(
    *,
    registration_path: Path | str = DEFAULT_REGISTRATION,
    out_root: Path | str = DEFAULT_OUT,
    ledger_path: Path | None = None,
    variant: str = VARIANT_DEFAULT,
    wash: bool = False,
    kyle: bool = False,
    months: Sequence[str] | None = None,
    max_lots: int | None = None,
    lots: pl.DataFrame | None = None,
    workers: int = 1,
    likelihood: str = "gaussian",
    min_lots: int | None = None,
    min_matches: int | None = None,
    model: str = "two_group",
) -> dict[str, Any]:
    """Run the skill v2 layer over the tape (or an injected lots frame) and write all R4 artifacts.

    ``lots`` (keyword-only, for tests) replaces the tape read: LOTS_SCHEMA + ``fee`` (+ optional
    ``wash`` flag).  Maker share is then null and Kyle is ``not_available``.
    """

    reg_path = Path(registration_path)
    spec = R._load_registration(reg_path)
    reg = R.registration_hash(reg_path)
    if not isinstance(variant, str) or not variant:
        raise ValueError("variant must be a non-empty string")
    if likelihood not in C.SKILL_LIKELIHOODS:
        raise ValueError(f"likelihood must be one of {C.SKILL_LIKELIHOODS}: {likelihood!r}")
    if (min_lots is None) != (min_matches is None):
        raise ValueError("min_lots and min_matches must be given together")
    if model not in C.SKILL_MODELS:
        raise ValueError(f"model must be one of {C.SKILL_MODELS}: {model!r}")
    # Checked before any reveal is recorded: no silent switch of likelihood or variant.
    if model == "gmodel" and likelihood != "exact":
        raise ValueError(f"run_r4: model='gmodel' requires likelihood='exact': {likelihood!r}")
    if model == "gmodel" and min_lots is not None:
        raise ValueError("run_r4: model='gmodel' with the v3 floor has no registered variant")
    # S3-001: the g-model is registered only as r4_skill_v4_gmodel (or the default label, relabelled below).
    # A wash run or any other explicit label has no registered variant and is rejected before any reveal.
    if model == "gmodel" and (wash or variant not in (VARIANT_DEFAULT, VARIANT_V4_GMODEL)):
        raise ValueError(
            f"run_r4: model='gmodel' has no registered variant for variant={variant!r} wash={wash} "
            f"(registered: {VARIANT_V4_GMODEL})"
        )
    # S5-001: the g-model label is registered only for the g-model estimator; a two-group run cannot carry it.
    if model != "gmodel" and variant == VARIANT_V4_GMODEL:
        raise ValueError(
            f"run_r4: variant {VARIANT_V4_GMODEL} requires model gmodel (no registered variant for "
            f"model={model!r})"
        )
    # A v3 run under the default label is relabelled to its registered variant (as --wash is).
    if variant == VARIANT_DEFAULT and model == "gmodel":
        variant = VARIANT_V4_GMODEL
    elif variant == VARIANT_DEFAULT and likelihood == "exact":
        variant = VARIANT_V3_FLOOR if min_lots is not None else VARIANT_V3_EXACT
    eff_variant = VARIANT_WASH if wash else variant
    now = datetime.now(timezone.utc).isoformat()
    sha, dirty = R._code_state()

    if lots is None:
        tape = S._tape_path(None)
        available = P._tape_months(tape)
        source = {"kind": "tape", **_input_record(tape)}
    else:
        tape = None
        available = _months_of(lots)
        source = {"kind": "injected", "rows": lots.height, "digest": C.frame_digest(lots)}
    available = [m for m in available if m not in C.EXCLUDED_MONTHS]

    if months is not None:
        wanted = sorted({_check_month(m) for m in months})
        excluded = [m for m in wanted if m in C.EXCLUDED_MONTHS]
        if excluded:
            raise ValueError(f"excluded (unsettled) months cannot be processed: {excluded}")
        selected = [m for m in available if m in wanted]
    else:
        selected = available
    if not selected:
        raise ValueError("run_r4: no processable months (check --months and the input)")

    # Reveals first: every test month in this run is recorded before any settlement is read.
    test_months = [m for m in selected if m in C.TEST_MONTHS]
    reveals: dict[str, C.RevealRecord] = {
        m: R.get_or_record_reveal(UNIVERSE, reg, m, variant=eff_variant, ledger_path=ledger_path, now_utc=now)
        for m in test_months
    }

    if lots is None:
        tokens = _build_tokens(tape, selected)  # once for the run; reads y only after the reveals above
        lots_all, fill_agg, kyle_df, lot_stats = _tape_lots(tape, selected, tokens, kyle=kyle, max_lots=max_lots)
        del tokens
    else:
        lots_all = _keep_top(C.empty_frame(_LOT_OUT_SCHEMA), _injected_lots(lots, selected), max_lots)
        fill_agg = None
        kyle_df = None
        # Exclusion counts exist only for tape input; an injected frame is taken as given.
        lot_stats = {"taker_buy_rows": None, "excluded_zero_usd": None, "excluded_price_out_of_domain": None}

    if wash and lots_all.height and lots_all["wash"].null_count():
        raise ValueError("run_r4: wash=True needs a wash flag on every lot")
    fit_lots = (lots_all.filter(~pl.col("wash")) if wash else lots_all).select(_FIT_COLS)

    first_skill = _shift(selected[0], C.SKILL_BURNIN_MONTHS)
    skill_months = [m for m in selected if m >= first_skill]
    # workers is forwarded only when it is not the default: test stubs that replace build_skill_v2 take two arguments.
    build_kwargs: dict[str, Any] = {} if workers == 1 else {"workers": workers}
    # v3 options are forwarded only when set, so v2 calls (and two-argument test stubs) are unchanged.
    v3_params: dict[str, Any] = {}
    if likelihood != "gaussian":
        v3_params["likelihood"] = likelihood
    if min_lots is not None:
        v3_params.update(min_lots=min_lots, min_matches=min_matches)
    build_kwargs.update(v3_params)
    # model is forwarded only for the g-model, so two_group calls (and their params) are unchanged.
    if model != "two_group":
        build_kwargs["model"] = model
    skill, pi = SB.build_skill_v2(fit_lots, skill_months, **build_kwargs)
    pit = _pit_shares(skill, lots_all, fill_agg)
    skill = (
        skill.drop(["maker_share", "wash_share"])
        .join(pit, on=["month", "wallet"], how="left", validate="1:1")
    )
    skill = C.conform(skill, C.SKILL_V2_SCHEMA).sort(["month", "wallet"])

    pi_rows = pi.sort("month").to_dicts()
    gate_a = _gate_a([r["near_zero"] for r in pi_rows])
    gate_a_reason: str | None = None
    if model == "gmodel" and pi_rows and all(r["near_zero"] is None for r in pi_rows):
        gate_a = GATE_A_NOT_AVAILABLE
        gate_a_reason = GATE_A_NOT_AVAILABLE_REASON
    fit_summary = _fit_summary_by_month(skill, pi_rows)
    calib = _calibration(skill, fit_lots, skill_months)
    floor_counts = (
        _floor_counts(fit_lots, skill_months, min_lots=min_lots, min_matches=min_matches)
        if min_lots is not None
        else None
    )
    r2_cmp = _r2_comparison(skill, spec, skill_months)

    if kyle:
        kyle_status = "not_available" if kyle_df is None else "written"
    else:
        kyle_status = "off"

    inputs_digest = hashlib.sha256(C.canonical_json(source).encode("utf-8")).hexdigest()
    params = {
        "variant": eff_variant,
        "wash": wash,
        "kyle": kyle,
        "months_processed": selected,
        "skill_months": skill_months,
        "burnin_months": C.SKILL_BURNIN_MONTHS,
        "prior": list(C.SKILL_V2_PI_PRIOR),
        "wash_window_s": C.WASH_WINDOW_S,
        "max_lots": max_lots,
        "seed": C.SEED,
        "skill_builder": K.BUILDER_VERSION,
        **v3_params,
    }
    if model == "gmodel":
        params.update(model="gmodel", edge_threshold=C.SKILL_EDGE_THRESHOLD)
    layer_v = C.layer_version(
        "r4",
        builder_version=BUILDER_VERSION,
        inputs={"registration": reg, "inputs": "sha256:" + inputs_digest},
        params=params,
    )
    out_dir = Path(out_root) / layer_v[7:23]
    out_dir.mkdir(parents=True, exist_ok=True)

    files: dict[str, Path] = {
        "skill_v2.parquet": out_dir / "skill_v2.parquet",
        "pi.parquet": out_dir / "pi.parquet",
        "diagnostics.json": out_dir / "diagnostics.json",
        "note.md": out_dir / "note.md",
    }
    _write_parquet(skill, files["skill_v2.parquet"])
    _write_parquet(pi, files["pi.parquet"])
    if kyle_df is not None:
        files["price_sensitivity.parquet"] = out_dir / "price_sensitivity.parquet"
        _write_parquet(kyle_df, files["price_sensitivity.parquet"])

    gate = {
        "gate_a": gate_a,
        "gate_a_rule": "tripped iff every skill month has near_zero true (pi 90% HPD upper < PI_NEAR_ZERO_UPPER)",
        "near_zero_by_month": {r["month"]: r["near_zero"] for r in pi_rows},
    }
    if gate_a_reason is not None:
        gate["gate_a_reason"] = gate_a_reason
    diagnostics = _jsonable(
        {
            "model": model,
            "pi_by_month": pi_rows,
            "fit_summary_by_month": fit_summary,
            "calibration_p_skilled": calib,
            "r2_skilled_set_comparison": r2_cmp,
            "gate": gate,
            "kyle_status": kyle_status,
            "likelihood": likelihood,
            "floor": None if min_lots is None else {"min_lots": min_lots, "min_matches": min_matches},
            "floor_counts_by_month": floor_counts,
        }
    )
    atomic_write_json_indent(files["diagnostics.json"], diagnostics)

    # v4 is recorded only by the g-model run: default manifests keep the v1-v3 dict (test-pinned).
    contracts_versions = {"v1": C.CONTRACTS_VERSION, "v2": C.CONTRACTS_V2_VERSION, "v3": C.CONTRACTS_V3_VERSION}
    if model == "gmodel":
        contracts_versions["v4"] = C.CONTRACTS_V4_VERSION
    manifest_base = {
        "layer": "r4",
        "version": layer_v,
        "builder_version": BUILDER_VERSION,
        "contracts_versions": contracts_versions,
        "universe": UNIVERSE,
        "model": model,
        "edge_threshold": C.SKILL_EDGE_THRESHOLD if model == "gmodel" else None,
        "registration_hash": reg,
        "registration_path": str(reg_path),
        "requested_variant": variant,
        "variant": eff_variant,
        "wash": wash,
        "kyle": kyle,
        "kyle_status": kyle_status,
        "git": {"sha": sha, "dirty": dirty},
        "inputs": source,
        "params": params,
        "months_processed": selected,
        "skill_months": skill_months,
        "test_months": test_months,
        "excluded_months": list(C.EXCLUDED_MONTHS),
        "reveals": {m: asdict(r) for m, r in reveals.items()},
        "row_counts": {
            "lot_stats": lot_stats,
            "lots_all": lots_all.height,
            "lots_fit": fit_lots.height,
            "skill_v2": skill.height,
            "pi": pi.height,
        },
        "gate": gate,
        "seed": C.SEED,
        "generated_utc": now,
    }
    # The note is written before the manifest so the manifest can hash every artifact it describes.
    (out_dir / "note.md").write_text(
        _render_note(manifest_base, pi_rows, calib, fit_summary), encoding="utf-8"
    )
    manifest = {**manifest_base, "outputs": {name: sha256_file(path) for name, path in files.items()}}
    atomic_write_json_indent(out_dir / "manifest.json", _jsonable(manifest))

    return _jsonable(
        {
            "layer_version": layer_v,
            "out_dir": str(out_dir),
            "variant": eff_variant,
            "gate_a": gate_a,
            "model": model,
            "months_processed": selected,
            "skill_months": skill_months,
            "test_months": test_months,
            "reveals_recorded_or_found": {m: r.reveal_index for m, r in reveals.items()},
            "row_counts": manifest["row_counts"],
            "kyle_status": kyle_status,
        }
    )
