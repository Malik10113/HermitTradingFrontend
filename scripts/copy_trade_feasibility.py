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
from backend.data.copy_trade.research import runner_common
from backend.data.copy_trade.research import fmt as research_fmt
from backend.data.copy_trade.research import io as research_io

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PREREGISTRATION = ROOT / "docs" / "copy_trade_feasibility_preregistration_v2_2026-12-03.json"
DEFAULT_OUTPUT = ROOT / "var" / "factors" / "copy_trade_feasibility.json"
DEFAULT_NOTE = ROOT / "docs" / "COPY_TRADE_FEASIBILITY_RESULTS_2026-12-03.md"
DEFAULT_MEMBERSHIP = ROOT / "var" / "factors" / "walkforward_consistency.json"
DEFAULT_PANEL = ROOT / "var" / "cache" / "walkforward" / "panel.parquet"
DEFAULT_EVENTS = Path(config.TRADER_TAPE_EVENTS_PATH)

ARTIFACT_SCHEMA = "copy_trade_feasibility_v1"


# ---------------------------------------------------------------------------
# Frozen-spec loading and data-version gates
# ---------------------------------------------------------------------------


PREREGISTRATION_SCHEMA = runner_common.PREREGISTRATION_SCHEMA
load_preregistration = runner_common.load_preregistration
_event_sidecar = runner_common._event_sidecar
_tape_rows = runner_common._tape_rows
_file_sha256 = runner_common._file_sha256
LOADER_VERSION = runner_common.LOADER_VERSION
CACHE_ROOT = runner_common.CACHE_ROOT
_DISABLED_CACHE_VALUES = runner_common._DISABLED_CACHE_VALUES
_cache_root = runner_common._cache_root
_cache_enabled = runner_common._cache_enabled
_load_events_key = runner_common._load_events_key
_counts_frame = runner_common._counts_frame
_read_cached_events = runner_common._read_cached_events
_compute_events = runner_common._compute_events
load_events = runner_common.load_events


def validate_versions(
    *,
    spec: dict[str, Any],
    event_frame: Path,
    membership_path: Path,
    panel_path: Path,
    tape_path: Path,
) -> dict[str, Any]:
    """Fail loudly on a stale cache, a foreign panel or a missing settlement.

    The logic lives in ``runner_common``; the factor version is read here, at
    call time, so this module's ``factor_data_version`` stays the override point.
    """
    return runner_common.validate_versions(
        spec=spec,
        event_frame=event_frame,
        membership_path=membership_path,
        panel_path=panel_path,
        tape_path=tape_path,
        current_factor=factor_data_version(),
    )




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


_pct = research_fmt.pct_feasibility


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


_atomic_write_text = research_io.atomic_write_text
_atomic_write_json = research_io.atomic_write_json_indent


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
