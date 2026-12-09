#!/usr/bin/env python3
"""Clean-wallet coverage and markout sensitivity of the copy-trade panel.

Implements the coverage half of
``docs/COPY_TRADE_CLEAN_WALLET_PREREGISTRATION_2026-12-09.md``: does the taker
markout survive in wallets whose tape inventory is covered by recorded buys?
The runner reads the frozen event panel and the tape's fill events read-only,
clamps inventory for the panel's wallets only, attaches the fixed coverage
buckets to the panel and reports the markout by bucket plus a wallet-cluster
bootstrap of the 30-second difference between the clean set and the most naked
set.

Research only: no orders, no venue credentials, no fund movement, no
profitability claim.  The panel and tape are never written to; the artifact and
its note are written atomically and the note is rendered from the artifact
alone.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import random
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import config
from backend.data.copy_trade import capture as capture_curve
from backend.data.copy_trade import clean_wallet

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PANEL = Path(config.VAR_DIR) / "research" / "copy_trade_panel.parquet"
DEFAULT_EVENTS = Path(config.FACTORS_DIR) / "trader_tape_events.parquet"
DEFAULT_OUTPUT = Path(config.FACTORS_DIR) / "copy_trade_clean_wallet.json"
DEFAULT_TRADES = (
    Path(config.FACTORS_DIR) / "copy_trade_clean_wallet_trades.parquet"
)
DEFAULT_NOTE = Path(config.FACTORS_DIR) / "copy_trade_clean_wallet_note.md"

SCHEMA = "copy_trade_clean_wallet_v1"
LABEL = "copy_trade_clean_wallet"
BOOTSTRAP_DRAWS = 2000
BOOTSTRAP_SEED = 20261209
#: Registered interval is 5-95%, i.e. a 0.90 central level.
CI_LEVEL = 0.90
INTERVAL_LABEL = "5-95"
BOOTSTRAP_HORIZON = "30s"
CLEAN_BUCKET = "clean"
NAKED_BUCKET = "naked"
CAPTURE_DELAYS: tuple[str, ...] = ("5s", "15s")
REFERENCE_ROLE = "taker"

PANEL_COLUMNS: tuple[str, ...] = (
    "wallet",
    "condition_id",
    "token_symbol",
    "league",
    "timestamp",
    "role",
    "exec_price",
    "shares",
    "cost_usd",
    "markout_bp_5s",
    "markout_bp_15s",
    "markout_bp_30s",
    "markout_bp_300s",
    "vwap_0s",
    "vwap_5s",
    "vwap_15s",
    "mark_30s",
)

EVENT_COLUMNS: tuple[str, ...] = (
    "wallet",
    "condition_id",
    "token_symbol",
    "timestamp",
    "log_index",
    "signed_tokens",
    "exec_price",
)

#: Columns that identify a panel fill on the tape for the covered flag.  The
#: panel keeps one row per fill but not ``log_index``, so fills that share a
#: timestamp join to the same key and share one flag.
FILL_KEY_COLUMNS: tuple[str, ...] = (
    "wallet",
    "condition_id",
    "token_symbol",
    "timestamp",
)

_INTERNAL_KEYS: tuple[str, ...] = (
    "_wallet_key",
    "_condition_key",
    "_token_key",
    "_timestamp_key",
)

LIMITATIONS: tuple[str, ...] = (
    "The row-level flag is per fill: a panel row is covered only when the "
    "wallet's cumulative naked USD is zero at that fill within its "
    "(wallet, condition_id, token_symbol) group, in "
    "(timestamp, log_index, tie-break) order. A naked sell in one market "
    "never marks a fill in another market uncovered. The panel does not "
    "carry log_index, so fills that share the key (wallet, condition_id, "
    "token_symbol, timestamp) share one flag and the strictest fill decides "
    "it; a key with an unknown-priced naked sell is null, never covered.",
    "Coverage is measured on the tape alone. Polymarket conversions and "
    "off-tape transfers leave no fill, so an uncovered sell is reported as "
    "naked and its cause is unknown; naked_share is an upper bound on "
    "uninformed flow, not proof of a transfer.",
    "Only wallets that appear in the frozen panel are clamped. A wallet "
    "outside the panel cannot move another wallet's position, but the tape "
    "slice is not the full 15.6M-row event frame.",
    "A sell whose exec_price is null has unknown notional. It is counted "
    "in unpriced_sell_fills and its wallet's naked_share is null (the priced "
    "numerator and denominator are incomplete); no price is imputed and the "
    "unpriced sell is never read as zero.",
    "The clean set is strict equality on a floating-point cumulative sum. If "
    "the barrier leaves a single token of rounding residue the wallet is not "
    "clean; the bucket labels, edges and threshold are fixed in advance and "
    "are not relaxed to make the set non-empty.",
    "Buckets are the registered clean / near_clean / partial / naked labels "
    "with edges 0, 0.05 and 0.2, and are never tuned on the markout. Moving a "
    "boundary after seeing the result would be a new study. A null-share "
    "wallet is not_applicable and is never coerced to clean or naked.",
    "Markout is a mid/last-print change over a horizon. It is not a tradable "
    "return: fees, spread and impact are excluded, and the panel is a "
    "selected set of copied buys, not the population of fills. Capture "
    "ratios are ratios of means at the 30 s horizon and are reported only "
    "when the cell has the capture curve's minimum signal count and a "
    "strictly positive mean raw move.",
    "The bootstrap resamples wallets with replacement, not fills. Fills in "
    "one wallet share the wallet's behaviour and are not independent; the "
    "interval describes wallet-to-wallet variation only. The interval is the "
    "registered 5-95% percentile interval.",
    "A fill with a null markout has no weight in a notional-weighted mean; it "
    "is counted and never imputed. A bucket with no fills is reported as "
    "n_fills = 0 rather than dropped. The wallet-level bucket and the "
    "row-level covered flag are separate tables and never one column.",
    "The tie-break column (tx_fingerprint when the tape carries it) is "
    "projected into the clamp when present. When the event frame has no "
    "tie-break column the run records tie_break_column = null and orders on "
    "(timestamp, log_index) only; that ordering gap is flagged in the "
    "provenance, not hidden.",
    "No order was placed, no venue credential exists and no fund moved. "
    "Nothing in this artifact says a strategy works or should be traded.",
)


class MissingColumns(ValueError):
    """A required input column is absent; the run fails, never falls back."""


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------


def _fail(message: str) -> int:
    print(f"{LABEL}: {message}", file=sys.stderr)
    return 2


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _relative(path: Path) -> str:
    resolved = path.resolve()
    for base in (ROOT, Path(config.VAR_DIR).resolve().parent):
        try:
            return str(resolved.relative_to(base))
        except ValueError:
            continue
    return str(path)


def _require_file_columns(
    path: Path, columns: tuple[str, ...], label: str
) -> None:
    try:
        schema = pl.read_parquet_schema(path)
    except OSError as error:
        raise MissingColumns(f"cannot read {label} schema {path}: {error}") from error
    missing = [column for column in columns if column not in schema]
    if missing:
        raise MissingColumns(
            f"{label} missing required column(s): {', '.join(missing)}"
        )


def _require_frame_columns(
    frame: pl.DataFrame, columns: tuple[str, ...], label: str
) -> None:
    missing = [column for column in columns if column not in frame.columns]
    if missing:
        raise MissingColumns(
            f"{label} missing required column(s): {', '.join(missing)}"
        )


def load_panel(path: Path) -> pl.DataFrame:
    _require_file_columns(path, PANEL_COLUMNS, "panel")
    return pl.read_parquet(path, columns=list(PANEL_COLUMNS))


def panel_wallets(panel: pl.DataFrame) -> set[str]:
    return set(
        panel["wallet"].cast(pl.Utf8).str.to_lowercase().unique().to_list()
    )


def load_events(
    path: Path, wallets: set[str]
) -> tuple[pl.DataFrame, str | None]:
    """Project the clamp's columns (and its tie-break) and restrict wallets.

    Restricting before the clamp is the difference between 17.7 s and a run
    that does not finish: the full tape is never clamped.  The tie-break
    column the tape clamp would use (``tx_fingerprint`` on the stored tape,
    ``_event_order`` on a prepared frame) is projected when present so the
    runner orders on the same key as
    :func:`backend.data.factors.tape.wallet_inventory_completeness`; ``None``
    is returned when the frame carries no tie-break at all.
    """

    try:
        schema = pl.read_parquet_schema(path)
    except OSError as error:
        raise MissingColumns(f"cannot read events schema {path}: {error}") from error
    missing = [column for column in EVENT_COLUMNS if column not in schema]
    if missing:
        raise MissingColumns(
            f"events missing required column(s): {', '.join(missing)}"
        )
    tie_break = clean_wallet.tie_break_column(schema)
    columns = list(EVENT_COLUMNS)
    if tie_break is not None:
        columns.append(tie_break)
    frame = (
        pl.scan_parquet(path)
        .select(columns)
        .filter(
            pl.col("wallet")
            .cast(pl.Utf8)
            .str.to_lowercase()
            .is_in(sorted(wallets))
        )
        .collect()
    )
    return frame, tie_break


# ---------------------------------------------------------------------------
# Fill-level covered flag
# ---------------------------------------------------------------------------


def _fill_keys() -> list[pl.Expr]:
    """Join keys shared by the panel and :func:`clean_wallet.fill_coverage`.

    Wallets are lowercased because ``0x`` hex case is only a checksum; ids are
    cast to text and the timestamp to ``Int64`` so a panel and a tape written
    with equivalent-but-different physical types still join.
    """

    return [
        pl.col("wallet").cast(pl.Utf8).str.to_lowercase().alias("_wallet_key"),
        pl.col("condition_id").cast(pl.Utf8).alias("_condition_key"),
        pl.col("token_symbol").cast(pl.Utf8).alias("_token_key"),
        pl.col("timestamp").cast(pl.Int64).alias("_timestamp_key"),
    ]


def fill_covered_keys(fills: pl.DataFrame) -> pl.DataFrame:
    """One covered boolean per ``(wallet, condition, token, timestamp)`` key.

    A key is covered only when *every* matching fill has a non-null
    ``cum_naked_usd`` of exactly zero -- a fill after the group's first naked
    sell is not covered even if that particular fill was, and a null
    cumulative figure (unknown-priced naked sell) is never read as zero.
    ``.all()`` ignores nulls, so the null check is explicit.
    """

    required = (*FILL_KEY_COLUMNS, "cum_naked_usd")
    missing = [column for column in required if column not in fills.columns]
    if missing:
        raise MissingColumns(
            f"fill coverage missing required column(s): {', '.join(missing)}"
        )

    schema: dict[str, pl.DataType] = {
        "_wallet_key": pl.Utf8,
        "_condition_key": pl.Utf8,
        "_token_key": pl.Utf8,
        "_timestamp_key": pl.Int64,
        "_fill_covered": pl.Boolean,
    }
    if fills.height == 0:
        return pl.DataFrame(schema=schema)

    keys = fills.select(
        *_fill_keys(),
        pl.col("cum_naked_usd").is_null().alias("_row_null"),
        (pl.col("cum_naked_usd") == 0.0).alias("_row_zero"),
    )
    grouped = (
        keys.group_by(list(_INTERNAL_KEYS))
        .agg(
            pl.col("_row_null").any().alias("_any_null"),
            pl.col("_row_zero").all().alias("_all_zero"),
        )
        .with_columns(
            pl.when(pl.col("_any_null"))
            .then(pl.lit(None, dtype=pl.Boolean))
            .when(pl.col("_all_zero"))
            .then(pl.lit(True))
            .otherwise(pl.lit(False))
            .alias("_fill_covered"),
        )
        .drop("_any_null", "_all_zero")
    )
    return grouped


def attach_fill_covered(
    panel: pl.DataFrame, fills: pl.DataFrame
) -> tuple[pl.DataFrame, int, int]:
    """Attach the row-level flag as ``row_covered``, keeping the wallet split.

    The wallet bucket and ``wallet_covered`` stay untouched; the two questions
    are never merged into one column.  A panel row whose key matches no tape
    fill has ``row_covered = null`` and is returned as the unmatched count --
    missing is not covered.  A key whose cumulative figure is null is also
    null and counted separately.  The row count is preserved exactly.
    """

    missing = [
        column for column in FILL_KEY_COLUMNS if column not in panel.columns
    ]
    if missing:
        raise MissingColumns(
            f"panel missing fill-key column(s): {', '.join(missing)}"
        )

    keys = fill_covered_keys(fills)
    if keys.height > 0:
        keys = keys.with_columns(pl.lit(True).alias("_has_key"))
    else:
        keys = keys.with_columns(
            pl.lit(None, dtype=pl.Boolean).alias("_has_key")
        )
    joined = panel.with_columns(_fill_keys()).join(
        keys, on=list(_INTERNAL_KEYS), how="left", maintain_order="left"
    )
    if joined.height != panel.height:
        raise ValueError("fill coverage join changed the panel row count")

    unmatched = int(joined["_has_key"].is_null().sum())
    null_covered = int(
        (
            joined["_has_key"].is_not_null()
            & joined["_fill_covered"].is_null()
        ).sum()
    )
    attached = joined.with_columns(
        pl.col("_fill_covered").alias("row_covered")
    ).drop(*_INTERNAL_KEYS, "_fill_covered", "_has_key")
    if attached.height != panel.height:
        raise ValueError("fill coverage attach changed the panel row count")
    return attached, unmatched, null_covered


# ---------------------------------------------------------------------------
# Bootstrap
# ---------------------------------------------------------------------------


def _cells(frame: pl.DataFrame, column: str) -> dict[str, tuple[float, float]]:
    """Per wallet ``(sum |cost| * markout, sum |cost|)`` with stable sums."""

    numer: defaultdict[str, list[float]] = defaultdict(list)
    weight: defaultdict[str, list[float]] = defaultdict(list)
    for wallet, mark, cost in zip(
        frame["wallet"].to_list(),
        frame[column].to_list(),
        frame["cost_usd"].to_list(),
    ):
        if mark is None or cost is None:
            continue
        mass = abs(float(cost))
        if mass == 0.0:
            continue
        numer[str(wallet)].append(mass * float(mark))
        weight[str(wallet)].append(mass)
    return {
        wallet: (math.fsum(numer[wallet]), math.fsum(weight[wallet]))
        for wallet in numer
    }


def _pooled(cells: dict[str, tuple[float, float]]) -> float | None:
    total_numer = math.fsum(value[0] for value in cells.values())
    total_weight = math.fsum(value[1] for value in cells.values())
    if total_weight <= 0.0:
        return None
    return total_numer / total_weight


def _percentile(values: list[float], quantile: float) -> float:
    ordered = sorted(values)
    if not ordered:
        raise ValueError("percentile of an empty sample")
    position = quantile * (len(ordered) - 1)
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    fraction = position - lower
    return ordered[lower] + (ordered[upper] - ordered[lower]) * fraction


def _interval(samples: list[float], draws: int) -> tuple[float | None, float | None]:
    if not samples:
        return None, None
    tail = (1.0 - CI_LEVEL) / 2.0
    return _percentile(samples, tail), _percentile(samples, 1.0 - tail)


def difference_bootstrap(
    panel: pl.DataFrame,
    *,
    draws: int = BOOTSTRAP_DRAWS,
    seed: int = BOOTSTRAP_SEED,
    horizon: str = BOOTSTRAP_HORIZON,
) -> dict[str, Any]:
    """Wallet-cluster bootstrap of the registered ``naked`` minus ``clean``.

    Wallets in either bucket form the resampling universe.  A draw resamples
    wallets with replacement and recomputes both notional-weighted means from
    the sampled wallets' fills; the statistic is ``naked - clean`` so a
    positive estimate means the most naked bucket carries a higher taker
    markout.  A draw with no weight on either side is undefined and counted,
    never replaced by zero.
    """

    column = f"markout_bp_{horizon}"
    takers = panel.filter(
        (pl.col("role") == "taker") & pl.col(column).is_not_null()
    )
    clean = _cells(
        takers.filter(pl.col("wallet_bucket") == CLEAN_BUCKET), column
    )
    naked = _cells(
        takers.filter(pl.col("wallet_bucket") == NAKED_BUCKET), column
    )
    universe = sorted(set(clean) | set(naked))

    clean_mean = _pooled(clean)
    naked_mean = _pooled(naked)
    estimate = (
        None
        if clean_mean is None or naked_mean is None
        else naked_mean - clean_mean
    )

    rng = random.Random(seed)
    samples: list[float] = []
    undefined = 0
    if universe:
        for _ in range(draws):
            numer_clean = weight_clean = 0.0
            numer_naked = weight_naked = 0.0
            for _ in range(len(universe)):
                wallet = universe[rng.randrange(len(universe))]
                cell = clean.get(wallet)
                if cell is not None:
                    numer_clean += cell[0]
                    weight_clean += cell[1]
                cell = naked.get(wallet)
                if cell is not None:
                    numer_naked += cell[0]
                    weight_naked += cell[1]
            if weight_clean <= 0.0 or weight_naked <= 0.0:
                undefined += 1
                continue
            samples.append(numer_naked / weight_naked - numer_clean / weight_clean)

    low, high = _interval(samples, draws)
    return {
        "statistic": f"mean markout {horizon} taker naked minus clean "
        "(notional-weighted, bp)",
        "estimate_bp": estimate,
        "ci_low_bp": low,
        "ci_high_bp": high,
        "ci_level": CI_LEVEL,
        "interval": INTERVAL_LABEL,
        "n_clean_fills": int(
            takers.filter(pl.col("wallet_bucket") == CLEAN_BUCKET).height
        ),
        "n_naked_fills": int(
            takers.filter(pl.col("wallet_bucket") == NAKED_BUCKET).height
        ),
        "n_clean_wallets": len(clean),
        "n_naked_wallets": len(naked),
        "n_wallets": len(universe),
        "valid_draws": len(samples),
        "undefined_draws": undefined,
    }


def covered_bootstrap(
    panel: pl.DataFrame,
    *,
    draws: int = BOOTSTRAP_DRAWS,
    seed: int = BOOTSTRAP_SEED,
    horizon: str = BOOTSTRAP_HORIZON,
) -> dict[str, Any]:
    """Wallet-cluster bootstrap of the covered row-level taker markout mean.

    ``row_covered`` is null when the key cannot be evaluated; null is not
    truthy and those rows are excluded, then counted in the artifact.
    """

    column = f"markout_bp_{horizon}"
    covered = panel.filter(
        pl.col("row_covered").fill_null(False)
        & (pl.col("role") == "taker")
        & pl.col(column).is_not_null()
    )
    cells = _cells(covered, column)
    universe = sorted(cells)
    estimate = _pooled(cells)

    rng = random.Random(seed)
    samples: list[float] = []
    undefined = 0
    if universe:
        for _ in range(draws):
            numer = weight = 0.0
            for _ in range(len(universe)):
                wallet = universe[rng.randrange(len(universe))]
                cell = cells.get(wallet)
                if cell is not None:
                    numer += cell[0]
                    weight += cell[1]
            if weight <= 0.0:
                undefined += 1
                continue
            samples.append(numer / weight)

    low, high = _interval(samples, draws)
    return {
        "statistic": f"mean markout {horizon} taker covered fills "
        "(notional-weighted, bp)",
        "estimate_bp": estimate,
        "ci_low_bp": low,
        "ci_high_bp": high,
        "ci_level": CI_LEVEL,
        "interval": INTERVAL_LABEL,
        "n_fills": int(covered.height),
        "n_wallets": len(universe),
        "valid_draws": len(samples),
        "undefined_draws": undefined,
    }


def bucket_bootstrap(
    panel: pl.DataFrame,
    bucket: str,
    *,
    draws: int = BOOTSTRAP_DRAWS,
    seed: int = BOOTSTRAP_SEED,
    horizon: str = BOOTSTRAP_HORIZON,
) -> dict[str, Any]:
    """Wallet-cluster interval for one wallet bucket's taker markout."""

    column = f"markout_bp_{horizon}"
    cell_frame = panel.filter(
        (pl.col("wallet_bucket") == bucket)
        & (pl.col("role") == "taker")
        & pl.col(column).is_not_null()
    )
    cells = _cells(cell_frame, column)
    universe = sorted(cells)
    estimate = _pooled(cells)

    rng = random.Random(seed)
    samples: list[float] = []
    undefined = 0
    if universe:
        for _ in range(draws):
            numer = weight = 0.0
            for _ in range(len(universe)):
                wallet = universe[rng.randrange(len(universe))]
                cell = cells.get(wallet)
                if cell is not None:
                    numer += cell[0]
                    weight += cell[1]
            if weight <= 0.0:
                undefined += 1
                continue
            samples.append(numer / weight)

    low, high = _interval(samples, draws)
    return {
        "bucket": bucket,
        "statistic": f"mean markout {horizon} taker {bucket} "
        "(notional-weighted, bp)",
        "estimate_bp": estimate,
        "ci_low_bp": low,
        "ci_high_bp": high,
        "ci_level": CI_LEVEL,
        "interval": INTERVAL_LABEL,
        "n_fills": int(cell_frame.height),
        "n_wallets": len(universe),
        "valid_draws": len(samples),
        "undefined_draws": undefined,
    }


def reference_markout(
    panel: pl.DataFrame,
    *,
    horizon: str = BOOTSTRAP_HORIZON,
    role: str = REFERENCE_ROLE,
) -> dict[str, Any]:
    """Full-panel reference markout, same construction as the bucket cells."""

    column = f"markout_bp_{horizon}"
    subset = panel.filter(
        (pl.col("role") == role) & pl.col(column).is_not_null()
    )
    cells = _cells(subset, column)
    return {
        "role": role,
        "horizon": horizon,
        "statistic": f"mean markout {horizon} {role} full panel "
        "(notional-weighted, bp)",
        "estimate_bp": _pooled(cells),
        "n_fills": int(subset.height),
        "n_wallets": len(cells),
    }


def capture_ratios(
    panel: pl.DataFrame,
    *,
    horizon: str = BOOTSTRAP_HORIZON,
    delays: tuple[str, ...] = CAPTURE_DELAYS,
) -> dict[str, Any]:
    """Capture ratios at 5 s and 15 s against the 30 s raw move.

    Same construction as the capture curve: ``raw = m(t+h) - fill(t+0)`` and
    ``capture = m(t+h) - fill(t+d)`` in bp of ``vwap_0s``, reported as
    ``mean(capture) / mean(raw)`` only when the mean raw move is strictly
    positive and the cell has at least the capture curve's minimum signal
    count.  Cells are the registered taker clean and naked buckets plus the
    full-panel taker reference.
    """

    mark_column = f"mark_{horizon}"
    _require_frame_columns(
        panel,
        ("role", "wallet_bucket", "vwap_0s", mark_column, *(
            f"vwap_{delay}" for delay in delays
        )),
        "capture panel",
    )
    takers = panel.filter(pl.col("role") == REFERENCE_ROLE)
    cells: dict[str, Any] = {}
    for bucket in (CLEAN_BUCKET, NAKED_BUCKET, "all"):
        frame = takers if bucket == "all" else takers.filter(
            pl.col("wallet_bucket") == bucket
        )
        entry: dict[str, Any] = {"n_fills": int(frame.height)}
        for delay in delays:
            base = pl.col("vwap_0s")
            entry_column = pl.col(f"vwap_{delay}")
            mark = pl.col(mark_column)
            usable = (
                base.is_not_null()
                & entry_column.is_not_null()
                & mark.is_not_null()
                & (base > 0.0)
                & (entry_column > 0.0)
                & (mark > 0.0)
            )
            usable_frame = frame.filter(usable)
            n = int(usable_frame.height)
            item: dict[str, Any] = {"n": n}
            if n == 0:
                item.update(
                    mean_raw_bp=None, mean_capture_bp=None, ratio=None
                )
            else:
                raw = usable_frame.select(
                    (10_000.0 * (mark - base) / base).alias("raw_bp")
                )["raw_bp"].to_list()
                capture = usable_frame.select(
                    (10_000.0 * (mark - entry_column) / base).alias(
                        "capture_bp"
                    )
                )["capture_bp"].to_list()
                mean_raw = math.fsum(raw) / n
                mean_capture = math.fsum(capture) / n
                reportable = (
                    n >= capture_curve.MIN_CELL_SIGNALS and mean_raw > 0.0
                )
                item.update(
                    mean_raw_bp=mean_raw,
                    mean_capture_bp=mean_capture,
                    ratio=(
                        mean_capture / mean_raw if reportable else None
                    ),
                    reportable=reportable,
                    min_signals=capture_curve.MIN_CELL_SIGNALS,
                )
            entry[f"capture_{delay}"] = item
        cells[bucket] = entry
    return {
        "horizon": horizon,
        "base": "vwap_0s",
        "definition": "mean(capture) / mean(raw), bp of vwap_0s",
        "cells": cells,
    }


TRADES_COLUMNS: tuple[str, ...] = (
    "wallet",
    "condition_id",
    "token_symbol",
    "timestamp",
    "role",
    "exec_price",
    "shares",
    "notional_usd",
    "wallet_bucket",
    "wallet_covered",
    "row_covered",
    "naked_notional_at_fill_usd",
    "wallet_naked_share",
    "markout_bp_30s",
    "markout_bp_5s",
    "markout_bp_15s",
    "capture_5s",
    "capture_15s",
    "league",
    "decision_month",
)


def build_trades(
    panel_with_buckets: pl.DataFrame, fills: pl.DataFrame
) -> pl.DataFrame:
    """One row per panel fill with both split labels kept separate.

    ``wallet_bucket`` is the retrospective wallet split; ``row_covered`` is
    the causal row-level flag (true / false / null).  The per-key naked
    notional is the group's running total at that key and is null when any
    matching fill could not be priced.
    """

    _require_frame_columns(
        panel_with_buckets,
        (
            "wallet",
            "condition_id",
            "token_symbol",
            "timestamp",
            "role",
            "exec_price",
            "shares",
            "cost_usd",
            "wallet_bucket",
            "wallet_covered",
            "row_covered",
            "naked_share",
            "league",
            "markout_bp_5s",
            "markout_bp_15s",
            "markout_bp_30s",
            "vwap_0s",
            "vwap_5s",
            "vwap_15s",
            "mark_30s",
        ),
        "trades panel",
    )
    keyed = fills.select(
        *_fill_keys(),
        pl.col("cum_naked_usd").alias("_cum_naked_usd"),
    ).group_by(list(_INTERNAL_KEYS)).agg(
        pl.col("_cum_naked_usd").is_null().any().alias("_any_null"),
        pl.col("_cum_naked_usd").max().alias("_cum_max"),
    ).with_columns(
        pl.when(pl.col("_any_null"))
        .then(pl.lit(None, dtype=pl.Float64))
        .otherwise(pl.col("_cum_max"))
        .alias("naked_notional_at_fill_usd")
    ).drop("_any_null", "_cum_max")

    base = pl.col("vwap_0s")
    mark = pl.col("mark_30s")

    def _row_capture(entry: pl.Expr) -> pl.Expr:
        usable = (
            base.is_not_null()
            & entry.is_not_null()
            & mark.is_not_null()
            & (base > 0.0)
            & (entry > 0.0)
            & (mark > 0.0)
        )
        return (
            pl.when(usable)
            .then(10_000.0 * (mark - entry) / base)
            .otherwise(None)
        )

    joined = panel_with_buckets.with_columns(_fill_keys()).join(
        keyed, on=list(_INTERNAL_KEYS), how="left", maintain_order="left"
    )
    if joined.height != panel_with_buckets.height:
        raise ValueError("trades join changed the panel row count")
    return (
        joined.with_columns(
            pl.col("cost_usd").alias("notional_usd"),
            pl.col("naked_share").alias("wallet_naked_share"),
            _row_capture(pl.col("vwap_5s")).alias("capture_5s"),
            _row_capture(pl.col("vwap_15s")).alias("capture_15s"),
            pl.from_epoch(
                pl.col("timestamp").cast(pl.Int64), time_unit="s"
            )
            .dt.strftime("%Y-%m")
            .alias("decision_month"),
        )
        .select(*TRADES_COLUMNS)
    )


# ---------------------------------------------------------------------------
# Artifact
# ---------------------------------------------------------------------------


def _data_version(
    panel_digest: str,
    events_digest: str,
    panel_rows: int,
    event_rows: int,
    *,
    code_version: str,
    tie_break: str | None,
) -> str:
    """Semantic version: inputs, registered labels/edges, code and tie-break.

    The inputs alone do not distinguish two code versions, so the checkout's
    git SHA is part of the hash; a semantic fix is a new version even when the
    bytes of the two inputs are unchanged.
    """

    material = "|".join(
        (
            SCHEMA,
            panel_digest,
            events_digest,
            str(panel_rows),
            str(event_rows),
            ",".join(clean_wallet.BUCKET_LABELS),
            ",".join(str(edge) for edge in clean_wallet.BUCKET_EDGES),
            f"ci={CI_LEVEL}",
            f"tie={tie_break or 'none'}",
            f"code={code_version}",
        )
    )
    return "sha256:" + hashlib.sha256(material.encode("utf-8")).hexdigest()


def build(
    *,
    panel_path: Path,
    events_path: Path,
    draws: int = BOOTSTRAP_DRAWS,
    seed: int = BOOTSTRAP_SEED,
    output_path: Path | None = None,
    trades_path: Path | None = None,
) -> tuple[dict[str, Any], pl.DataFrame]:
    """Compute the artifact and the registered per-fill trade table."""

    panel = load_panel(panel_path)
    wallets = panel_wallets(panel)
    if not wallets:
        raise ValueError("panel has no wallet")
    events, tie_break = load_events(events_path, wallets)
    if events.height == 0:
        raise ValueError("no event fill for any panel wallet")

    coverage = clean_wallet.inventory_coverage(events, wallets=wallets)
    with_buckets = clean_wallet.attach_buckets(panel, coverage)
    fills = clean_wallet.fill_coverage(events, wallets=wallets)
    with_buckets, unmatched_fill_coverage, null_fill_coverage = (
        attach_fill_covered(with_buckets, fills)
    )
    if panel.height > 0 and unmatched_fill_coverage == panel.height:
        raise ValueError(
            "wholesale fill-coverage join mismatch: no panel row matched a "
            "tape fill key; refusing to publish covered=False for every row"
        )

    summary = clean_wallet.bucket_summary(with_buckets)
    wallet_counts = clean_wallet.wallet_bucket_counts(with_buckets)
    trades = build_trades(with_buckets, fills)

    covered_mask = pl.col("row_covered").fill_null(False) & (
        pl.col("role") == "taker"
    )
    covered_fill_count = int(with_buckets.filter(covered_mask).height)
    row_covered_null = int(
        with_buckets["row_covered"].is_null().sum()
    )
    strict_zero_wallets = int(
        coverage.filter(pl.col("naked_share") == 0.0).height
    )
    priced_sell_wallets = int(
        coverage.filter(
            pl.col("naked_share").is_not_null()
        ).height
    )
    unpriced_sell_fills = int(
        coverage["unpriced_sell_fills"].sum()
    )
    unpriced_sell_wallets = int(
        coverage.filter(pl.col("unpriced_sell_fills") > 0).height
    )
    naked_share_gt_1_rows = int(
        coverage.filter(pl.col("naked_share") > 1.0).height
    )
    not_applicable_wallets = int(
        coverage["naked_share"].is_null().sum()
    )

    bucketed_wallets = int(
        sum(
            row["n_wallets"]
            for row in wallet_counts.to_dicts()
            if row["bucket"] in clean_wallet.BUCKET_LABELS
        )
    )
    if bucketed_wallets != priced_sell_wallets:
        raise ValueError(
            "bucket wallet counts do not reconcile with priced-sell wallets: "
            f"{bucketed_wallets} vs {priced_sell_wallets}"
        )

    # The verdict is wallet-level only: the row-level covered subset is a
    # separate sensitivity and never ORed into this boolean.
    clean_set_empty = strict_zero_wallets == 0

    panel_digest = _sha256_file(panel_path)
    events_digest = _sha256_file(events_path)
    code_version = config.code_version()

    artifact: dict[str, Any] = {
        "schema": SCHEMA,
        "data_version": _data_version(
            panel_digest,
            events_digest,
            panel.height,
            events.height,
            code_version=code_version,
            tie_break=tie_break,
        ),
        "provenance": {
            "code_version": code_version,
            "git_sha": code_version,
            "tie_break_column": tie_break,
            "bucket_labels": list(clean_wallet.BUCKET_LABELS),
            "bucket_edges": list(clean_wallet.BUCKET_EDGES),
            "not_applicable_label": clean_wallet.NOT_APPLICABLE_BUCKET,
            "ci_level": CI_LEVEL,
            "interval": INTERVAL_LABEL,
        },
        "inputs": {
            "panel": {
                "path": _relative(panel_path),
                "sha256_16": panel_digest[:16],
                "rows": int(panel.height),
            },
            "events": {
                "path": _relative(events_path),
                "sha256_16": events_digest[:16],
                "rows": int(events.height),
            },
        },
        "counts": {
            "panel_fills": int(panel.height),
            "panel_wallets": len(wallets),
            "coverage_wallets": int(coverage.height),
            "priced_sell_wallets": priced_sell_wallets,
            "strict_zero_wallets": strict_zero_wallets,
            "not_applicable_wallets": not_applicable_wallets,
            "unpriced_sell_wallets": unpriced_sell_wallets,
            "unpriced_sell_fills": unpriced_sell_fills,
            "naked_share_gt_1_rows": naked_share_gt_1_rows,
            "covered_fill_count": covered_fill_count,
            "covered_subset_empty": covered_fill_count == 0,
            "row_covered_null": row_covered_null,
            "unmatched_fill_coverage": unmatched_fill_coverage,
            "null_fill_coverage": null_fill_coverage,
            "join_status": "ok" if unmatched_fill_coverage == 0 else "partial",
            "clean_bucket_fills": int(
                summary.filter(pl.col("bucket") == CLEAN_BUCKET)["n_fills"].sum()
            ),
        },
        "clean_set_empty": clean_set_empty,
        "wallet_buckets": wallet_counts.to_dicts(),
        "buckets": summary.to_dicts(),
        "reference": reference_markout(with_buckets),
        "capture": capture_ratios(with_buckets),
        "bootstrap": {
            "method": "wallet_cluster_percentile",
            "ci_level": CI_LEVEL,
            "interval": INTERVAL_LABEL,
            "draws": draws,
            "seed": seed,
            "horizon": BOOTSTRAP_HORIZON,
            "naked_minus_clean_30s_taker": difference_bootstrap(
                with_buckets, draws=draws, seed=seed
            ),
            "covered_30s_taker": covered_bootstrap(
                with_buckets, draws=draws, seed=seed
            ),
            "bucket_intervals": {
                bucket: bucket_bootstrap(
                    with_buckets, bucket, draws=draws, seed=seed
                )
                for bucket in clean_wallet.BUCKET_LABELS
            },
        },
        "limitations": list(LIMITATIONS),
    }
    if output_path is not None:
        artifact["artifact_path"] = _relative(output_path)
    if trades_path is not None:
        artifact["trades_path"] = _relative(trades_path)
    return artifact, trades


def build_artifact(
    *,
    panel_path: Path,
    events_path: Path,
    draws: int = BOOTSTRAP_DRAWS,
    seed: int = BOOTSTRAP_SEED,
    output_path: Path | None = None,
) -> dict[str, Any]:
    """Artifact-only entry point (the trade table is written by :func:`main`)."""

    artifact, _ = build(
        panel_path=panel_path,
        events_path=events_path,
        draws=draws,
        seed=seed,
        output_path=output_path,
    )
    return artifact


# ---------------------------------------------------------------------------
# Note
# ---------------------------------------------------------------------------


def _fmt(value: Any, digits: int = 3) -> str:
    if value is None:
        return "not available"
    return f"{float(value):,.{digits}f}"


def render_note(artifact: dict[str, Any]) -> str:
    """Render the note from the artifact alone; no number is typed by hand."""

    counts = artifact["counts"]
    bootstrap = artifact["bootstrap"]
    difference = bootstrap["naked_minus_clean_30s_taker"]
    covered = bootstrap["covered_30s_taker"]
    reference = artifact["reference"]
    capture = artifact["capture"]
    provenance = artifact["provenance"]
    source = artifact.get(
        "artifact_path",
        _relative(DEFAULT_OUTPUT),
    )
    clean_state = "yes" if artifact["clean_set_empty"] else "no"
    interval = bootstrap["interval"]

    lines: list[str] = [
        "# Clean-wallet coverage and markout sensitivity — result",
        "",
        f"> Generated by `scripts/copy_trade_clean_wallet.py` from `{source}`; "
        "every number below is read from that artifact. Historical simulation "
        "only: no order was placed, no fund moved, and nothing here says a "
        "strategy is profitable.",
        "",
        "## Question",
        "",
        "Does the taker markout survive in wallets whose on-tape inventory is "
        "covered by recorded buys, and does it differ between the strictly "
        "covered set and the most naked set?",
        "",
        "## Coverage",
        "",
        f"- panel fills {counts['panel_fills']:,} across "
        f"{counts['panel_wallets']:,} wallets",
        f"- wallets with coverage {counts['coverage_wallets']:,}; priced-sell "
        f"wallets {counts['priced_sell_wallets']:,}; exactly zero naked share "
        f"{counts['strict_zero_wallets']:,}",
        f"- not_applicable wallets (no usable priced sell) "
        f"{counts['not_applicable_wallets']:,}; unpriced sell fills "
        f"{counts['unpriced_sell_fills']:,} in "
        f"{counts['unpriced_sell_wallets']:,} wallets",
        f"- covered taker fills {counts['covered_fill_count']:,}; fills in "
        f"the `{CLEAN_BUCKET}` bucket {counts['clean_bucket_fills']:,}",
        f"- row-level covered subset empty: "
        f"**{'yes' if counts['covered_subset_empty'] else 'no'}** "
        "(a separate sensitivity, not the wallet verdict)",
        f"- panel rows with no matching tape fill key "
        f"{counts['unmatched_fill_coverage']:,}; rows with a null causal "
        f"coverage {counts['row_covered_null']:,}",
        f"- clean set empty (wallet level): **{clean_state}**",
        "",
        "## Wallet bucket counts",
        "",
        "| bucket | wallets | fills | 30 s markouts |",
        "|---|---|---|---|",
    ]
    for row in artifact["wallet_buckets"]:
        lines.append(
            f"| {row['bucket']} | {row['n_wallets']:,} | "
            f"{row['n_fills']:,} | {row['n_markout_bp_30s']:,} |"
        )
    lines += [
        "",
        "`not_applicable` wallets have no usable priced sell; `unknown` wallets "
        "have no coverage row at all. Neither is clean and neither is coerced "
        "to 0 or 1.",
        "",
        "## Markout by fixed bucket",
        "",
        "| bucket | role | fills | wallets | notional USD | mean 30 s (bp) | "
        "null 30 s |",
        "|---|---|---|---|---|---|---|",
    ]
    for row in artifact["buckets"]:
        lines.append(
            f"| {row['bucket']} | {row['role']} | {row['n_fills']:,} | "
            f"{row['n_wallets']:,} | {_fmt(row['notional_usd'], 2)} | "
            f"{_fmt(row['mean_markout_bp_30s'], 2)} | "
            f"{row['n_null_markout_bp_30s']:,} |"
        )
    lines += [
        "",
        "Notional-weighted means; a null markout carries no weight and is "
        "counted, never imputed.",
        "",
        "## Reference markout",
        "",
        f"- full panel {reference['role']} 30 s: "
        f"{_fmt(reference['estimate_bp'], 2)} bp over "
        f"{reference['n_fills']:,} fills and {reference['n_wallets']:,} wallets",
        "",
        "## Capture against the 30 s raw move",
        "",
        "| bucket | 5 s ratio | 15 s ratio | 5 s fills | 15 s fills |",
        "|---|---|---|---|---|",
    ]
    for bucket in (CLEAN_BUCKET, NAKED_BUCKET, "all"):
        cell = capture["cells"][bucket]
        five = cell["capture_5s"]
        fifteen = cell["capture_15s"]
        lines.append(
            f"| {bucket} | {_fmt(five['ratio'])} | {_fmt(fifteen['ratio'])} | "
            f"{five['n']:,} | {fifteen['n']:,} |"
        )
    lines += [
        "",
        f"Ratio of means in bp of `{capture['base']}` at horizon "
        f"{capture['horizon']}; a ratio is reported only when the mean raw "
        "move is strictly positive and the cell has the capture curve's "
        "minimum signal count.",
        "",
        "## Wallet-cluster bootstrap (30 s taker)",
        "",
        f"- `{NAKED_BUCKET}` minus `{CLEAN_BUCKET}`: "
        f"{_fmt(difference['estimate_bp'], 2)} bp "
        f"({interval}% CI {_fmt(difference['ci_low_bp'], 2)} to "
        f"{_fmt(difference['ci_high_bp'], 2)}), "
        f"{difference['n_clean_fills']:,} clean fills / "
        f"{difference['n_naked_fills']:,} naked fills, "
        f"{difference['undefined_draws']:,} undefined of "
        f"{bootstrap['draws']:,} draws",
        f"- covered taker mean: {_fmt(covered['estimate_bp'], 2)} bp "
        f"({interval}% CI {_fmt(covered['ci_low_bp'], 2)} to "
        f"{_fmt(covered['ci_high_bp'], 2)}), {covered['n_fills']:,} fills, "
        f"{covered['undefined_draws']:,} undefined of "
        f"{bootstrap['draws']:,} draws",
        "",
        "| bucket | estimate (bp) | CI low | CI high | fills |",
        "|---|---|---|---|---|",
    ]
    for bucket in clean_wallet.BUCKET_LABELS:
        band = bootstrap["bucket_intervals"][bucket]
        lines.append(
            f"| {bucket} | {_fmt(band['estimate_bp'], 2)} | "
            f"{_fmt(band['ci_low_bp'], 2)} | {_fmt(band['ci_high_bp'], 2)} | "
            f"{band['n_fills']:,} |"
        )
    lines += [
        "",
        f"Method `{bootstrap['method']}`, seed {bootstrap['seed']}, "
        f"{bootstrap['draws']:,} draws; the {interval}% interval covers "
        "wallet-to-wallet variation only.",
        "",
        "## Limits",
        "",
    ]
    lines += [f"- {item}" for item in artifact["limitations"]]
    lines += [
        "",
        "## Provenance",
        "",
        f"- data version `{artifact['data_version']}`",
        f"- code version `{provenance['code_version']}` "
        f"(git SHA `{provenance['git_sha']}`)",
        f"- tie-break column `{provenance['tie_break_column']}`; bucket edges "
        f"{provenance['bucket_edges']}",
        f"- panel `{artifact['inputs']['panel']['path']}` sha256[:16] "
        f"`{artifact['inputs']['panel']['sha256_16']}` "
        f"({artifact['inputs']['panel']['rows']:,} rows)",
        f"- events `{artifact['inputs']['events']['path']}` sha256[:16] "
        f"`{artifact['inputs']['events']['sha256_16']}` "
        f"({artifact['inputs']['events']['rows']:,} rows)",
    ]
    if "trades_path" in artifact:
        lines.append(f"- trades table `{artifact['trades_path']}`")
    lines += [
        "",
        f"Schema `{artifact['schema']}`.",
        "",
    ]
    return "\n".join(lines)


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _write_atomic_parquet(path: Path, frame: pl.DataFrame) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    frame.write_parquet(tmp)
    os.replace(tmp, path)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--panel", type=Path, default=DEFAULT_PANEL)
    parser.add_argument("--events", type=Path, default=DEFAULT_EVENTS)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--trades", type=Path, default=DEFAULT_TRADES)
    parser.add_argument("--note", type=Path, default=DEFAULT_NOTE)
    parser.add_argument("--bootstrap", type=int, default=BOOTSTRAP_DRAWS)
    parser.add_argument("--seed", type=int, default=BOOTSTRAP_SEED)
    args = parser.parse_args(argv)

    for path, label in ((args.panel, "panel"), (args.events, "events")):
        if not path.is_file():
            return _fail(f"missing {label} input: {path}")
    if args.bootstrap <= 0:
        return _fail("--bootstrap must be positive")

    try:
        artifact, trades = build(
            panel_path=args.panel,
            events_path=args.events,
            draws=args.bootstrap,
            seed=args.seed,
            output_path=args.output,
            trades_path=args.trades,
        )
    except MissingColumns as error:
        return _fail(str(error))
    except (OSError, ValueError) as error:
        return _fail(f"cannot build artifact: {error}")

    payload = json.dumps(artifact, sort_keys=True, indent=2) + "\n"
    _write_atomic(args.output, payload)
    _write_atomic(args.note, render_note(artifact))
    _write_atomic_parquet(args.trades, trades)

    difference = artifact["bootstrap"]["naked_minus_clean_30s_taker"]
    print(
        f"{LABEL}: clean_set_empty={artifact['clean_set_empty']} "
        f"strict_zero_wallets={artifact['counts']['strict_zero_wallets']} "
        f"not_applicable={artifact['counts']['not_applicable_wallets']} "
        f"covered_fills={artifact['counts']['covered_fill_count']} "
        f"naked_minus_clean_30s_bp={difference['estimate_bp']} "
        f"ci=({difference['ci_low_bp']},{difference['ci_high_bp']})"
    )
    print(
        f"{LABEL}: wrote {args.output}, {args.trades} and {args.note}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
