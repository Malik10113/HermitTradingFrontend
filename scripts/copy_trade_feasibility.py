#!/usr/bin/env python3
"""Run the frozen copy-trade feasibility study.

This is a research script, not a trading system.  It reads the current tape
(read-only), validates every data version it depends on, simulates copying two
frozen cohorts, and writes one reproducible artifact plus a markdown note.

A stale event cache, a missing settlement file, or a mismatched panel version is
a hard failure naming the dataset.  Nothing is silently re-sourced.

Usage:
    uv run python scripts/copy_trade_feasibility.py
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import config
from backend.data import versions
from backend.data.copy_trade import model
from backend.data.copy_trade.research import cache
from backend.data.factors.preregistration import preregistration_hash
from backend.data.versions import factor_data_version

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PREREGISTRATION = ROOT / "docs" / "copy_trade_feasibility_preregistration_v2_2026-12-03.json"
DEFAULT_OUTPUT = ROOT / "var" / "factors" / "copy_trade_feasibility.json"
DEFAULT_NOTE = ROOT / "docs" / "COPY_TRADE_FEASIBILITY_RESULTS_2026-12-03.md"
DEFAULT_MEMBERSHIP = ROOT / "var" / "factors" / "walkforward_consistency.json"
DEFAULT_PANEL = ROOT / "var" / "cache" / "walkforward" / "panel.parquet"
DEFAULT_EVENTS = Path(config.TRADER_TAPE_EVENTS_PATH)

ARTIFACT_SCHEMA = "copy_trade_feasibility_v1"
PREREGISTRATION_SCHEMA = "copy_trade_feasibility_preregistration_v1"


# ---------------------------------------------------------------------------
# Frozen-spec loading and data-version gates
# ---------------------------------------------------------------------------


def load_preregistration(path: Path) -> tuple[dict[str, Any], str]:
    """Load the frozen JSON and assert every value the module mirrors."""

    try:
        spec = json.loads(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise ValueError(f"cannot read preregistration {path}: {error}") from error
    if not isinstance(spec, dict):
        raise ValueError("preregistration must be a JSON object")
    if spec.get("schema") != PREREGISTRATION_SCHEMA:
        raise ValueError(
            f"preregistration schema must be {PREREGISTRATION_SCHEMA!r}, "
            f"got {spec.get('schema')!r}"
        )

    delays = spec["delays"]
    if tuple(delays["ladder_seconds"]) != (0, 30, 300, 3600):
        raise ValueError("preregistration delay ladder changed")
    if delays["search_window_seconds"] != model.SEARCH_WINDOW_SECONDS:
        raise ValueError("preregistration search window changed")
    if spec["fill_model"]["max_walk_prints"] != model.MAX_WALK_PRINTS:
        raise ValueError("preregistration max walk prints changed")

    sizing = spec["sizing"]
    frozen_sizing = {
        "paper_bankroll_usd": model.PAPER_BANKROLL_USD,
        "fixed_stake_usd": model.FIXED_STAKE_USD,
        "cap_fraction": model.CAP_FRACTION,
        "token_cap_usd": model.TOKEN_CAP_USD,
        "market_cap_usd": model.MARKET_CAP_USD,
        "total_open_cost_cap_usd": model.TOTAL_OPEN_COST_CAP_USD,
        "max_concurrent_positions": model.MAX_CONCURRENT_POSITIONS,
    }
    for key, expected in frozen_sizing.items():
        if float(sizing[key]) != float(expected):
            raise ValueError(f"preregistration sizing.{key} changed")

    if tuple(spec["cohorts"]["B"]["wallets"]) != model.COHORT_B_WALLETS:
        raise ValueError("preregistration Cohort B wallets changed")
    if spec["cohorts"]["B"]["entry_window"]["start_utc"] != model.COHORT_B_START_UTC:
        raise ValueError("preregistration Cohort B start changed")
    if spec["cohorts"]["B"]["entry_window"]["end_utc"] != model.COHORT_B_END_UTC:
        raise ValueError("preregistration Cohort B end changed")

    try:
        exits = spec["exits"]
        if exits["no_sell"] != "hold to settlement":
            raise ValueError("preregistration no-sell policy changed")
        if "missed close" not in exits["missed_close"].lower():
            raise ValueError("preregistration missed-close policy changed")
        if "missed exit" not in exits["unfillable_sell"].lower():
            raise ValueError("preregistration unfillable-sell policy changed")
        if "copy entry time" not in exits["mirror_sell"]:
            raise ValueError("preregistration mirrored-sell timing changed")
    except KeyError as error:
        raise ValueError(f"preregistration: missing field {error}") from error

    gate = spec["gate"]
    if gate["primary_delay_seconds"] != model.PRIMARY_DELAY_SECONDS:
        raise ValueError("preregistration primary delay changed")
    thresholds = spec["gate"]["thresholds"]
    frozen_thresholds = {
        "min_months": model.GATE_MIN_MONTHS,
        "min_filled_signals": model.GATE_MIN_SIGNALS,
        "max_capacity_capped_fraction": model.GATE_MAX_CAPACITY_FRACTION,
        "max_concentration": model.GATE_MAX_CONCENTRATION,
        "alpha": model.GATE_ALPHA,
    }
    for key, expected in frozen_thresholds.items():
        if float(thresholds[key]) != float(expected):
            raise ValueError(f"preregistration gate.thresholds.{key} changed")

    return spec, preregistration_hash(spec)


def _event_sidecar(event_frame: Path) -> Path:
    return event_frame.with_name(event_frame.name.replace(".parquet", ".meta.json"))


def _tape_rows(path: Path) -> int:
    import pyarrow.parquet as pq

    try:
        return int(pq.ParquetFile(path).metadata.num_rows)
    except OSError as error:
        raise ValueError(f"cannot read tape metadata {path}: {error}") from error


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return "sha256:" + digest.hexdigest()


def validate_versions(
    *,
    spec: dict[str, Any],
    event_frame: Path,
    membership_path: Path,
    panel_path: Path,
    tape_path: Path,
) -> dict[str, Any]:
    """Fail loudly on a stale cache, a foreign panel or a missing settlement."""

    expected_event = spec["data"]["event_frame_expected_data_version"]
    expected_rows = int(spec["data"]["event_frame_expected_row_count"])
    current_factor = factor_data_version()
    if current_factor != expected_event:
        raise ValueError(
            "current factor data version does not match the frozen registration: "
            f"{current_factor} vs {expected_event}; a new tape needs a new registration"
        )
    sidecar_path = _event_sidecar(event_frame)
    if not sidecar_path.exists():
        raise ValueError(f"event cache sidecar is missing: {sidecar_path}; rebuild the cache")
    sidecar = json.loads(sidecar_path.read_text(encoding="utf-8"))
    if sidecar.get("data_version") != expected_event:
        raise ValueError(
            "event cache is stale: sidecar data_version "
            f"{sidecar.get('data_version')!r} != current {expected_event!r}; "
            "rebuild var/factors/trader_tape_events.parquet before running"
        )
    tape_rows = _tape_rows(tape_path)
    if int(sidecar.get("row_count", -1)) != expected_rows:
        raise ValueError(
            f"event cache row_count {sidecar.get('row_count')!r} != frozen {expected_rows}; "
            "rebuild the event cache"
        )
    if expected_rows != 2 * tape_rows:
        raise ValueError(
            f"event cache row_count {expected_rows} != 2 x tape fills {tape_rows}"
        )

    membership = json.loads(membership_path.read_text(encoding="utf-8"))
    membership_version = membership.get("data_version")
    if membership_version != spec["data"]["membership_artifact_data_version"]:
        raise ValueError(
            "membership artifact data_version changed: "
            f"{membership_version!r} != frozen "
            f"{spec['data']['membership_artifact_data_version']!r}"
        )
    panel_versions = (
        pl.scan_parquet(panel_path).select("data_version").unique().collect()["data_version"].drop_nulls().to_list()
    )
    if panel_versions != [spec["data"]["panel_data_version"]]:
        raise ValueError(
            f"panel data_version {panel_versions!r} != frozen "
            f"{spec['data']['panel_data_version']!r}"
        )
    settlement = Path(config.SETTLEMENT_PATH)
    if not settlement.exists():
        raise ValueError(
            f"settlement dataset is missing: {settlement}; see docs/DATA_REGISTER.md"
        )

    return {
        "event_frame_data_version": expected_event,
        "event_frame_row_count": expected_rows,
        "factor_data_version": current_factor,
        "tape_rows": tape_rows,
        "panel_data_version": panel_versions[0],
        "membership_data_version": membership_version,
        "membership_panel_match": membership_version == panel_versions[0],
        "tape_vs_membership_versions_differ": current_factor != membership_version,
        "tape_path": str(tape_path),
        "settlement_path": str(settlement),
        "settlement_sha256": _file_sha256(settlement),
        "panel_path": str(panel_path),
        "membership_path": str(membership_path),
        "event_frame_path": str(event_frame),
    }


# ---------------------------------------------------------------------------
# Event loading
# ---------------------------------------------------------------------------


LOADER_VERSION = "copy_trade_load_events_v1"
CACHE_ROOT = Path(config.VAR_DIR) / "cache" / "copy_trade"

_DISABLED_CACHE_VALUES = {"0", "false", "off", "no"}


def _cache_root() -> Path:
    override = os.environ.get("HTF_COPY_TRADE_CACHE_ROOT")
    return Path(override) if override else CACHE_ROOT


def _cache_enabled() -> bool:
    value = os.environ.get("HTF_COPY_TRADE_CACHE", "")
    return value.strip().lower() not in _DISABLED_CACHE_VALUES


def _load_events_key(
    *, event_frame: Path, wallets: list[str]
) -> tuple[str, str]:
    """The cache key and the dataset version it was derived from."""

    dataset_version = versions.compute_version(
        [(event_frame, None)], builder_version=LOADER_VERSION
    )
    key = cache.cache_key(
        namespace="feasibility.load_events",
        dataset_version=dataset_version,
        schema_version=LOADER_VERSION,
        inputs={"columns": list(model.EVENT_COLUMNS), "wallets": sorted(wallets)},
    )
    return key, dataset_version


def _counts_frame(n_conditions: int, unusable_buys: int, unusable_sells: int) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "n_conditions": [int(n_conditions)],
            "unusable_buys": [int(unusable_buys)],
            "unusable_sells": [int(unusable_sells)],
        },
        schema={
            "n_conditions": pl.Int64,
            "unusable_buys": pl.Int64,
            "unusable_sells": pl.Int64,
        },
    )


def _read_cached_events(root: Path, key: str) -> tuple[pl.DataFrame, pl.DataFrame, int, int, int] | None:
    """Unpack a cache entry, treating anything unexpected as a plain miss."""

    frames = cache.read_prepared(root, key)
    if frames is None or set(frames) != {"buys", "sells", "counts"}:
        return None
    counts = frames["counts"]
    if counts.height != 1 or list(counts.columns) != [
        "n_conditions",
        "unusable_buys",
        "unusable_sells",
    ]:
        return None
    row = counts.row(0)
    return (
        frames["buys"],
        frames["sells"],
        int(row[0]),
        int(row[1]),
        int(row[2]),
    )


def _compute_events(
    *,
    event_frame: Path,
    wallets: list[str],
) -> tuple[pl.DataFrame, pl.DataFrame, int, int, int]:
    columns = list(model.EVENT_COLUMNS)
    relevant = (
        pl.scan_parquet(event_frame)
        .select(columns)
        .filter(
            (pl.col("side") == "BUY")
            | ((pl.col("side") == "SELL") & pl.col("wallet").is_in(wallets))
        )
        .collect()
    )
    raw_buys = relevant.filter(pl.col("side") == "BUY")
    raw_sells = relevant.filter(pl.col("side") == "SELL")
    if raw_buys.height == 0:
        raise ValueError("event frame has no BUY rows")
    condition_ids = sorted(
        set(raw_buys["condition_id"].to_list())
        | set(raw_sells["condition_id"].to_list())
    )
    buys = model.add_token_ids(model.prepare_events(raw_buys), condition_ids=condition_ids)
    sells = model.add_token_ids(model.prepare_events(raw_sells), condition_ids=condition_ids)
    unusable_buys = int(raw_buys.height - buys.height)
    unusable_sells = int(raw_sells.height - sells.height)
    if buys.height and (buys["condition_code"] < 0).any():
        raise ValueError("a BUY print has a condition outside the token mapping")
    if sells.height and (sells["condition_code"] < 0).any():
        raise ValueError("a copied-wallet SELL has a condition outside the token mapping")
    return buys, sells, len(condition_ids), unusable_buys, unusable_sells


def load_events(
    *,
    event_frame: Path,
    wallets: list[str],
) -> tuple[pl.DataFrame, pl.DataFrame, int, int, int]:
    """Load BUY prints and the copied wallets' SELL legs, with token ids.

    Prepared frames are memoised by data version, column set and wallet list.
    The cache is an optimisation only: any read or write failure falls back to
    the uncached computation, so it can never fail a study.
    """

    if not _cache_enabled():
        return _compute_events(event_frame=event_frame, wallets=wallets)

    root = _cache_root()
    try:
        key, dataset_version = _load_events_key(
            event_frame=event_frame, wallets=wallets
        )
    except Exception:  # noqa: BLE001 - a broken key is only a missed shortcut
        return _compute_events(event_frame=event_frame, wallets=wallets)
    try:
        cached = _read_cached_events(root, key)
    except Exception:  # noqa: BLE001 - a broken entry is only a missed shortcut
        cached = None
    if cached is not None:
        return cached

    result = _compute_events(event_frame=event_frame, wallets=wallets)
    buys, sells, n_conditions, unusable_buys, unusable_sells = result
    try:
        cache.write_prepared(
            root,
            key,
            frames={
                "buys": buys,
                "sells": sells,
                "counts": _counts_frame(n_conditions, unusable_buys, unusable_sells),
            },
            meta={
                "event_frame": str(event_frame),
                "dataset_version": dataset_version,
            },
        )
    except Exception:  # noqa: BLE001 - a failed write costs a recomputation only
        return result
    try:
        cache.prune(root)
    except Exception:  # noqa: BLE001 - pruning is best-effort
        pass
    return result


# ---------------------------------------------------------------------------
# Simulation
# ---------------------------------------------------------------------------


def run_cohort(
    *,
    cohort_id: str,
    label: str,
    hindsight: bool,
    signals: pl.DataFrame,
    prints: model.PrintIndex,
    sells: pl.DataFrame,
    wallets: list[str],
) -> dict[str, Any]:
    sells_index = model.SellIndex(
        sells.filter(pl.col("wallet").is_in(wallets)) if sells.height else sells
    )
    by_month: dict[str, int] = {}
    if signals.height:
        counts = (
            signals.group_by("decision_month")
            .len(name="signals")
            .sort("decision_month")
        )
        by_month = {
            str(row["decision_month"]): int(row["signals"])
            for row in counts.iter_rows(named=True)
        }

    runs: list[dict[str, Any]] = []
    for delay in model.DELAYS:
        prints.reset()
        trades = model.simulate_fills(
            signals, prints=prints, sells=sells_index, delay=delay
        )
        counters = (
            trades.pop()["__counters__"]
            if trades and "__counters__" in trades[-1]
            else _empty_counters()
        )
        for profile in model.PROFILES:
            rows, total_slip, total_entry = model.apply_profile(trades, profile)
            summary = model.summarise_run(
                rows,
                counters,
                delay=delay,
                profile=profile,
                total_slippage_usd=total_slip,
                total_entry_cost_usd=total_entry,
            )
            summary["aggregate"] = model.aggregate_monthly(summary["monthly"])
            summary["robustness"] = model.robustness_cuts(summary["monthly"])
            runs.append(summary)

    primary = {
        (run["delay_seconds"], run["profile"]): run
        for run in runs
        if run["delay_seconds"] == model.PRIMARY_DELAY_SECONDS
    }
    conservative = primary.get((model.PRIMARY_DELAY_SECONDS, "Conservative"))
    stress = primary.get((model.PRIMARY_DELAY_SECONDS, "Stress"))
    if conservative is None or stress is None:
        raise ValueError("primary-delay Conservative/Stress runs are missing")
    gate = model.gate_for(conservative=conservative, stress=stress)

    primary_runs = {(run["delay"], run["profile"]): run for run in runs}
    five = primary_runs[("5min", "Conservative")]
    next_bar = primary_runs[("next_bar", "Conservative")]
    drop = five["robustness"]["drop_largest_month"]
    top_wallet = five["wallet_contributions"][0] if five["wallet_contributions"] else None
    positive = [
        row
        for row in five["wallet_contributions"]
        if float(row["net_pnl_excl_fees_usd"]) > 0
    ]
    top_positive = (
        max(positive, key=lambda row: float(row["net_pnl_excl_fees_usd"]))
        if positive
        else None
    )
    net = float(five["net_pnl_excl_fees_usd"])
    fragility = {
        "net_5min_conservative_usd": net,
        "net_next_bar_conservative_usd": next_bar["net_pnl_excl_fees_usd"],
        "delay_sign_flips": (net > 0) != (float(next_bar["net_pnl_excl_fees_usd"]) > 0),
        "drop_largest_month_mean_roi": drop,
        "sign_flips_without_largest_month": net > 0 and drop is not None and float(drop) <= 0,
        "top_abs_wallet": None if top_wallet is None else top_wallet["wallet"],
        "top_abs_wallet_net_usd": None if top_wallet is None else top_wallet["net_pnl_excl_fees_usd"],
        "top_positive_wallet": None if top_positive is None else top_positive["wallet"],
        "top_positive_wallet_net_usd": (
            None if top_positive is None else top_positive["net_pnl_excl_fees_usd"]
        ),
        "top_positive_wallet_share_of_total_net": (
            None
            if top_positive is None or net <= 0
            else round(float(top_positive["net_pnl_excl_fees_usd"]) / net, 6)
        ),
    }

    return {
        "id": cohort_id,
        "label": label,
        "hindsight": hindsight,
        "signals_total": int(signals.height),
        "signals_by_decision_month": by_month,
        "runs": runs,
        "gate": gate,
        "fragility": fragility,
    }


def _empty_counters() -> dict[str, int]:
    return {
        "signals": 0,
        "filled": 0,
        "missed": 0,
        "duplicate_position": 0,
        "token_cap": 0,
        "market_cap": 0,
        "total_exposure_cap": 0,
        "cash": 0,
        "unresolved": 0,
        "capacity_capped": 0,
        "partial": 0,
        "exit_missed": 0,
        "exit_partial": 0,
        "max_positions": 0,
        "below_minimum": 0,
        "missed_close": 0,
    }


# ---------------------------------------------------------------------------
# Artifact and note
# ---------------------------------------------------------------------------


def assemble_artifact(
    *,
    spec: dict[str, Any],
    preregistration: str,
    data: dict[str, Any],
    cohorts: dict[str, Any],
    diagnostics: dict[str, Any],
) -> dict[str, Any]:
    return {
        "schema": ARTIFACT_SCHEMA,
        "preregistration": {
            "id": spec["id"],
            "path": "docs/copy_trade_feasibility_preregistration_v2_2026-12-03.json",
            "hash": f"sha256:{preregistration}",
        },
        "data": data,
        "settings": {
            "delays": [model.DELAY_LABELS[delay] for delay in model.DELAYS],
            "primary_delay": "5min",
            "search_window_seconds": model.SEARCH_WINDOW_SECONDS,
            "max_walk_prints": model.MAX_WALK_PRINTS,
            "tick": model.TICK,
            "paper_bankroll_usd": model.PAPER_BANKROLL_USD,
            "fixed_stake_usd": model.FIXED_STAKE_USD,
            "cap_fraction": model.CAP_FRACTION,
            "token_cap_usd": model.TOKEN_CAP_USD,
            "market_cap_usd": model.MARKET_CAP_USD,
            "total_open_cost_cap_usd": model.TOTAL_OPEN_COST_CAP_USD,
            "max_concurrent_positions": model.MAX_CONCURRENT_POSITIONS,
            "profiles": list(model.PROFILES),
        },
        "cohorts": cohorts,
        "diagnostics": diagnostics,
        "provenance": {
            "script": "scripts/copy_trade_feasibility.py",
            "code_version": config.code_version(),
            "python": sys.version.split()[0],
            "polars": pl.__version__,
        },
    }


def write_note(path: Path, artifact: dict[str, Any]) -> None:
    a = artifact
    lines: list[str] = []
    lines.append("# Copy-trade feasibility — consistency cohort and hindsight top five (2026-12-03)")
    lines.append("")
    lines.append(
        "> **Feasibility scoping result, not a verdict.** Nothing here is a "
        "profitability, significance, effectiveness or tradeability claim. "
        "Fees are **not available** in the tape and are never assumed zero; "
        "every net figure is `net_excl_fees`."
    )
    lines.append("")
    lines.append(f"- Canonical preregistration hash: `{a['preregistration']['hash']}`")
    lines.append(f"- Preregistration: `{a['preregistration']['path']}`")
    lines.append("- Frozen before the run; a change is a new registration with a new hash.")
    lines.append("")
    lines.append("## Data versions")
    lines.append("")
    lines.append("| Item | Version |")
    lines.append("|---|---|")
    lines.append(f"| Tape event frame | `{_short_hash(a['data']['event_frame_data_version'])}` |")
    lines.append(f"| Membership panel | `{_short_hash(a['data']['panel_data_version'])}` |")
    lines.append(f"| Membership artifact | `{_short_hash(a['data']['membership_data_version'])}` |")
    lines.append(f"| Settlement file | `{_short_hash(a['data']['settlement_sha256'])}` |")
    lines.append("")
    lines.append(
        "The membership panel and the current tape are different versions "
        f"(`membership_panel_match={a['data']['membership_panel_match']}`, "
        f"`tape_vs_membership_versions_differ={a['data']['tape_vs_membership_versions_differ']}`). "
        "Cohort A membership is taken frozen from Experiment C and is never "
        "recomputed; fills always come from the current tape. The mismatch is "
        "reported, not hidden."
    )
    lines.append("")
    lines.append(
        f"Event frame: {a['data']['event_frame_row_count']:,} rows = 2 × "
        f"{a['data']['tape_rows']:,} tape fills. Settlement: `{a['data']['settlement_path']}`."
    )
    lines.append("")
    lines.append("## Data diagnostics")
    lines.append("")
    lines.append(
        f"- Unusable BUY prints dropped: {a['diagnostics']['unusable_buy_prints']:,}"
    )
    lines.append(
        f"- Unusable copied-wallet SELL legs dropped: {a['diagnostics']['unusable_copied_wallet_sells']:,}"
    )
    lines.append(
        "- Unusable means a price outside `(0, 1)`, a zero notional, or a "
        "token outside `{YES, NO}`. A dropped fill is never a zero-price fill."
    )
    lines.append("")
    lines.append("## What was simulated")
    lines.append("")
    lines.append(
        "- **Cohort A** — the frozen Experiment C `consistency_primary` top-20 "
        "per decision month, copied only inside that month's forward window "
        "(7-day delay, Experiment C gap overrides)."
    )
    lines.append(
        "- **Cohort B** — the five fixed wallets from the prior forward-PnL "
        "clustering analysis, 2025-04-01 … 2026-09-01. **Hindsight set, not a "
        "tradeable selector.**"
    )
    lines.append(
        "- Signals are BUY fills. One copy position per `(wallet, market, "
        "token)`; later buys are skipped. A copied SELL closes the position; a "
        "sell with no copy position is a missed close, never a short."
    )
    lines.append(
        "- Delay ladder: 0 s (upper bound only), 30 s, 5 min, 1 h, next 1-minute "
        "bar open. The gate uses 5 min."
    )
    lines.append(
        f"- Copy target = min(${a['settings']['fixed_stake_usd']:,.0f}, "
        f"{a['settings']['cap_fraction']:.0%} × signal notional), reduced by "
        "remaining token/market/total caps and cash. Prints are walked up to "
        f"{a['settings']['max_walk_prints']} fills inside a 60-minute window."
    )
    lines.append(
        "- Fees: **not available** (the tape has no fee/rebate column). Book has "
        "no L2 coverage and resolves to Conservative with "
        "`reason: no_book_coverage`; every Book row carries "
        "`effective_profile=Conservative`, `fallback_reason=no_book_coverage` and "
        "`fallback_rate=1.0`."
    )
    lines.append("")
    lines.append("## Gate")
    lines.append("")
    for cohort_id in ("A", "B"):
        cohort = a["cohorts"][cohort_id]
        gate = cohort["gate"]
        lines.append(
            f"**Cohort {cohort_id} — {gate['result']}**"
            + (" (hindsight set, not a tradeable selector)" if cohort["hindsight"] else "")
        )
        lines.append("")
        lines.append("| Check | Result |")
        lines.append("|---|---|")
        for name, value in gate["checks"].items():
            lines.append(f"| {name} | {'pass' if value else 'fail'} |")
        lines.append("")
    lines.append("## Fragility and signal disposition")
    lines.append("")
    lines.append(
        "The gate is mechanical. Read it beside these cuts, not instead of them."
    )
    lines.append("")
    for cohort_id in ("A", "B"):
        cohort = a["cohorts"][cohort_id]
        run = _find_run(cohort, "5min", "Conservative")
        frag = cohort["fragility"]
        lines.append(
            f"### Cohort {cohort_id}"
            + (" — hindsight set, not a tradeable selector" if cohort["hindsight"] else "")
        )
        lines.append("")
        lines.append("| Disposition | Count |")
        lines.append("|---|---:|")
        lines.append(f"| Signals | {run['signals']:,} |")
        lines.append(f"| Filled | {run['filled_signals']:,} |")
        lines.append(f"| Missed (no print in window) | {run['missed_signals']:,} |")
        lines.append(f"| Skipped: duplicate position | {run['duplicate_position_skips']:,} |")
        lines.append(f"| Skipped: token cap | {run['token_cap_skips']:,} |")
        lines.append(f"| Skipped: market cap | {run['market_cap_skips']:,} |")
        lines.append(f"| Skipped: total exposure cap | {run['total_exposure_cap_skips']:,} |")
        lines.append(f"| Skipped: cash | {run['cash_skips']:,} |")
        lines.append(f"| Skipped: max concurrent positions | {run['max_position_skips']:,} |")
        lines.append(f"| Skipped: copy target below $0.01 | {run['below_minimum_skips']:,} |")
        lines.append(f"| Missed closes (sell in a signalled token with no position) | {run['missed_closes']:,} |")
        lines.append(f"| Unresolved / unpriced | {run['unresolved_positions']:,} |")
        lines.append(f"| Capacity-capped fills | {run['capacity_capped_signals']:,} |")
        lines.append("")
        if frag["sign_flips_without_largest_month"]:
            lines.append(
                "- Dropping the largest exit month flips the mean monthly net ROI "
                f"negative (`{_num(frag['drop_largest_month_mean_roi'])}`), so the "
                "positive headline is not robust to one month."
            )
        else:
            lines.append(
                f"- Drop-largest-month mean monthly net ROI: "
                f"`{_num(frag['drop_largest_month_mean_roi'])}`."
            )
        if frag["delay_sign_flips"]:
            lines.append(
                f"- The sign flips between the 5-minute and next-bar delays "
                f"({frag['net_5min_conservative_usd']:,.2f} vs "
                f"{frag['net_next_bar_conservative_usd']:,.2f} USD under Conservative). "
                "That is a delay-sensitivity warning, not a stable edge."
            )
        if frag["top_positive_wallet_share_of_total_net"] is not None and frag["top_positive_wallet_share_of_total_net"] > 1.0:
            lines.append(
                f"- One positive wallet (`{frag['top_positive_wallet']}`) contributes "
                f"${frag['top_positive_wallet_net_usd']:,.2f}, more than the total net; "
                "other wallets offset it. The result is carried by one wallet."
            )
        lines.append("")
    lines.append("## Headline — 5-minute delay and next bar")
    lines.append("")
    for cohort_id in ("A", "B"):
        cohort = a["cohorts"][cohort_id]
        lines.append(
            f"### Cohort {cohort_id}"
            + (" — hindsight set, not a tradeable selector" if cohort["hindsight"] else "")
        )
        lines.append("")
        lines.append(
            "| Delay | Profile | Signals | Filled | Missed | Capacity-capped | "
            "Gross $ | Slip $ | Net excl fees $ | Net ROI | Cost bps | Max DD $ |"
        )
        lines.append("|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
        for run in _ordered_runs(cohort):
            if run["delay"] not in {"5min", "next_bar", "0s"}:
                continue
            lines.append(
                "| {delay} | {profile} | {signals:,} | {filled:,} | {missed:,} | "
                "{cap} | {gross:,.2f} | {slip:,.2f} | {net:,.2f} | {roi:.4f} | {bps} | {dd:,.2f} |".format(
                    delay=run["delay"],
                    profile=run["profile"],
                    signals=run["signals"],
                    filled=run["filled_signals"],
                    missed=run["missed_signals"],
                    cap=_pct(run["capacity_capped_fraction"]),
                    gross=run["gross_pnl_usd"],
                    slip=run["slippage_cost_usd"],
                    net=run["net_pnl_excl_fees_usd"],
                    roi=run["net_roi_on_bankroll"],
                    bps=_num(run["cost_bps"]),
                    dd=abs(run["max_drawdown_usd"]),
                )
            )
        lines.append("")
    lines.append("## Delay ladder — Conservative")
    lines.append("")
    lines.append("| Cohort | Delay | Filled | Net excl fees $ | Net ROI | Capacity-capped | Mean delay move bps |")
    lines.append("|---|---|---:|---:|---:|---:|---:|")
    for cohort_id in ("A", "B"):
        cohort = a["cohorts"][cohort_id]
        for run in _ordered_runs(cohort):
            if run["profile"] != "Conservative":
                continue
            lines.append(
                "| {} | {} | {:,} | {:,.2f} | {:.4f} | {} | {} |".format(
                    cohort_id,
                    run["delay"],
                    run["filled_signals"],
                    run["net_pnl_excl_fees_usd"],
                    run["net_roi_on_bankroll"],
                    _pct(run["capacity_capped_fraction"]),
                    _num(run["mean_delay_move_bps"]),
                )
            )
    lines.append("")
    lines.append("## Monthly path — 5-minute delay")
    lines.append("")
    for cohort_id in ("A", "B"):
        cohort = a["cohorts"][cohort_id]
        for profile in ("Conservative", "Stress"):
            run = _find_run(cohort, "5min", profile)
            lines.append(
                f"### Cohort {cohort_id} — {profile}"
                + (" (hindsight)" if cohort["hindsight"] else "")
            )
            lines.append("")
            lines.append("| Month | Closed | Gross $ | Slip $ | Net excl fees $ | Net ROI |")
            lines.append("|---|---:|---:|---:|---:|---:|")
            for row in run["monthly"]:
                lines.append(
                    "| {month} | {n} | {gross:,.2f} | {slip:,.2f} | {net:,.2f} | {roi:.4f} |".format(
                        month=row["month"],
                        n=row["trades_closed"],
                        gross=row["gross_pnl_usd"],
                        slip=row["slippage_cost_usd"],
                        net=row["net_pnl_excl_fees_usd"],
                        roi=row["net_roi_on_bankroll"],
                    )
                )
            lines.append("")
        run = _find_run(cohort, "5min", "Conservative")
        agg = run["aggregate"]
        lines.append(
            f"Cohort {cohort_id} aggregate (Conservative, 5 min): "
            f"n={agg['n_months']}, mean={_num(agg['mean_diff_pp'])} pp, "
            f"sd={_num(agg['sd_diff_pp'])} pp, NW t={_num(agg['t_stat'])}, "
            f"power={_num(agg['power'])}, MDE={_num(agg['mde_pp'])} pp."
        )
        lines.append("")
    lines.append("## Robustness cuts (5 min, Conservative)")
    lines.append("")
    lines.append("| Cohort | Cut | Mean monthly net ROI |")
    lines.append("|---|---|---:|")
    for cohort_id in ("A", "B"):
        run = _find_run(a["cohorts"][cohort_id], "5min", "Conservative")
        for name, value in run["robustness"].items():
            if name == "largest_month":
                continue
            lines.append(f"| {cohort_id} | {name} | {_num(value)} |")
    lines.append("")
    lines.append("## Per-wallet contribution (5 min, Conservative, top 10 by absolute PnL)")
    lines.append("")
    lines.append("| Cohort | Wallet | Net excl fees $ | Abs share |")
    lines.append("|---|---|---:|---:|")
    for cohort_id in ("A", "B"):
        run = _find_run(a["cohorts"][cohort_id], "5min", "Conservative")
        for row in run["wallet_contributions"][:10]:
            lines.append(
                f"| {cohort_id} | `{row['wallet']}` | {row['net_pnl_excl_fees_usd']:,.2f} | "
                f"{_pct(row['abs_share'])} |"
            )
    lines.append("")
    lines.append("## What this does not say")
    lines.append("")
    lines.append(
        "- It does not say either cohort is profitable, significant, effective, "
        "working or tradeable."
    )
    lines.append(
        "- Cohort B was selected using full-period forward PnL. It is a "
        "descriptive feasibility probe, not a selector."
    )
    lines.append(
        "- The tape has no fees. Net figures exclude fees; Frictionless is only "
        "a labelled upper bound."
    )
    lines.append(
        "- Capacity is modelled from observed prints, not from a live order "
        "book. Partial exits whose remainder cannot be priced are excluded and "
        "counted."
    )
    lines.append(
        "- The tape has no bid/ask. The copy fill for both a buy and a sell is "
        "the next observed print, so sell proceeds are optimistic relative to a "
        "fill-and-kill bid walk; Conservative and Stress add only the declared "
        "slippage."
    )
    lines.append(
        "- The one-position-per-token rule is strict: a later buy in a token "
        "already seen is a duplicate skip even after the first position closes."
    )
    lines.append("")
    lines.append("## Reproduce")
    lines.append("")
    lines.append("```bash")
    lines.append("uv run python scripts/copy_trade_feasibility.py")
    lines.append("```")
    lines.append("")
    _atomic_write_text(path, "\n".join(lines))


def _ordered_runs(cohort: dict[str, Any]) -> list[dict[str, Any]]:
    order = {model.DELAY_LABELS[delay]: index for index, delay in enumerate(model.DELAYS)}
    profile_order = {name: index for index, name in enumerate(model.PROFILES)}
    return sorted(
        cohort["runs"],
        key=lambda run: (order.get(run["delay"], 99), profile_order.get(run["profile"], 99)),
    )


def _find_run(cohort: dict[str, Any], delay: str, profile: str) -> dict[str, Any]:
    for run in cohort["runs"]:
        if run["delay"] == delay and run["profile"] == profile:
            return run
    raise KeyError(f"missing run {delay}/{profile}")


def _pct(value: Any) -> str:
    if value is None:
        return "n/a"
    return f"{100.0 * float(value):.2f}%"


def _short_hash(value: str) -> str:
    text = str(value)
    if text.startswith("sha256:"):
        digest = text[7:]
        return f"{digest[:8]}…{digest[-6:]}"
    return text[:12] + "…"


def _num(value: Any) -> str:
    if value is None:
        return "n/a"
    return f"{float(value):,.4f}"


# ---------------------------------------------------------------------------
# Atomic writes
# ---------------------------------------------------------------------------


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    _atomic_write_text(
        path,
        json.dumps(payload, sort_keys=True, indent=2, allow_nan=False) + "\n",
    )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preregistration", type=Path, default=DEFAULT_PREREGISTRATION)
    parser.add_argument("--event-frame", type=Path, default=DEFAULT_EVENTS)
    parser.add_argument("--membership", type=Path, default=DEFAULT_MEMBERSHIP)
    parser.add_argument("--panel", type=Path, default=DEFAULT_PANEL)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--note", type=Path, default=DEFAULT_NOTE)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        spec, digest = load_preregistration(args.preregistration)
        data = validate_versions(
            spec=spec,
            event_frame=args.event_frame,
            membership_path=args.membership,
            panel_path=args.panel,
            tape_path=Path(config.FOOTBALL_TAPE),
        )
        membership = json.loads(args.membership.read_text(encoding="utf-8"))
        memberships = membership["memberships"]["consistency_primary"]
        windows = model.decision_windows(memberships)
        wallets = sorted(
            {wallet for group in memberships.values() for wallet in group}
            | set(model.COHORT_B_WALLETS)
        )
        buys, sells, condition_count, unusable_buys, unusable_sells = load_events(
            event_frame=args.event_frame, wallets=wallets
        )
        cohort_a = model.build_cohort_a_signals(
            buys, memberships=memberships, windows=windows
        )
        cohort_b = model.build_cohort_b_signals(buys)
        cohort_a_wallets = sorted(
            {wallet for group in memberships.values() for wallet in group}
        )
        cohort_b_wallets = list(model.COHORT_B_WALLETS)
        prints = model.PrintIndex(buys)
        cohorts = {
            "A": run_cohort(
                cohort_id="A",
                label="Experiment C consistency cohort (point-in-time)",
                hindsight=False,
                signals=cohort_a,
                prints=prints,
                sells=sells,
                wallets=cohort_a_wallets,
            ),
            "B": run_cohort(
                cohort_id="B",
                label="hindsight set, not a tradeable selector",
                hindsight=True,
                signals=cohort_b,
                prints=prints,
                sells=sells,
                wallets=cohort_b_wallets,
            ),
        }
        diagnostics = {
            "event_rows_used": int(buys.height + sells.height),
            "buy_prints": int(buys.height),
            "copied_wallet_sells": int(sells.height),
            "conditions": condition_count,
            "unusable_buy_prints": unusable_buys,
            "unusable_copied_wallet_sells": unusable_sells,
            "fees": "not available: the tape has no fee or rebate column",
            "book_coverage": "none: Book falls back to Conservative (no_book_coverage)",
            "unresolved_policy": "unresolved or partially-exited positions are excluded from PnL and counted",
            "cohorts_are_not_pooled": True,
        }
        artifact = assemble_artifact(
            spec=spec,
            preregistration=digest,
            data=data,
            cohorts=cohorts,
            diagnostics=diagnostics,
        )
        _atomic_write_json(args.output, artifact)
        write_note(args.note, artifact)
    except (ValueError, KeyError, OSError, pl.exceptions.PolarsError) as error:
        print(f"copy_trade_feasibility: {error}", file=sys.stderr)
        return 2

    print(
        "copy_trade_feasibility: "
        f"A={cohorts['A']['gate']['result']} "
        f"B={cohorts['B']['gate']['result']} "
        f"hash=sha256:{digest} "
        f"artifact={args.output}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
