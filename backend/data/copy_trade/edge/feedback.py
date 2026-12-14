"""Feedback (atom C3): anticipated-vs-surprise attribution and candidate features (document only).

Reads an attribution frame (``C.ATTRIBUTION_SCHEMA``, as produced by ``attribution.load_copied_trades``
or the acted/random builders) and reports, per trade set, the mean ``edge_settle`` of anticipated
trades and of surprise trades with match-cluster CIs, and their difference.  Anticipated is the
attribution flag (a skilled buy followed within Δ); rows with a null flag are excluded and counted.

Nothing here selects trades or claims profitability: the output is a diagnostic document.
Deterministic: the only randomness is ``numpy.random.default_rng(seed)`` with the caller's seed.
"""

from __future__ import annotations

from typing import Any, Sequence

import numpy as np
import polars as pl

from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge import harness

BUILDER_VERSION = "edge.feedback.v1"

DISCLAIMER = "Historical simulation; diagnostic only; nothing here selects trades or claims profitability."
NOT_AVAILABLE = "not available"
_ALPHA = 0.05


def _empty_ci() -> dict[str, Any]:
    return {"mean": None, "lo": None, "hi": None, "n_clusters": 0, "n_rows": 0}


def _group_block(group: pl.DataFrame, *, n_boot: int, seed: int) -> dict[str, Any]:
    """Mean edge_settle of one group with a match-cluster bootstrap CI (harness, unchanged)."""

    ci = harness.cluster_bootstrap(group, "edge_settle", cluster_col="match_key", n_boot=n_boot, seed=seed, alpha=_ALPHA)
    return {"n": group.height, "mean": ci.mean, "lo": ci.lo, "hi": ci.hi, "n_clusters": ci.n_clusters, "n_rows": ci.n_rows}


def _difference_block(known: pl.DataFrame, *, n_boot: int, seed: int) -> dict[str, Any]:
    """Anticipated minus surprise mean edge_settle, with both means recomputed inside each resample.

    ``known`` holds rows with a non-null ``anticipated`` flag.  Rows with a null or non-finite
    ``edge_settle`` or a null ``match_key`` are dropped first.  Matches are the resampling units: each
    bootstrap draw picks ``K`` matches (``K`` = matches present in the kept rows) with replacement and
    recomputes ``sum(v | anticipated) / n(anticipated)`` and the same for surprise from per-match sums,
    so both means come from the same resample.  Draws where either group is empty are dropped.
    """

    sub = known.filter(
        pl.col("edge_settle").is_not_null()
        & pl.col("edge_settle").is_finite()
        & pl.col("match_key").is_not_null()
    )
    ant_mask = sub.get_column("anticipated").to_numpy().astype(bool)
    if not ant_mask.any() or ant_mask.all():
        return {"mean": None, "lo": None, "hi": None, "n_clusters": 0, "n_rows": 0}

    values = sub.get_column("edge_settle").cast(pl.Float64).to_numpy()
    codes = (sub.get_column("match_key").rank("dense").cast(pl.Int64) - 1).to_numpy()
    k = int(codes.max()) + 1
    point = float(values[ant_mask].mean() - values[~ant_mask].mean())

    sum_a = np.bincount(codes, weights=np.where(ant_mask, values, 0.0), minlength=k)
    cnt_a = np.bincount(codes, weights=ant_mask.astype(np.float64), minlength=k)
    sum_s = np.bincount(codes, weights=np.where(~ant_mask, values, 0.0), minlength=k)
    cnt_s = np.bincount(codes, weights=(~ant_mask).astype(np.float64), minlength=k)

    lo: float | None = None
    hi: float | None = None
    if k >= 2:
        rng = np.random.default_rng(seed=seed)
        draws = rng.integers(0, k, size=(n_boot, k), dtype=np.int64)
        flat = (draws + (np.arange(n_boot, dtype=np.int64) * k)[:, None]).ravel()
        counts = np.bincount(flat, minlength=n_boot * k).reshape(n_boot, k).astype(np.float64)
        with np.errstate(divide="ignore", invalid="ignore"):
            diff = (counts @ sum_a) / (counts @ cnt_a) - (counts @ sum_s) / (counts @ cnt_s)
        diff = diff[np.isfinite(diff)]
        if diff.size:
            lo_q, hi_q = np.quantile(diff, [_ALPHA / 2.0, 1.0 - _ALPHA / 2.0], method="linear")
            lo, hi = float(lo_q), float(hi_q)
    return {"mean": point, "lo": lo, "hi": hi, "n_clusters": k, "n_rows": sub.height}


def anticipated_vs_surprise(rows: pl.DataFrame, *, n_boot: int = C.BOOTSTRAP_N, seed: int = C.SEED) -> dict[str, Any]:
    """Edge of anticipated vs surprise trades per trade set with match-cluster CIs.

    Returns ``{trade_set: block}`` (trade sets sorted) where ``block`` has:

    * ``n``: all rows of the trade set; ``n_matches``: distinct non-null ``match_key`` among rows
      with a known flag; ``n_null_anticipated``: rows whose flag is null (excluded, counted);
    * ``anticipated`` / ``surprise``: ``{n, mean, lo, hi, n_clusters, n_rows}`` for ``edge_settle``
      (``n`` is the group's rows, ``n_rows`` the non-null edge rows used);
    * ``difference``: ``{mean, lo, hi, n_clusters, n_rows}`` for anticipated minus surprise.

    A group with no usable rows gives ``mean/lo/hi = None`` (never 0).
    """

    if n_boot < 1:
        raise ValueError("n_boot must be >= 1")
    report: dict[str, Any] = {}
    for trade_set in sorted(rows.get_column("trade_set").drop_nulls().unique().to_list()):
        block_rows = rows.filter(pl.col("trade_set") == trade_set)
        known = block_rows.filter(pl.col("anticipated").is_not_null())
        ant = known.filter(pl.col("anticipated"))
        sur = known.filter(~pl.col("anticipated"))
        report[trade_set] = {
            "n": block_rows.height,
            "n_matches": known.get_column("match_key").drop_nulls().n_unique(),
            "n_null_anticipated": block_rows.height - known.height,
            "anticipated": _group_block(ant, n_boot=n_boot, seed=seed),
            "surprise": _group_block(sur, n_boot=n_boot, seed=seed),
            "difference": _difference_block(known, n_boot=n_boot, seed=seed),
        }
    return report


# ---------------------------------------------------------------------------
# Rendering.  Every number printed comes from the report or the candidates.
# ---------------------------------------------------------------------------


def _num(value: Any) -> str:
    if value is None:
        return NOT_AVAILABLE
    return f"{float(value):.4f}"


def _int(value: Any) -> str:
    if value is None:
        return NOT_AVAILABLE
    return str(int(value))


def _cell(value: Any) -> str:
    if value is None:
        return NOT_AVAILABLE
    return str(value).replace("|", "\\|").replace("\n", " ")


def render_feedback(report: dict[str, Any], candidates: Sequence[dict[str, Any]]) -> str:
    """Markdown: title, disclaimer, one table per trade set, then the ranked candidate list.

    ``candidates`` is the output of ``attribution.rank_candidates`` (order is kept).  Missing values
    print as "not available".
    """

    lines: list[str] = ["# Edge feedback: anticipated vs surprise", "", DISCLAIMER, ""]
    if not report:
        lines += ["No trade sets in report.", ""]
    for trade_set in sorted(report):
        block = report[trade_set] or {}
        lines += [
            f"## Trade set: {_cell(trade_set)}",
            "",
            f"Rows: {_int(block.get('n'))}; matches: {_int(block.get('n_matches'))}; "
            f"null anticipated flag (excluded): {_int(block.get('n_null_anticipated'))}",
            "",
            "| Group | Rows | Clusters | Mean edge_settle | CI low | CI high |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
        for label, key in (
            ("Anticipated", "anticipated"),
            ("Surprise", "surprise"),
            ("Difference (anticipated - surprise)", "difference"),
        ):
            group = block.get(key) or {}
            rows_value = group.get("n_rows", group.get("n"))
            lines.append(
                f"| {label} | {_int(rows_value)} | {_int(group.get('n_clusters'))} | "
                f"{_num(group.get('mean'))} | {_num(group.get('lo'))} | {_num(group.get('hi'))} |"
            )
        lines.append("")

    lines += ["## Ranked candidates", ""]
    if not candidates:
        lines += ["No candidates.", ""]
    for cand in candidates:
        lines.append(
            f"- {_cell(cand.get('name'))}: effect {_num(cand.get('effect'))}, "
            f"CI low {_num(cand.get('lo'))}, CI high {_num(cand.get('hi'))}, "
            f"source {_cell(cand.get('source'))}"
        )
    return "\n".join(lines) + "\n"
