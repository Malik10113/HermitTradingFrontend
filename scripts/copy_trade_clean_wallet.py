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
from backend.data.copy_trade import clean_wallet

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PANEL = Path(config.VAR_DIR) / "research" / "copy_trade_panel.parquet"
DEFAULT_EVENTS = Path(config.FACTORS_DIR) / "trader_tape_events.parquet"
DEFAULT_OUTPUT = Path(config.FACTORS_DIR) / "copy_trade_clean_wallet.json"
DEFAULT_NOTE = Path(config.FACTORS_DIR) / "copy_trade_clean_wallet_note.md"

SCHEMA = "copy_trade_clean_wallet_v1"
LABEL = "copy_trade_clean_wallet"
BOOTSTRAP_DRAWS = 2000
BOOTSTRAP_SEED = 20261209
CI_LEVEL = 0.95
BOOTSTRAP_HORIZON = "30s"
CLEAN_BUCKET = "zero"
DIRTY_BUCKET = "gt_20pct"

PANEL_COLUMNS: tuple[str, ...] = (
    "wallet",
    "condition_id",
    "token_symbol",
    "timestamp",
    "role",
    "exec_price",
    "shares",
    "cost_usd",
    "markout_bp_5s",
    "markout_bp_15s",
    "markout_bp_30s",
    "markout_bp_300s",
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
    "The covered flag is per fill: a panel row is covered only when the "
    "wallet's cumulative naked USD is zero at that fill in "
    "(wallet, timestamp, log_index) order. The panel does not carry "
    "log_index, so fills that share the key (wallet, condition_id, "
    "token_symbol, timestamp) share one flag and the strictest fill decides "
    "it. A panel row whose key matches no tape fill is reported as uncovered "
    "and counted in unmatched_fill_coverage; it is never imputed as covered.",
    "Coverage is measured on the tape alone. Polymarket conversions and "
    "off-tape transfers leave no fill, so an uncovered sell is reported as "
    "naked and its cause is unknown; naked_share is an upper bound on "
    "uninformed flow, not proof of a transfer.",
    "Only wallets that appear in the frozen panel are clamped. A wallet "
    "outside the panel cannot move another wallet's position, but the tape "
    "slice is not the full 15.6M-row event frame.",
    "The clean set is strict equality on a floating-point cumulative sum. If "
    "the barrier leaves a single token of rounding residue the wallet is not "
    "clean; the bucket labels and the threshold are fixed in advance and are "
    "not relaxed to make the set non-empty.",
    "Buckets are fixed ex ante (0, 0.05, 0.2, 1] and are never tuned on the "
    "markout. Moving a boundary after seeing the result would be a new study.",
    "Markout is a mid/last-print change over a horizon. It is not a tradable "
    "return: fees, spread and impact are excluded, and the panel is a "
    "selected set of copied buys, not the population of fills.",
    "The bootstrap resamples wallets with replacement, not fills. Fills in "
    "one wallet share the wallet's behaviour and are not independent; the "
    "interval describes wallet-to-wallet variation only.",
    "A fill with a null markout has no weight in a notional-weighted mean; it "
    "is counted and never imputed. A bucket with no fills is reported as "
    "n_fills = 0 rather than dropped.",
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


def _require_columns(path: Path, columns: tuple[str, ...], label: str) -> None:
    try:
        schema = pl.read_parquet_schema(path)
    except OSError as error:
        raise MissingColumns(f"cannot read {label} schema {path}: {error}") from error
    missing = [column for column in columns if column not in schema]
    if missing:
        raise MissingColumns(
            f"{label} missing required column(s): {', '.join(missing)}"
        )


def load_panel(path: Path) -> pl.DataFrame:
    _require_columns(path, PANEL_COLUMNS, "panel")
    return pl.read_parquet(path, columns=list(PANEL_COLUMNS))


def panel_wallets(panel: pl.DataFrame) -> set[str]:
    return set(
        panel["wallet"].cast(pl.Utf8).str.to_lowercase().unique().to_list()
    )


def load_events(path: Path, wallets: set[str]) -> pl.DataFrame:
    """Project the clamp's columns and restrict to panel wallets first.

    Restricting before the clamp is the difference between 17.7 s and a run
    that does not finish: the full tape is never clamped.
    """

    _require_columns(path, EVENT_COLUMNS, "events")
    return (
        pl.scan_parquet(path)
        .select(list(EVENT_COLUMNS))
        .filter(
            pl.col("wallet")
            .cast(pl.Utf8)
            .str.to_lowercase()
            .is_in(sorted(wallets))
        )
        .collect()
    )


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

    A key is covered only when *every* matching fill has ``cum_naked_usd == 0``
    -- a fill after the wallet's first naked sell is not covered even if that
    particular fill was.  A null cumulative figure is never read as zero.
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

    row_covered = (
        pl.col("cum_naked_usd").fill_null(float("inf")) == 0.0
    ).alias("_row_covered")
    return (
        fills.select(*_fill_keys(), row_covered)
        .group_by(list(_INTERNAL_KEYS))
        .agg(pl.col("_row_covered").all().alias("_fill_covered"))
    )


def attach_fill_covered(
    panel: pl.DataFrame, fills: pl.DataFrame
) -> tuple[pl.DataFrame, int]:
    """Overwrite the panel ``covered`` column with the per-fill flag.

    The wallet buckets and the wallet-level ``naked_share`` stay untouched; only
    ``covered`` is replaced.  A panel row whose key matches no tape fill is
    ``covered = False`` and is returned as the unmatched count -- missing is
    uncovered, never imputed true.  The row count is preserved exactly.
    """

    missing = [
        column for column in FILL_KEY_COLUMNS if column not in panel.columns
    ]
    if missing:
        raise MissingColumns(
            f"panel missing fill-key column(s): {', '.join(missing)}"
        )

    keys = fill_covered_keys(fills)
    joined = panel.with_columns(_fill_keys()).join(
        keys, on=list(_INTERNAL_KEYS), how="left", maintain_order="left"
    )
    if joined.height != panel.height:
        raise ValueError("fill coverage join changed the panel row count")

    unmatched = int(joined["_fill_covered"].is_null().sum())
    attached = joined.with_columns(
        pl.col("_fill_covered").fill_null(False).alias("covered")
    ).drop(*_INTERNAL_KEYS, "_fill_covered")
    if attached.height != panel.height:
        raise ValueError("fill coverage attach changed the panel row count")
    return attached, unmatched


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
    """Wallet-cluster bootstrap of clean minus most-naked taker markout.

    Wallets in either bucket form the resampling universe.  A draw resamples
    wallets with replacement and recomputes both notional-weighted means from
    the sampled wallets' fills; a draw with no weight on either side is
    undefined and counted, never replaced by zero.
    """

    column = f"markout_bp_{horizon}"
    takers = panel.filter(
        (pl.col("role") == "taker") & pl.col(column).is_not_null()
    )
    clean = _cells(takers.filter(pl.col("bucket") == CLEAN_BUCKET), column)
    dirty = _cells(takers.filter(pl.col("bucket") == DIRTY_BUCKET), column)
    universe = sorted(set(clean) | set(dirty))

    clean_mean = _pooled(clean)
    dirty_mean = _pooled(dirty)
    estimate = (
        None if clean_mean is None or dirty_mean is None else clean_mean - dirty_mean
    )

    rng = random.Random(seed)
    samples: list[float] = []
    undefined = 0
    if universe:
        for _ in range(draws):
            numer_clean = weight_clean = 0.0
            numer_dirty = weight_dirty = 0.0
            for _ in range(len(universe)):
                wallet = universe[rng.randrange(len(universe))]
                cell = clean.get(wallet)
                if cell is not None:
                    numer_clean += cell[0]
                    weight_clean += cell[1]
                cell = dirty.get(wallet)
                if cell is not None:
                    numer_dirty += cell[0]
                    weight_dirty += cell[1]
            if weight_clean <= 0.0 or weight_dirty <= 0.0:
                undefined += 1
                continue
            samples.append(numer_clean / weight_clean - numer_dirty / weight_dirty)

    low, high = _interval(samples, draws)
    return {
        "statistic": f"mean markout {horizon} taker {CLEAN_BUCKET} minus "
        f"{DIRTY_BUCKET} (notional-weighted, bp)",
        "estimate_bp": estimate,
        "ci_low_bp": low,
        "ci_high_bp": high,
        "n_zero_fills": int(
            takers.filter(pl.col("bucket") == CLEAN_BUCKET).height
        ),
        "n_gt_20pct_fills": int(
            takers.filter(pl.col("bucket") == DIRTY_BUCKET).height
        ),
        "n_zero_wallets": len(clean),
        "n_gt_20pct_wallets": len(dirty),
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
    """Wallet-cluster bootstrap of the covered taker markout mean."""

    column = f"markout_bp_{horizon}"
    covered = panel.filter(
        pl.col("covered")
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
        "n_fills": int(covered.height),
        "n_wallets": len(universe),
        "valid_draws": len(samples),
        "undefined_draws": undefined,
    }


# ---------------------------------------------------------------------------
# Artifact
# ---------------------------------------------------------------------------


def _data_version(
    panel_digest: str, events_digest: str, panel_rows: int, event_rows: int
) -> str:
    material = "|".join(
        (
            SCHEMA,
            panel_digest,
            events_digest,
            str(panel_rows),
            str(event_rows),
            ",".join(clean_wallet.BUCKET_LABELS),
        )
    )
    return "sha256:" + hashlib.sha256(material.encode("utf-8")).hexdigest()


def build_artifact(
    *,
    panel_path: Path,
    events_path: Path,
    draws: int = BOOTSTRAP_DRAWS,
    seed: int = BOOTSTRAP_SEED,
) -> dict[str, Any]:
    panel = load_panel(panel_path)
    wallets = panel_wallets(panel)
    if not wallets:
        raise ValueError("panel has no wallet")
    events = load_events(events_path, wallets)
    if events.height == 0:
        raise ValueError("no event fill for any panel wallet")

    coverage = clean_wallet.inventory_coverage(events, wallets=wallets)
    with_buckets = clean_wallet.attach_buckets(panel, coverage)
    fills = clean_wallet.fill_coverage(events, wallets=wallets)
    with_buckets, unmatched_fill_coverage = attach_fill_covered(
        with_buckets, fills
    )
    summary = clean_wallet.bucket_summary(with_buckets)

    zero_fills = int(
        summary.filter(pl.col("bucket") == CLEAN_BUCKET)["n_fills"].sum()
    )
    strict_zero_wallets = int(
        coverage.filter(pl.col("naked_share") == 0.0).height
    )
    covered_fill_count = int(
        with_buckets.filter(
            pl.col("covered") & (pl.col("role") == "taker")
        ).height
    )
    clean_set_empty = zero_fills == 0 or covered_fill_count == 0

    panel_digest = _sha256_file(panel_path)
    events_digest = _sha256_file(events_path)

    return {
        "schema": SCHEMA,
        "data_version": _data_version(
            panel_digest, events_digest, panel.height, events.height
        ),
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
            "strict_zero_wallets": strict_zero_wallets,
            "covered_fill_count": covered_fill_count,
            "unmatched_fill_coverage": unmatched_fill_coverage,
            "zero_bucket_fills": zero_fills,
        },
        "clean_set_empty": clean_set_empty,
        "buckets": summary.to_dicts(),
        "bootstrap": {
            "method": "wallet_cluster_percentile",
            "ci_level": CI_LEVEL,
            "draws": draws,
            "seed": seed,
            "horizon": BOOTSTRAP_HORIZON,
            "zero_vs_gt_20pct_30s_taker": difference_bootstrap(
                with_buckets, draws=draws, seed=seed
            ),
            "covered_30s_taker": covered_bootstrap(
                with_buckets, draws=draws, seed=seed
            ),
        },
        "limitations": list(LIMITATIONS),
    }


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
    difference = bootstrap["zero_vs_gt_20pct_30s_taker"]
    covered = bootstrap["covered_30s_taker"]
    clean_state = "yes" if artifact["clean_set_empty"] else "no"

    lines: list[str] = [
        "# Clean-wallet coverage and markout sensitivity — result",
        "",
        "> Generated by `scripts/copy_trade_clean_wallet.py` from "
        "`var/factors/copy_trade_clean_wallet.json`; every number below is "
        "read from that artifact. Historical simulation only: no order was "
        "placed, no fund moved, and nothing here says a strategy is "
        "profitable.",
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
        f"- wallets with coverage {counts['coverage_wallets']:,}; exactly zero "
        f"naked share {counts['strict_zero_wallets']:,}",
        f"- covered fills {counts['covered_fill_count']:,}; fills in the "
        f"`zero` bucket {counts['zero_bucket_fills']:,}",
        f"- panel rows with no matching tape fill key "
        f"{counts['unmatched_fill_coverage']:,} (counted as uncovered)",
        f"- clean set empty: **{clean_state}**",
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
        "## Wallet-cluster bootstrap (30 s taker)",
        "",
        f"- `zero` minus `gt_20pct`: {_fmt(difference['estimate_bp'], 2)} bp "
        f"(95% CI {_fmt(difference['ci_low_bp'], 2)} to "
        f"{_fmt(difference['ci_high_bp'], 2)}), "
        f"{difference['n_zero_fills']:,} clean fills / "
        f"{difference['n_gt_20pct_fills']:,} naked fills, "
        f"{difference['undefined_draws']:,} undefined of "
        f"{bootstrap['draws']:,} draws",
        f"- covered taker mean: {_fmt(covered['estimate_bp'], 2)} bp "
        f"(95% CI {_fmt(covered['ci_low_bp'], 2)} to "
        f"{_fmt(covered['ci_high_bp'], 2)}), {covered['n_fills']:,} fills, "
        f"{covered['undefined_draws']:,} undefined of "
        f"{bootstrap['draws']:,} draws",
        "",
        f"Method `{bootstrap['method']}`, seed {bootstrap['seed']}, "
        f"{bootstrap['draws']:,} draws; the interval covers wallet-to-wallet "
        "variation only.",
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
        f"- panel `{artifact['inputs']['panel']['path']}` sha256[:16] "
        f"`{artifact['inputs']['panel']['sha256_16']}` "
        f"({artifact['inputs']['panel']['rows']:,} rows)",
        f"- events `{artifact['inputs']['events']['path']}` sha256[:16] "
        f"`{artifact['inputs']['events']['sha256_16']}` "
        f"({artifact['inputs']['events']['rows']:,} rows)",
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


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--panel", type=Path, default=DEFAULT_PANEL)
    parser.add_argument("--events", type=Path, default=DEFAULT_EVENTS)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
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
        artifact = build_artifact(
            panel_path=args.panel,
            events_path=args.events,
            draws=args.bootstrap,
            seed=args.seed,
        )
    except MissingColumns as error:
        return _fail(str(error))
    except (OSError, ValueError) as error:
        return _fail(f"cannot build artifact: {error}")

    payload = json.dumps(artifact, sort_keys=True, indent=2) + "\n"
    _write_atomic(args.output, payload)
    _write_atomic(args.note, render_note(artifact))

    difference = artifact["bootstrap"]["zero_vs_gt_20pct_30s_taker"]
    print(
        f"{LABEL}: clean_set_empty={artifact['clean_set_empty']} "
        f"strict_zero_wallets={artifact['counts']['strict_zero_wallets']} "
        f"covered_fills={artifact['counts']['covered_fill_count']} "
        f"diff_30s_bp={difference['estimate_bp']} "
        f"ci=({difference['ci_low_bp']},{difference['ci_high_bp']})"
    )
    print(f"{LABEL}: wrote {args.output} and {args.note}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
