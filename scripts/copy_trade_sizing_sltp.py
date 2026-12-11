#!/usr/bin/env python3
"""Point-in-time sizing plus stop-loss / take-profit copy-trade study.

Runs the frozen grid in
``docs/copy_trade_sizing_sltp_preregistration_2026-12-04.json`` over the two
copy cohorts, writes one deterministic artifact and renders a research note
from that artifact only.

Research only: no orders, no venue credentials, no profitability claim.  Fees
are unavailable in the tape and stay ``null``; ``net_pnl_excl_fees_usd`` is
never presented as net of fees.

Usage:
    uv run python scripts/copy_trade_sizing_sltp.py
    uv run python scripts/copy_trade_sizing_sltp.py --note-only
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import math
import multiprocessing
import os
import sys
from pathlib import Path
from typing import Any, Iterable, Sequence

import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import config
from backend.data.copy_trade import model, sltp
from backend.data.copy_trade.sltp_contracts import (
    FILL_MODELS,
    MIN_SELECTION_TRADES,
    PROFILES,
    SELECTION_METHODS,
    SIZING_MODES,
    STOP_BPS_GRID,
    TAKE_BPS_GRID,
    TICK,
    ExitSpec,
    Pair,
    PairMonthly,
    SizingSpec,
    load_registration,
    registration_hash,
)
from backend.data.copy_trade import selection as pair_selection

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REGISTRATION = (
    ROOT / "docs" / "copy_trade_sizing_sltp_preregistration_2026-12-04.json"
)
DEFAULT_OUTPUT = ROOT / "var" / "factors" / "copy_trade_sizing_sltp.json"
DEFAULT_NOTE = ROOT / "var" / "factors" / "copy_trade_sizing_sltp_note.md"
DEFAULT_EVENT_FRAME = Path(config.TRADER_TAPE_EVENTS_PATH)
DEFAULT_MEMBERSHIP = ROOT / "var" / "factors" / "walkforward_consistency.json"
DEFAULT_PANEL = ROOT / "var" / "cache" / "walkforward" / "panel.parquet"
DEFAULT_SETTLEMENT = Path(config.SETTLEMENT_PATH)
BASE_REGISTRATION = ROOT / "docs" / "copy_trade_feasibility_preregistration_v2_2026-12-03.json"

ARTIFACT_SCHEMA = "copy_trade_sizing_sltp_v1"
DELAYS = model.BAND_DELAYS
FULL_SAMPLE_LABEL = "in_sample_upper_bound_only"
COHORT_B_LABEL = "hindsight set, not a tradeable selector"
WORKERS = max(1, min(4, os.cpu_count() or 1))


def _load_base():
    path = ROOT / "scripts" / "copy_trade_feasibility.py"
    spec = importlib.util.spec_from_file_location("htf_copy_trade_sizing_base", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


BASE = _load_base()


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------


def load_frozen_registration(path: Path) -> tuple[dict[str, Any], str]:
    """Load the frozen JSON, reject a wrong schema, assert the frozen values."""

    spec = load_registration(path)
    if tuple(spec["delays_seconds"]) != DELAYS:
        raise ValueError("registration delay ladder changed")
    if tuple(spec["exits"]["stop_bps_grid"]) != STOP_BPS_GRID:
        raise ValueError("registration stop grid changed")
    if tuple(spec["exits"]["take_bps_grid"]) != TAKE_BPS_GRID:
        raise ValueError("registration take grid changed")
    if float(spec["exits"]["tick"]) != TICK:
        raise ValueError("registration tick changed")
    if tuple(spec["exits"]["fill_models"]) != ("trigger_limit", "first_fill_past"):
        raise ValueError("registration fill models changed")
    if spec["exits"]["priority"] != list(
        ("stop_loss", "take_profit", "wallet_sell", "settlement")
    ):
        raise ValueError("registration exit priority changed")
    if tuple(spec["sizing"]["modes"]) != SIZING_MODES:
        raise ValueError("registration sizing modes changed")
    if tuple(spec["selection"]["methods"]) != SELECTION_METHODS:
        raise ValueError("registration selection methods changed")
    if int(spec["selection"]["min_closed_trades"]) != MIN_SELECTION_TRADES:
        raise ValueError("registration minimum selection trades changed")
    if tuple(spec["profiles"]) != PROFILES:
        raise ValueError("registration profiles changed")
    if spec["band"]["primary"] is not None or spec["band"]["secondary"] is not None:
        raise ValueError("registration must not carry a price band")
    if spec["baseline"]["fill_model"] != "wallet_only":
        raise ValueError("registration baseline fill model changed")
    if int(spec["sizing"]["caps"]["max_concurrent_positions"]) != (
        sltp.MAX_CONCURRENT_POSITIONS
    ):
        raise ValueError("registration concurrent-position cap changed")
    if float(spec["sizing"]["bankroll"]["base_usd"]) != sltp.BASE_BANKROLL_USD:
        raise ValueError("registration bankroll changed")
    return spec, registration_hash(spec)


def sizing_specs(spec: dict[str, Any]) -> dict[str, SizingSpec]:
    sizing = spec["sizing"]
    caps = sizing["caps"]
    common = {
        "fixed_stake_usd": float(sizing["fixed_stake_usd"]),
        "fraction": float(sizing["fraction"]),
        "risk_fraction": float(sizing["risk_fraction"]),
        "max_position_fraction": float(caps["max_position_fraction"]),
        "signal_notional_fraction": float(caps["signal_notional_fraction"]),
    }
    return {
        mode: SizingSpec(mode=mode, **common) for mode in SIZING_MODES
    }


def exit_configs() -> list[ExitSpec]:
    configs = [ExitSpec(stop_bps=None, take_bps=None, fill_model="wallet_only")]
    for fill_model in ("trigger_limit", "first_fill_past"):
        for stop in STOP_BPS_GRID:
            for take in TAKE_BPS_GRID:
                configs.append(
                    ExitSpec(stop_bps=stop, take_bps=take, fill_model=fill_model)
                )
    return configs


# ---------------------------------------------------------------------------
# Cohort loading
# ---------------------------------------------------------------------------


class _Cohort:
    """Everything one cohort's configs share; forked into the workers."""

    def __init__(
        self,
        *,
        cohort_id: str,
        label: str,
        hindsight: bool,
        signals: pl.DataFrame,
        buys: pl.DataFrame,
        sells: pl.DataFrame,
        wallets: Sequence[str],
    ):
        self.cohort_id = cohort_id
        self.label = label
        self.hindsight = hindsight
        self.signals = signals
        self.wallets = list(wallets)
        self.signal_frame = sltp.build_signal_frame(signals)
        self.prints = model.PrintIndex(buys)
        self.paths = sltp.PricePathIndex(self.prints)
        self.sells = model.SellIndex(sells)

    def by_month(self) -> dict[str, int]:
        if self.signals.height == 0:
            return {}
        counts = (
            self.signals.group_by("decision_month")
            .len(name="signals")
            .sort("decision_month")
        )
        return {
            str(row["decision_month"]): int(row["signals"])
            for row in counts.iter_rows(named=True)
        }


def load_cohorts(
    *,
    event_frame: Path,
    membership_path: Path,
) -> tuple[dict[str, _Cohort], dict[str, Any]]:
    membership = json.loads(membership_path.read_text(encoding="utf-8"))
    memberships = membership["memberships"]["consistency_primary"]
    windows = model.decision_windows(memberships)
    wallets = sorted(
        {wallet for group in memberships.values() for wallet in group}
        | set(model.COHORT_B_WALLETS)
    )
    buys, sells, _conditions, _unusable_buys, _unusable_sells = BASE.load_events(
        event_frame=event_frame, wallets=wallets
    )
    cohort_a = model.build_cohort_a_signals(
        buys, memberships=memberships, windows=windows
    )
    cohort_b = model.build_cohort_b_signals(buys)
    cohort_a_wallets = sorted(
        {wallet for group in memberships.values() for wallet in group}
    )
    cohort_b_wallets = list(model.COHORT_B_WALLETS)

    cohorts: dict[str, _Cohort] = {}
    for cohort_id, signals, cohort_wallets, label, hindsight in (
        (
            "A",
            cohort_a,
            cohort_a_wallets,
            "Experiment C consistency cohort (point-in-time)",
            False,
        ),
        ("B", cohort_b, cohort_b_wallets, COHORT_B_LABEL, True),
    ):
        token_ids = sorted(set(int(value) for value in signals["token_id"].to_list()))
        buys_subset = buys.filter(pl.col("token_id").is_in(token_ids))
        sells_subset = sells.filter(
            pl.col("wallet").is_in(cohort_wallets)
            & pl.col("token_id").is_in(token_ids)
        )
        cohorts[cohort_id] = _Cohort(
            cohort_id=cohort_id,
            label=label,
            hindsight=hindsight,
            signals=signals,
            buys=buys_subset,
            sells=sells_subset,
            wallets=cohort_wallets,
        )
    return cohorts, {
        "event_rows_used": int(buys.height + sells.height),
        "buy_prints": int(buys.height),
        "copied_wallet_sells": int(sells.height),
        "cohort_a_tokens": len(cohorts["A"].paths.token_ids()),
        "cohort_b_tokens": len(cohorts["B"].paths.token_ids()),
    }


# ---------------------------------------------------------------------------
# Worker plumbing
# ---------------------------------------------------------------------------

_WORKER: dict[str, Any] = {}


def _worker_run(task: tuple[Any, ...]) -> tuple[tuple[Any, ...], dict[str, Any]]:
    cohort = _WORKER["cohort"]
    sizing_specs_map = _WORKER["sizing"]
    delay, mode, stop, take, fill_model, collect_wallet = task
    cohort.prints.reset()
    result = sltp.simulate(
        signals=cohort.signal_frame,
        prints=cohort.prints,
        sells=cohort.sells,
        price_paths=cohort.paths,
        sizing=sizing_specs_map[mode],
        exit_spec=ExitSpec(
            stop_bps=stop, take_bps=take, fill_model=fill_model
        ),
        delay_s=delay,
        collect_wallet=collect_wallet,
    )
    return task, result


def _run_tasks(
    cohort: _Cohort,
    tasks: Sequence[tuple[Any, ...]],
    sizing: dict[str, SizingSpec],
) -> list[dict[str, Any]]:
    """Run tasks in forked workers; results come back in task order."""

    if not tasks:
        return []
    _WORKER["cohort"] = cohort
    _WORKER["sizing"] = sizing
    total = len(tasks)
    done = 0
    results: list[dict[str, Any]] = []
    if WORKERS <= 1:
        for task in tasks:
            _task, result = _worker_run(task)
            results.append(result)
            done += 1
            if done % 50 == 0 or done == total:
                print(
                    f"  {cohort.cohort_id}: {done}/{total} configs",
                    file=sys.stderr,
                    flush=True,
                )
        return results
    context = multiprocessing.get_context("fork")
    with context.Pool(processes=min(WORKERS, total)) as pool:
        for _task, result in pool.imap(_worker_run, tasks, chunksize=2):
            results.append(result)
            done += 1
            if done % 50 == 0 or done == total:
                print(
                    f"  {cohort.cohort_id}: {done}/{total} configs",
                    file=sys.stderr,
                    flush=True,
                )
    return results


# ---------------------------------------------------------------------------
# Aggregation helpers
# ---------------------------------------------------------------------------


def _key(delay: int, mode: str, stop: int | None, take: int | None, fill: str):
    return (delay, mode, stop, take, fill)


def _pair_block(result: dict[str, Any]) -> dict[str, Any]:
    return {
        "profiles": {
            profile: result["profiles"][profile]["totals"] for profile in PROFILES
        },
        "monthly": {
            profile: result["profiles"][profile]["monthly"] for profile in PROFILES
        },
        "counters": result["counters"],
    }


def _month_lookup(block: dict[str, Any]) -> dict[str, dict[str, dict[str, Any]]]:
    lookup: dict[str, dict[str, dict[str, Any]]] = {}
    for profile in PROFILES:
        lookup[profile] = {
            str(row["month"]): row for row in block["monthly"][profile]
        }
    return lookup


def _pair_label(stop: int | None, take: int | None) -> str:
    if stop is None and take is None:
        return "none"
    return f"{stop}/{take}"


def _select_for_group(
    *,
    pair_blocks: dict[tuple[int, int], dict[str, Any]],
    baseline: dict[str, Any],
    method: str,
) -> dict[str, Any]:
    """Select a pair per month from prior months, then stitch the chosen rows.

    The wallet-only baseline is a candidate under ``Pair(None, None)``: the
    frozen tie-break ends with ``no_sltp`` and ``full_sample`` must be an upper
    bound over every available policy, baseline included.
    """

    baseline_rows = list(baseline["monthly"]["conservative"])
    months = sorted(
        {
            str(row["month"])
            for block in pair_blocks.values()
            for row in block["monthly"]["conservative"]
        }
        | {str(row["month"]) for row in baseline_rows}
    )
    results = [
        PairMonthly(
            pair=Pair(stop_bps=stop, take_bps=take),
            month=str(row["month"]),
            net_usd=float(row["net_pnl_excl_fees_usd"]),
            closed_trades=int(row["trades_closed"]),
        )
        for (stop, take), block in pair_blocks.items()
        for row in block["monthly"]["conservative"]
    ]
    results.extend(
        PairMonthly(
            pair=Pair(stop_bps=None, take_bps=None),
            month=str(row["month"]),
            net_usd=float(row["net_pnl_excl_fees_usd"]),
            closed_trades=int(row["trades_closed"]),
        )
        for row in baseline_rows
    )
    chosen = pair_selection.select_pairs(
        months=months,
        results=results,
        method=method,
        min_closed_trades=MIN_SELECTION_TRADES,
    )
    baseline_index = _month_lookup(baseline)
    pair_index = {key: _month_lookup(block) for key, block in pair_blocks.items()}

    stitched: dict[str, list[dict[str, Any]]] = {profile: [] for profile in PROFILES}
    path: list[dict[str, Any]] = []
    counts: dict[str, int] = {}
    for month in months:
        pair = chosen.get(month)
        counts[_pair_label(pair.stop_bps if pair else None,
                           pair.take_bps if pair else None)] = (
            counts.get(_pair_label(pair.stop_bps if pair else None,
                                   pair.take_bps if pair else None), 0) + 1
        )
        source = (
            pair_index.get((pair.stop_bps, pair.take_bps))
            if pair is not None
            else baseline_index
        )
        path.append(
            {
                "month": month,
                "pair": None
                if pair is None
                else {
                    "stop_bps": pair.stop_bps,
                    "take_bps": pair.take_bps,
                },
            }
        )
        if source is None:
            continue
        for profile in PROFILES:
            row = source[profile].get(month)
            if row is not None:
                stitched[profile].append(row)

    totals = {
        profile: _summarise_months(stitched[profile], profile=profile)
        for profile in PROFILES
    }
    return {
        "method": method,
        "label": FULL_SAMPLE_LABEL if method == "full_sample" else None,
        "months": path,
        "pair_counts": dict(sorted(counts.items())),
        "totals": totals,
        "monthly": stitched,
    }


def _summarise_months(rows: Sequence[dict[str, Any]], *, profile: str) -> dict[str, Any]:
    net = math.fsum(float(row["net_pnl_excl_fees_usd"]) for row in rows)
    gross = math.fsum(float(row["gross_pnl_usd"]) for row in rows)
    slip = math.fsum(float(row["slippage_cost_usd"]) for row in rows)
    entry = math.fsum(float(row["entry_cost_usd"]) for row in rows)
    trades = sum(int(row["trades_closed"]) for row in rows)
    exit_kinds = {
        "wallet_sell": 0,
        "stop_loss": 0,
        "take_profit": 0,
        "settlement": 0,
        "unresolved": 0,
    }
    for row in rows:
        for kind, count in row["exit_kinds"].items():
            exit_kinds[kind] = exit_kinds.get(kind, 0) + int(count)
    position = _trade_weighted_mean(
        (row["trades_closed"], row["position_usd_avg"]) for row in rows
    )
    holding = _trade_weighted_mean(
        (row["trades_closed"], row["holding_seconds_avg"]) for row in rows
    )
    drawdown = _monthly_drawdown([float(row["net_pnl_excl_fees_usd"]) for row in rows])
    return {
        "profile": profile,
        "trades_closed": trades,
        "gross_pnl_usd": _round(gross),
        "slippage_cost_usd": _round(slip),
        "fees_usd": None,
        "net_pnl_excl_fees_usd": _round(net),
        "net_roi_on_bankroll": _round(net / sltp.BASE_BANKROLL_USD),
        "entry_cost_usd": _round(entry),
        "cost_bps": None if entry <= 0 else _round(10_000.0 * slip / entry),
        "turnover_x": _round(entry / sltp.BASE_BANKROLL_USD),
        "position_usd_avg": _round(position),
        "holding_seconds_avg": _round(holding),
        "exit_kinds": exit_kinds,
        "max_drawdown_usd": drawdown,
        "max_drawdown_pct_bankroll": _round(drawdown / sltp.BASE_BANKROLL_USD),
    }


def _trade_weighted_mean(pairs: Iterable[tuple[Any, Any]]) -> float | None:
    """Mean of monthly per-trade averages, weighted by each month's trades_closed.

    Months with no closed trades, a missing average (None) or a NaN average are
    excluded; if none remain the result is None (never 0).
    """
    eligible = []
    for count, avg in pairs:
        if avg is None or int(count) <= 0:
            continue
        value = float(avg)
        if math.isnan(value):
            continue
        eligible.append((int(count), value))
    total = sum(count for count, _ in eligible)
    if total == 0:
        return None
    return math.fsum(count * avg for count, avg in eligible) / total


def _monthly_drawdown(values: Sequence[float]) -> float:
    cumulative = 0.0
    peak = 0.0
    worst = 0.0
    for value in values:
        cumulative += float(value)
        peak = max(peak, cumulative)
        worst = min(worst, cumulative - peak)
    return _round(worst) or 0.0


def _wallet_contributions(
    *,
    months: Sequence[dict[str, Any]],
    wallet_blocks: dict[tuple[int, int], dict[str, Any]],
    baseline_wallet: dict[str, Any] | None,
    profile: str,
) -> dict[str, Any]:
    wallets: dict[str, float] = {}
    month_totals: dict[str, float] = {}
    for entry in months:
        month = str(entry["month"])
        pair = entry["pair"]
        key = None if pair is None else (pair["stop_bps"], pair["take_bps"])
        block = baseline_wallet if key is None else wallet_blocks.get(key)
        if block is None:
            continue
        block_months = ((block.get(profile) or {}).get("wallet_month")) or {}
        for wallet, cells in block_months.items():
            cell = cells.get(month)
            if cell is None:
                continue
            net = float(cell["net_usd"])
            wallets[wallet] = wallets.get(wallet, 0.0) + abs(net)
            month_totals[month] = month_totals.get(month, 0.0) + abs(net)
    total = math.fsum(wallets.values())
    month_total = math.fsum(month_totals.values())
    return {
        "wallets": len(wallets),
        "top_wallet_abs_share": None
        if total <= 0
        else _round(max(wallets.values()) / total),
        "top_month_abs_share": None
        if month_total <= 0
        else _round(max(month_totals.values()) / month_total),
        "wallet_net_usd": [
            {"wallet": wallet, "abs_pnl_usd": _round(value)}
            for wallet, value in sorted(
                wallets.items(), key=lambda item: (-item[1], item[0])
            )[:10]
        ],
    }


def _round(value: float | None) -> float | None:
    if value is None:
        return None
    number = float(value)
    if not math.isfinite(number):
        return None
    rounded = round(number, 6)
    return 0.0 if rounded == 0 else rounded


# ---------------------------------------------------------------------------
# Cohort runner
# ---------------------------------------------------------------------------


def run_cohort(
    cohort: _Cohort,
    *,
    spec: dict[str, Any],
    sizing: dict[str, SizingSpec],
) -> tuple[dict[str, Any], dict[str, Any]]:
    configs = exit_configs()
    tasks: list[tuple[Any, ...]] = []
    for delay in DELAYS:
        for mode in SIZING_MODES:
            for exit_spec in configs:
                tasks.append(
                    (
                        delay,
                        mode,
                        exit_spec.stop_bps,
                        exit_spec.take_bps,
                        exit_spec.fill_model,
                        False,
                    )
                )
    print(
        f"{cohort.cohort_id}: {len(tasks)} configurations, {sltp.MAX_CONCURRENT_POSITIONS}"
        f" position cap, {len(cohort.wallets)} wallets",
        file=sys.stderr,
        flush=True,
    )
    results = _run_tasks(cohort, tasks, sizing)
    index = {
        _key(*task[:5]): result for task, result in zip(tasks, results)
    }

    diagnostics: dict[str, Any] = {}
    delays_block: list[dict[str, Any]] = []
    for delay in DELAYS:
        sizing_blocks: list[dict[str, Any]] = []
        for mode in SIZING_MODES:
            baseline_result = index[_key(delay, mode, None, None, "wallet_only")]
            baseline = dict(_pair_block(baseline_result))
            baseline["stop_bps"] = None
            baseline["take_bps"] = None
            baseline["fill_model"] = "wallet_only"
            fill_blocks: list[dict[str, Any]] = []
            for fill_model in ("trigger_limit", "first_fill_past"):
                pair_blocks: dict[tuple[int, int], dict[str, Any]] = {}
                pairs_out: list[dict[str, Any]] = []
                for stop in STOP_BPS_GRID:
                    for take in TAKE_BPS_GRID:
                        result = index[_key(delay, mode, stop, take, fill_model)]
                        block = _pair_block(result)
                        block["stop_bps"] = stop
                        block["take_bps"] = take
                        pair_blocks[(stop, take)] = block
                        pairs_out.append(block)
                        diagnostics[
                            f"{cohort.cohort_id}|{delay}s|{mode}|{fill_model}"
                            f"|{stop}|{take}"
                        ] = result["counters"]
                selections = [
                    _select_for_group(
                        pair_blocks=pair_blocks,
                        baseline=baseline,
                        method=method,
                    )
                    for method in SELECTION_METHODS
                ]
                fill_blocks.append(
                    {
                        "fill_model": fill_model,
                        "pairs": pairs_out,
                        "selection": selections,
                    }
                )
            diagnostics[f"{cohort.cohort_id}|{delay}s|{mode}|wallet_only"] = (
                baseline_result["counters"]
            )
            sizing_blocks.append(
                {
                    "mode": mode,
                    "baseline": baseline,
                    "fill_models": fill_blocks,
                }
            )
        delays_block.append(
            {
                "delay": model.BAND_DELAY_LABELS[delay],
                "delay_seconds": delay,
                "sizing": sizing_blocks,
            }
        )

    return (
        {
            "id": cohort.cohort_id,
            "label": cohort.label,
            "hindsight": cohort.hindsight,
            "signals_total": int(cohort.signals.height),
            "signals_by_decision_month": cohort.by_month(),
            "delays": delays_block,
        },
        diagnostics,
    )


def attach_wallet_contributions(
    cohort: _Cohort,
    cohort_block: dict[str, Any],
    *,
    sizing: dict[str, SizingSpec],
) -> None:
    """Re-run the union of selected pairs with ``collect_wallet=True``."""

    tasks: list[tuple[Any, ...]] = []
    requested: set[tuple[Any, ...]] = set()
    for delay_block in cohort_block["delays"]:
        delay = int(delay_block["delay_seconds"])
        for sizing_block in delay_block["sizing"]:
            mode = str(sizing_block["mode"])
            for fill_block in sizing_block["fill_models"]:
                fill_model = str(fill_block["fill_model"])
                keys: set[tuple[int | None, int | None]] = set()
                for selection in fill_block["selection"]:
                    for entry in selection["months"]:
                        pair = entry["pair"]
                        keys.add(
                            (None, None)
                            if pair is None
                            else (pair["stop_bps"], pair["take_bps"])
                        )
                for stop, take in sorted(
                    keys,
                    key=lambda item: (
                        -1 if item[0] is None else item[0],
                        -1 if item[1] is None else item[1],
                    ),
                ):
                    if stop is None or take is None:
                        # The fallback is the no-SL/TP path, identical to the
                        # wallet-only baseline whatever the fill model.
                        task = (delay, mode, None, None, "wallet_only", True)
                    else:
                        task = (delay, mode, stop, take, fill_model, True)
                    if task not in requested:
                        requested.add(task)
                        tasks.append(task)
    results = _run_tasks(cohort, tasks, sizing)
    wallet_index: dict[tuple[Any, ...], dict[str, Any]] = {
        task[:5]: result for task, result in zip(tasks, results)
    }

    for delay_block in cohort_block["delays"]:
        delay = int(delay_block["delay_seconds"])
        for sizing_block in delay_block["sizing"]:
            mode = str(sizing_block["mode"])
            for fill_block in sizing_block["fill_models"]:
                fill_model = str(fill_block["fill_model"])
                baseline_wallet = (
                    wallet_index[_key(delay, mode, None, None, "wallet_only")][
                        "profiles"
                    ]
                    if _key(delay, mode, None, None, "wallet_only") in wallet_index
                    else None
                )
                wallet_blocks: dict[tuple[int, int], dict[str, Any]] = {}
                for stop in STOP_BPS_GRID:
                    for take in TAKE_BPS_GRID:
                        key = _key(delay, mode, stop, take, fill_model)
                        if key in wallet_index:
                            wallet_blocks[(stop, take)] = wallet_index[key][
                                "profiles"
                            ]
                for selection in fill_block["selection"]:
                    selection["wallet"] = {
                        profile: _wallet_contributions(
                            months=selection["months"],
                            wallet_blocks=wallet_blocks,
                            baseline_wallet=baseline_wallet,
                            profile=profile,
                        )
                        for profile in PROFILES
                    }


# ---------------------------------------------------------------------------
# Artifact
# ---------------------------------------------------------------------------


def assemble_artifact(
    *,
    spec: dict[str, Any],
    digest: str,
    data: dict[str, Any],
    settings: dict[str, Any],
    cohorts: dict[str, Any],
    diagnostics: dict[str, Any],
) -> dict[str, Any]:
    return {
        "schema": ARTIFACT_SCHEMA,
        "preregistration": {
            "id": spec.get("id", "copy-trade-sizing-sltp-2026-12-04"),
            "path": "docs/copy_trade_sizing_sltp_preregistration_2026-12-04.json",
            "hash": f"sha256:{digest}",
        },
        "data": data,
        "settings": settings,
        "cohorts": cohorts,
        "diagnostics": diagnostics,
        "provenance": {
            "script": "scripts/copy_trade_sizing_sltp.py",
            "code_version": config.code_version(),
            "python": sys.version.split()[0],
            "polars": pl.__version__,
        },
    }


def build_settings(spec: dict[str, Any]) -> dict[str, Any]:
    sizing = spec["sizing"]
    caps = sizing["caps"]
    return {
        "delays": [model.BAND_DELAY_LABELS[delay] for delay in DELAYS],
        "delay_seconds": list(DELAYS),
        "upper_bound_delay_seconds": int(spec["headline"]["upper_bound_seconds"]),
        "conservative_reference_delay_seconds": int(
            spec["headline"]["conservative_reference_seconds"]
        ),
        "stop_bps_grid": list(STOP_BPS_GRID),
        "take_bps_grid": list(TAKE_BPS_GRID),
        "fill_models": list(FILL_MODELS),
        "baseline_fill_model": "wallet_only",
        "priority": "stop_then_take_then_wallet_then_settlement",
        "tick": TICK,
        "max_walk_prints": model.MAX_WALK_PRINTS,
        "search_window_seconds": model.SEARCH_WINDOW_SECONDS,
        "sizing_modes": list(SIZING_MODES),
        "fixed_stake_usd": float(sizing["fixed_stake_usd"]),
        "fraction": float(sizing["fraction"]),
        "risk_fraction": float(sizing["risk_fraction"]),
        "max_position_fraction": float(caps["max_position_fraction"]),
        "signal_notional_fraction": float(caps["signal_notional_fraction"]),
        "token_cap_usd": float(caps["token_usd"]),
        "market_cap_usd": float(caps["market_usd"]),
        "total_open_cost_cap_usd": float(caps["total_open_cost_usd"]),
        "max_concurrent_positions": int(caps["max_concurrent_positions"]),
        "cash_floor_usd": float(caps["cash_floor_usd"]),
        "paper_bankroll_usd": sltp.BASE_BANKROLL_USD,
        "bankroll_basis": "closed_trade_realized_net_pnl_only",
        "selection_methods": list(SELECTION_METHODS),
        "selection_metric": "conservative_net_usd",
        "min_selection_trades": MIN_SELECTION_TRADES,
        "selection_profile": "conservative",
        "full_sample_label": FULL_SAMPLE_LABEL,
        "profiles": list(PROFILES),
        "band": None,
    }


# ---------------------------------------------------------------------------
# Note
# ---------------------------------------------------------------------------


def render_note(artifact: dict[str, Any], *, artifact_bytes: int | None = None) -> str:
    """Render the research note from the artifact only (no clock, no data).

    ``artifact_bytes`` is the on-disk size of ``var/factors/
    copy_trade_sizing_sltp.json``; the caller passes it so ``--note-only``
    reproduces the committed note byte for byte.  When omitted, the size line is
    left out (unit tests render without a file).
    """

    a = artifact
    settings = a.get("settings") or {}
    cohorts = a.get("cohorts") or {}
    lines: list[str] = []
    lines.append("# Copy-trade sizing + stop/take study (2026-12-04)")
    lines.append("")
    lines.append(
        "> **Research comparison, not a verdict.** Not a profitability, "
        "significance, effectiveness or tradeability claim. Fees are "
        "**not available** in the tape and are never assumed zero; every net "
        "figure is `net_pnl_excl_fees_usd`. Cohort B is a "
        f"**{COHORT_B_LABEL}**. `full_sample` is labelled "
        f"`{FULL_SAMPLE_LABEL}` and is never the headline."
    )
    lines.append("")
    preregistration = a.get("preregistration") or {}
    lines.append(
        f"- Canonical preregistration: `{preregistration.get('path', 'n/a')}` "
        f"({preregistration.get('hash', 'n/a')})"
    )
    if artifact_bytes is not None:
        lines.append(
            f"- Artifact: `{DEFAULT_OUTPUT.relative_to(ROOT).as_posix()}` "
            f"({int(artifact_bytes):,} bytes, generated and not committed)."
        )
    lines.append(
        "- Unresolved exits are counted separately in the artifact's "
        "`counters` and excluded from net, never zeroed."
    )
    lines.append(
        "- Price band: none. This study isolates the exit policy from the "
        "price-band study."
    )
    lines.append("")
    lines.append("## Design")
    lines.append("")
    lines.append(
        "- Delays: "
        + ", ".join(f"`{label}`" for label in settings.get("delays", []))
        + ". "
        f"`{settings.get('upper_bound_delay_seconds', 0)} s` is the upper bound "
        "(it still pays the next observed print, not the copied wallet's own "
        f"price); `{settings.get('conservative_reference_delay_seconds', 30)} s` "
        "is the conservative reference."
    )
    lines.append(
        "- Sizing: "
        + ", ".join(f"`{mode}`" for mode in settings.get("sizing_modes", []))
        + f". Fixed stake ${settings.get('fixed_stake_usd', 0):,.0f}; fixed "
        f"fraction {100.0 * float(settings.get('fraction', 0)):.2f}% of bankroll; "
        f"risk-to-stop {100.0 * float(settings.get('risk_fraction', 0)):.2f}% of "
        "bankroll between the signal price and the stop."
    )
    lines.append(
        "- Bankroll: "
        f"${settings.get('paper_bankroll_usd', 0):,.0f} plus realised net PnL "
        "of **closed** trades only; open positions are never marked."
    )
    lines.append(
        "- Caps: max position "
        f"{100.0 * float(settings.get('max_position_fraction', 0)):.1f}% of "
        "bankroll, signal notional "
        f"{100.0 * float(settings.get('signal_notional_fraction', 0)):.1f}% of "
        f"the copied fill, token ${settings.get('token_cap_usd', 0):,.0f}, "
        f"market ${settings.get('market_cap_usd', 0):,.0f}, total open cost "
        f"${settings.get('total_open_cost_cap_usd', 0):,.0f}, "
        f"{settings.get('max_concurrent_positions', 0)} concurrent positions. "
        "One position per `(wallet, token)`; no pyramiding."
    )
    lines.append(
        "- Stop/take grid: stop "
        + ", ".join(f"{bps / 100:.1f}%" for bps in settings.get("stop_bps_grid", []))
        + "; take "
        + ", ".join(f"{bps / 100:.1f}%" for bps in settings.get("take_bps_grid", []))
        + f". Tick `{settings.get('tick', 0.001)}`; levels fixed at the realised "
        "entry VWAP; no trailing stop and no partial take."
    )
    lines.append(
        "- Exit priority: stop, then take, then the copied wallet's sell, then "
        "settlement. On the same print the stop wins; a wallet sell before the "
        "copy's entry is not an exit."
    )
    lines.append(
        "- Fill models: `trigger_limit` rests at the level (a gapped better "
        "print is not claimed; a stop that gaps through is `limit_unfilled` and "
        "holds to settlement) and `first_fill_past` fills at the first print "
        "past the level (worse than a stop, better than a take)."
    )
    lines.append(
        "- Selection uses the Conservative monthly net of the 20 pairs plus the "
        "wallet-only no-SL/TP baseline (a candidate under `none`), with at "
        f"least {settings.get('min_selection_trades', 10)} closed trades. "
        "`rolling_1m` uses only the prior month, `expanding` only prior months; "
        "`full_sample` is the in-sample upper bound. The fallback is the "
        "wallet-only path."
    )
    lines.append("")

    for cohort_id in ("A", "B"):
        cohort = cohorts.get(cohort_id)
        if not cohort:
            continue
        suffix = f" — {COHORT_B_LABEL}" if cohort.get("hindsight") else ""
        lines.append(f"## Cohort {cohort_id}{suffix}")
        lines.append("")
        lines.append(f"- {cohort.get('label', '')}")
        lines.append(
            f"- Signals: {cohort.get('signals_total', 0):,} across "
            f"{len(cohort.get('signals_by_decision_month', {}))} decision months."
        )
        lines.append("")
        delays = cohort.get("delays") or []
        if not delays:
            lines.append("_No configurations recorded._")
            lines.append("")
            continue
        for sizing_block in delays[0]["sizing"]:
            mode = sizing_block["mode"]
            lines.append(f"### Sizing `{mode}`")
            lines.append("")
            for fill_model, table in _fill_tables(delays, mode):
                lines.append(f"**{fill_model}** — Conservative net excl fees (USD)")
                lines.append("")
                lines.append(table)
                lines.append("")
                if mode == "risk_to_stop" and fill_model == "wallet_only":
                    lines.append(
                        "Wallet-only `risk_to_stop` has no stop, so no position "
                        "is sized; `invalid_risk` signals by delay: "
                        + ", ".join(
                            "{}: {:,}".format(
                                block["delay"],
                                int(
                                    _sizing_block(block, mode)["baseline"][
                                        "counters"
                                    ].get("invalid_risk", 0)
                                ),
                            )
                            for block in delays
                        )
                        + "."
                    )
                    lines.append("")
        reference = _reference_delay_block(delays)
        lines.append("### Selection at the conservative reference (30 s)")
        lines.append("")
        selection_sizing = [] if reference is None else reference["sizing"]
        for sizing_block in selection_sizing:
            mode = sizing_block["mode"]
            for fill_block in sizing_block["fill_models"]:
                fill_model = fill_block["fill_model"]
                lines.append(f"**{mode} / {fill_model}**")
                lines.append("")
                lines.append(
                    "| Method | Pair counts | Net excl fees | Closed | Max DD | Label |"
                )
                lines.append("|---|---|---:|---:|---:|---|")
                for selection in fill_block["selection"]:
                    totals = selection["totals"]["conservative"]
                    counts = ", ".join(
                        f"{label}:{count}"
                        for label, count in selection["pair_counts"].items()
                    ) or "none"
                    lines.append(
                        "| {} | {} | {:,.2f} | {:,} | {:,.2f} | {} |".format(
                            selection["method"],
                            counts,
                            totals.get("net_pnl_excl_fees_usd") or 0.0,
                            totals.get("trades_closed") or 0,
                            abs(totals.get("max_drawdown_usd") or 0.0),
                            selection.get("label") or "",
                        )
                    )
                lines.append("")
        lines.append("### Monthly path — 30 s, rolling 1m, Conservative")
        lines.append("")
        if reference is None:
            lines.append("_No 30 s block recorded._")
            lines.append("")
        else:
            for sizing_block in reference["sizing"]:
                for fill_block in sizing_block["fill_models"]:
                    selection = _find_selection(fill_block, "rolling_1m")
                    if selection is None:
                        continue
                    lines.append(
                        f"**{sizing_block['mode']} / {fill_block['fill_model']}**"
                    )
                    lines.append("")
                    lines.append("| Month | Pair | Closed | Net excl fees |")
                    lines.append("|---|---|---:|---:|")
                    by_month = {
                        row["month"]: row for row in selection["monthly"]["conservative"]
                    }
                    for entry in selection["months"]:
                        row = by_month.get(entry["month"])
                        pair = entry["pair"]
                        label = (
                            "none"
                            if pair is None
                            else f"{pair['stop_bps']}/{pair['take_bps']}"
                        )
                        if row is None:
                            lines.append(
                                f"| {entry['month']} | {label} | — | — |"
                            )
                        else:
                            lines.append(
                                "| {} | {} | {:,} | {:,.2f} |".format(
                                    entry["month"],
                                    label,
                                    row["trades_closed"],
                                    row["net_pnl_excl_fees_usd"],
                                )
                            )
                    lines.append("")
            lines.append("### Concentration — 30 s, rolling 1m")
            lines.append("")
            lines.append("| Sizing | Fill model | Profile | Top wallet | Top month |")
            lines.append("|---|---|---|---:|---:|")
            for sizing_block in reference["sizing"]:
                for fill_block in sizing_block["fill_models"]:
                    selection = _find_selection(fill_block, "rolling_1m")
                    if selection is None or "wallet" not in selection:
                        continue
                    for profile in PROFILES:
                        wallet = selection["wallet"].get(profile) or {}
                        lines.append(
                            "| {} | {} | {} | {} | {} |".format(
                                sizing_block["mode"],
                                fill_block["fill_model"],
                                profile,
                                _pct(wallet.get("top_wallet_abs_share")),
                                _pct(wallet.get("top_month_abs_share")),
                            )
                        )
            lines.append("")
    lines.append("## What this does not say")
    lines.append("")
    lines.append(
        "- It does not say any pair, sizing mode or fill model is profitable, "
        "significant, effective, working or tradeable."
    )
    lines.append(
        "- Fees are unavailable; every net figure excludes fees. Frictionless "
        "is a labelled upper bound, not a cost estimate."
    )
    lines.append(
        "- `trigger_limit` is a hypothetical resting limit, not a native "
        "prediction-market stop. `first_fill_past` is the marketable-order "
        "model. Neither is live automation."
    )
    lines.append(
        "- MFE/MAE are evaluation-only and never feed a sizing or exit decision."
    )
    lines.append("")
    lines.append("## Reproduce")
    lines.append("")
    lines.append("```bash")
    lines.append("uv run python scripts/copy_trade_sizing_sltp.py")
    lines.append("uv run pytest tests/data/test_copy_trade_sizing_sltp.py -q")
    lines.append("scripts/test_domains.sh --domain data")
    lines.append("```")
    lines.append("")
    return "\n".join(lines) + "\n"


def _fill_tables(
    delays: Sequence[dict[str, Any]], mode: str
) -> list[tuple[str, str]]:
    tables: list[tuple[str, str]] = []
    for fill_model in ("wallet_only", "trigger_limit", "first_fill_past"):
        header = "| Pair (stop/take bps) | " + " | ".join(
            str(block["delay"]) for block in delays
        ) + " |"
        rule = "|---|" + "---:|" * len(delays)
        rows: list[str] = []
        if fill_model == "wallet_only":
            if mode == "risk_to_stop":
                # No stop to size against: every signal is invalid_risk, not a
                # flat zero-net strategy.
                cells = ["not applicable (no stop)"] * len(delays)
            else:
                cells = [
                    _money(
                        _sizing_block(block, mode)["baseline"]["profiles"][
                            "conservative"
                        ].get("net_pnl_excl_fees_usd")
                    )
                    for block in delays
                ]
            rows.append("| none | " + " | ".join(cells) + " |")
        else:
            for stop in STOP_BPS_GRID:
                for take in TAKE_BPS_GRID:
                    cells = [
                        _money(
                            _pair_from_block(
                                _sizing_block(block, mode), fill_model, stop, take
                            )["profiles"]["conservative"].get(
                                "net_pnl_excl_fees_usd"
                            )
                        )
                        for block in delays
                    ]
                    rows.append(
                        f"| {stop}/{take} | " + " | ".join(cells) + " |"
                    )
        tables.append((fill_model, "\n".join([header, rule, *rows])))
    return tables


def _sizing_block(delay_block: dict[str, Any], mode: str) -> dict[str, Any]:
    for block in delay_block["sizing"]:
        if block["mode"] == mode:
            return block
    raise KeyError(f"no sizing block {mode}")


def _pair_from_block(
    sizing_block: dict[str, Any], fill_model: str, stop: int, take: int
) -> dict[str, Any]:
    for fill_block in sizing_block["fill_models"]:
        if fill_block["fill_model"] != fill_model:
            continue
        for pair in fill_block["pairs"]:
            if pair["stop_bps"] == stop and pair["take_bps"] == take:
                return pair
    raise KeyError(f"no pair {fill_model}/{stop}/{take}")


def _reference_delay_block(delays: Sequence[dict[str, Any]]) -> dict[str, Any] | None:
    for block in delays:
        if int(block["delay_seconds"]) == 30:
            return block
    return None


def _find_selection(
    fill_block: dict[str, Any], method: str
) -> dict[str, Any] | None:
    for selection in fill_block["selection"]:
        if selection["method"] == method:
            return selection
    return None


def _money(value: Any) -> str:
    if value is None:
        return "n/a"
    return f"{float(value):,.2f}"


def _pct(value: Any) -> str:
    if value is None:
        return "n/a"
    return f"{100.0 * float(value):.2f}%"


# ---------------------------------------------------------------------------
# IO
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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--registration", type=Path, default=DEFAULT_REGISTRATION)
    parser.add_argument("--event-frame", type=Path, default=DEFAULT_EVENT_FRAME)
    parser.add_argument("--membership", type=Path, default=DEFAULT_MEMBERSHIP)
    parser.add_argument("--panel", type=Path, default=DEFAULT_PANEL)
    parser.add_argument("--settlement", type=Path, default=DEFAULT_SETTLEMENT)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--note", type=Path, default=DEFAULT_NOTE)
    parser.add_argument("--note-only", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.note_only:
            artifact = json.loads(args.output.read_text(encoding="utf-8"))
            if artifact.get("schema") != ARTIFACT_SCHEMA:
                raise ValueError(
                    f"artifact schema is {artifact.get('schema')!r}, "
                    f"expected {ARTIFACT_SCHEMA!r}"
                )
            _atomic_write_text(
                args.note, render_note(artifact, artifact_bytes=args.output.stat().st_size)
            )
            print(f"copy_trade_sizing_sltp: note={args.note}")
            return 0

        spec, digest = load_frozen_registration(args.registration)
        base_spec, _base_digest = BASE.load_preregistration(BASE_REGISTRATION)
        data = BASE.validate_versions(
            spec=base_spec,
            event_frame=args.event_frame,
            membership_path=args.membership,
            panel_path=args.panel,
            tape_path=Path(config.FOOTBALL_TAPE),
        )
        if args.settlement != Path(config.SETTLEMENT_PATH):
            raise ValueError(
                "settlement path is fixed by backend.config.SETTLEMENT_PATH "
                f"({config.SETTLEMENT_PATH}); got {args.settlement}"
            )
        if not args.settlement.exists():
            raise ValueError(
                f"settlement dataset is missing: {args.settlement}; "
                "see docs/DATA_REGISTER.md"
            )
        sizing = sizing_specs(spec)
        cohorts, data_counts = load_cohorts(
            event_frame=args.event_frame,
            membership_path=args.membership,
        )
        cohort_blocks: dict[str, Any] = {}
        diagnostics: dict[str, Any] = {}
        for cohort_id in ("A", "B"):
            block, counters = run_cohort(
                cohorts[cohort_id], spec=spec, sizing=sizing
            )
            attach_wallet_contributions(
                cohorts[cohort_id], block, sizing=sizing
            )
            cohort_blocks[cohort_id] = block
            diagnostics.update(counters)

        diagnostics.update(
            {
                "rows": data_counts,
                "fees": "not available: the tape has no fee or rebate column",
                "wall_time": "not recorded: the artifact is deterministic",
                "warnings": _warnings(cohort_blocks),
            }
        )
        artifact = assemble_artifact(
            spec=spec,
            digest=digest,
            data=data,
            settings=build_settings(spec),
            cohorts=cohort_blocks,
            diagnostics=diagnostics,
        )
        _atomic_write_json(args.output, artifact)
        _atomic_write_text(
            args.note,
            render_note(artifact, artifact_bytes=args.output.stat().st_size),
        )
    except (ValueError, KeyError, OSError, pl.exceptions.PolarsError) as error:
        print(f"copy_trade_sizing_sltp: {error}", file=sys.stderr)
        return 2

    print(
        "copy_trade_sizing_sltp: "
        f"artifact={args.output} note={args.note} hash=sha256:{digest}"
    )
    return 0


def _warnings(cohorts: dict[str, Any]) -> list[str]:
    warnings = [
        "fees_usd stays null: the tape has no fee or rebate column",
        "full_sample selection is an in-sample upper bound only",
        "Cohort B is a hindsight set, not a tradeable selector",
        "unresolved exits are excluded from net, not zeroed",
        "risk_to_stop with wallet_only has no stop and records invalid_risk",
    ]
    for cohort_id, cohort in cohorts.items():
        for delay_block in cohort["delays"]:
            for sizing_block in delay_block["sizing"]:
                if sizing_block["mode"] != "risk_to_stop":
                    continue
                counters = sizing_block["baseline"]["counters"]
                signals = counters.get("signals", 0)
                if signals and counters.get("invalid_risk", 0) != signals:
                    warnings.append(
                        f"{cohort_id}/{delay_block['delay']}: risk_to_stop "
                        "baseline did not record invalid_risk for every signal"
                    )
    return warnings


if __name__ == "__main__":
    raise SystemExit(main())
