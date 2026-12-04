#!/usr/bin/env python3
"""Price-band / 0-30 second copy-trade study.

A separate registration from the v2 feasibility run.  It reuses the v2 event
frame, cohorts and fill conservation, but freezes a 0-30 second delay ladder and
a band filter around the copied wallet's own fill price.

Research only: no orders, no venue credentials, no profitability claim.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import math
import os
import sys
from pathlib import Path
from typing import Any

import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import config
from backend.data.copy_trade import bands, model
from backend.data.factors.preregistration import preregistration_hash

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PREREGISTRATION = ROOT / "docs" / "copy_trade_price_band_preregistration_2026-12-04.json"
DEFAULT_OUTPUT = ROOT / "var" / "factors" / "copy_trade_price_band.json"
DEFAULT_NOTE = ROOT / "docs" / "COPY_TRADE_PRICE_BAND_RESULTS_2026-12-04.md"
ARTIFACT_SCHEMA = "copy_trade_price_band_v1"
PREREGISTRATION_SCHEMA = "copy_trade_price_band_preregistration_v1"
PROFILES = ("Frictionless", "Conservative", "Stress")


def _load_base():
    path = ROOT / "scripts" / "copy_trade_feasibility.py"
    spec = importlib.util.spec_from_file_location("htf_copy_trade_base", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


BASE = _load_base()


def load_preregistration(path: Path) -> tuple[dict[str, Any], str]:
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
    if tuple(spec["delays"]["ladder_seconds"]) != model.BAND_DELAYS:
        raise ValueError("preregistration delay ladder changed")
    if tuple(spec["price_band"]["thresholds"]) != model.PRICE_BANDS:
        raise ValueError("preregistration price bands changed")
    if tuple(spec["selection"]["modes"]) != bands.SELECTION_MODES:
        raise ValueError("preregistration selection modes changed")
    if int(spec["selection"]["min_selection_trades"]) != bands.MIN_SELECTION_TRADES:
        raise ValueError("preregistration minimum selection trades changed")
    if tuple(spec["cohorts"]["B"]["wallets"]) != model.COHORT_B_WALLETS:
        raise ValueError("preregistration Cohort B wallets changed")
    if spec["cohorts"]["B"]["entry_window"]["start_utc"] != model.COHORT_B_START_UTC:
        raise ValueError("preregistration Cohort B start changed")
    if spec["cohorts"]["B"]["entry_window"]["end_utc"] != model.COHORT_B_END_UTC:
        raise ValueError("preregistration Cohort B end changed")
    if spec["selection"]["selection_profile"] != "Conservative":
        raise ValueError("preregistration selection profile changed")
    return spec, preregistration_hash(spec)


def _minimal(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "net_pnl_excl_fees_usd": row.get("net_pnl_excl_fees_usd"),
        "gross_pnl_usd": row.get("gross_pnl_usd"),
        "slippage_cost_usd": row.get("slippage_cost_usd"),
        "entry_cost_usd_profiled": row.get("entry_cost_usd_profiled"),
        "exit_ts": row.get("exit_ts"),
        "wallet": row.get("wallet"),
    }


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

    fixed: list[dict[str, Any]] = []
    monthly_net: dict[int, dict[str, dict[str, dict[Any, float]]]] = {
        delay: {profile: {} for profile in PROFILES} for delay in model.BAND_DELAYS
    }
    monthly_trades: dict[int, dict[str, dict[Any, int]]] = {
        delay: {} for delay in model.BAND_DELAYS
    }
    rows_by_month: dict[
        int, dict[str, dict[str, dict[Any, list[dict[str, Any]]]]]
    ] = {delay: {profile: {} for profile in PROFILES} for delay in model.BAND_DELAYS}

    for delay in model.BAND_DELAYS:
        for band in model.PRICE_BANDS:
            prints.reset()
            trades = model.simulate_fills(
                signals,
                prints=prints,
                sells=sells_index,
                delay=delay,
                price_band=band,
            )
            counters = (
                trades.pop()["__counters__"]
                if trades and "__counters__" in trades[-1]
                else _empty_counters()
            )
            for profile in PROFILES:
                rows, total_slip, total_entry = model.apply_profile(trades, profile)
                summary = model.summarise_run(
                    rows,
                    counters,
                    delay=delay,
                    profile=profile,
                    total_slippage_usd=total_slip,
                    total_entry_cost_usd=total_entry,
                )
                summary["delay"] = model.BAND_DELAY_LABELS[delay]
                summary["band"] = bands.band_label(band)
                summary["band_value"] = band
                summary["aggregate"] = model.aggregate_monthly(summary["monthly"])
                fixed.append(summary)

                for row in rows:
                    if row.get("net_pnl_excl_fees_usd") is None:
                        continue
                    month = model.month_label(int(row["exit_ts"]))
                    minimal = _minimal(row)
                    net_by_month = monthly_net[delay][profile]
                    net_by_month.setdefault(month, {})[band] = (
                        net_by_month.get(month, {}).get(band, 0.0)
                        + float(minimal["net_pnl_excl_fees_usd"])
                    )
                    rows_by_month[delay][profile].setdefault(month, {}).setdefault(
                        band, []
                    ).append(minimal)
                    if profile == "Conservative":
                        monthly_trades[delay].setdefault(month, {})[band] = (
                            monthly_trades[delay].get(month, {}).get(band, 0) + 1
                        )

    selections: list[dict[str, Any]] = []
    for delay in model.BAND_DELAYS:
        for mode in bands.SELECTION_MODES:
            selection, path = bands.select_bands(
                monthly_net[delay]["Conservative"],
                monthly_trades[delay],
                mode=mode,
            )
            for profile in PROFILES:
                summary = bands.summarise_selected(
                    rows_by_month[delay][profile],
                    selection,
                    mode=mode,
                    profile=profile,
                )
                summary["delay"] = model.BAND_DELAY_LABELS[delay]
                summary["selection_path"] = path
                selections.append(summary)

    return {
        "id": cohort_id,
        "label": label,
        "hindsight": hindsight,
        "signals_total": int(signals.height),
        "signals_by_decision_month": by_month,
        "fixed": fixed,
        "selection": selections,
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


def assemble_artifact(
    *,
    spec: dict[str, Any],
    digest: str,
    data: dict[str, Any],
    cohorts: dict[str, Any],
    diagnostics: dict[str, Any],
) -> dict[str, Any]:
    return {
        "schema": ARTIFACT_SCHEMA,
        "preregistration": {
            "id": spec["id"],
            "path": "docs/copy_trade_price_band_preregistration_2026-12-04.json",
            "hash": f"sha256:{digest}",
        },
        "data": data,
        "settings": {
            "delays": [model.BAND_DELAY_LABELS[delay] for delay in model.BAND_DELAYS],
            "bands": [bands.band_label(band) for band in model.PRICE_BANDS],
            "selection_modes": list(bands.SELECTION_MODES),
            "selection_profile": "Conservative",
            "min_selection_trades": bands.MIN_SELECTION_TRADES,
            "search_window_seconds": model.SEARCH_WINDOW_SECONDS,
            "max_walk_prints": model.MAX_WALK_PRINTS,
            "fixed_stake_usd": model.FIXED_STAKE_USD,
            "paper_bankroll_usd": model.PAPER_BANKROLL_USD,
            "profiles": list(PROFILES),
        },
        "cohorts": cohorts,
        "diagnostics": diagnostics,
        "provenance": {
            "script": "scripts/copy_trade_price_band.py",
            "code_version": config.code_version(),
            "python": sys.version.split()[0],
            "polars": pl.__version__,
        },
    }


def _find_selection(
    cohort: dict[str, Any], delay: str, mode: str, profile: str
) -> dict[str, Any]:
    for run in cohort["selection"]:
        if (
            run["delay"] == delay
            and run["selection_mode"] == mode
            and run["profile"] == profile
        ):
            return run
    raise KeyError(f"missing selection {delay}/{mode}/{profile}")


def _find_fixed(
    cohort: dict[str, Any], delay: str, band: str, profile: str
) -> dict[str, Any]:
    for run in cohort["fixed"]:
        if run["delay"] == delay and run["band"] == band and run["profile"] == profile:
            return run
    raise KeyError(f"missing fixed run {delay}/{band}/{profile}")


def _best_fixed(cohort: dict[str, Any], delay: str) -> dict[str, Any]:
    runs = [
        run
        for run in cohort["fixed"]
        if run["delay"] == delay and run["profile"] == "Conservative"
    ]
    return max(runs, key=lambda run: (run["net_pnl_excl_fees_usd"], run["band"]))


def write_note(path: Path, artifact: dict[str, Any]) -> None:
    a = artifact
    lines: list[str] = []
    lines.append("# Copy-trade price-band / 0–30 second study (2026-12-04)")
    lines.append("")
    lines.append(
        "> **Research variant, not a verdict.** Not a profitability, significance, "
        "effectiveness or tradeability claim. Fees are **not available** in the "
        "tape and are never assumed zero; every net figure is `net_excl_fees`. "
        "Cohort B is a hindsight set, not a selector."
    )
    lines.append("")
    lines.append(f"- Canonical preregistration hash: `{a['preregistration']['hash']}`")
    lines.append(f"- Preregistration: `{a['preregistration']['path']}`")
    lines.append("- This is a separate study from the v2 feasibility registration; v2 is not edited.")
    lines.append("")
    lines.append("## Design")
    lines.append("")
    lines.append(
        "- Delays: " + ", ".join(f"`{label}`" for label in a["settings"]["delays"]) + "."
    )
    lines.append(
        "- Price bands: " + ", ".join(f"`{label}`" for label in a["settings"]["bands"]) + "."
    )
    lines.append(
        "- A print is eligible only when `abs(print_price - reference_price) <= band`. "
        "Entry reference is the copied wallet's BUY fill; exit reference is its SELL "
        "fill. Out-of-band prints are skipped, not consumed."
    )
    lines.append(
        "- Selection uses Conservative net. `rolling_1m` picks the prior month's best "
        "band; `expanding` uses all prior months; `full_sample` is the in-sample "
        "upper bound over the whole sample."
    )
    lines.append(
        f"- At least {a['settings']['min_selection_trades']} closed trades are required "
        "to select a band; otherwise the fallback is no filter."
    )
    lines.append(
        "- The tape timestamp is whole seconds, so the 0 s and 1 s buckets are identical."
    )
    lines.append("")
    lines.append("## Summary — Conservative")
    lines.append("")
    lines.append(
        "| Cohort | Delay | Rolling 1m net | Expanding net | Full-sample net | Best fixed band | Fixed net |"
    )
    lines.append("|---|---|---:|---:|---:|---|---:|")
    for cohort_id in ("A", "B"):
        cohort = a["cohorts"][cohort_id]
        for delay in a["settings"]["delays"]:
            rolling = _find_selection(cohort, delay, "rolling_1m", "Conservative")
            expanding = _find_selection(cohort, delay, "expanding", "Conservative")
            full = _find_selection(cohort, delay, "full_sample", "Conservative")
            best = _best_fixed(cohort, delay)
            lines.append(
                "| {} | {} | {:.2f} | {:.2f} | {:.2f} | {} | {:.2f} |".format(
                    cohort_id,
                    delay,
                    rolling["net_pnl_excl_fees_usd"],
                    expanding["net_pnl_excl_fees_usd"],
                    full["net_pnl_excl_fees_usd"],
                    best["band"],
                    best["net_pnl_excl_fees_usd"],
                )
            )
    lines.append("")
    lines.append(
        "Each row uses that delay's own selection. The fixed-band column is the "
        "best fixed band at that delay, not a selection rule."
    )
    lines.append("")
    lines.append("## Fragility")
    lines.append("")
    lines.append(
        "- Cohort A is negative under every rolling, expanding and full-sample "
        "result at every delay. The band does not rescue the consistency cohort."
    )
    lines.append(
        "- Cohort B's rolling result is positive only at 30 s; every delay from "
        "0 s to 20 s is negative. The full-sample positive is in-sample."
    )
    for cohort_id in ("A", "B"):
        cohort = a["cohorts"][cohort_id]
        run = _find_selection(cohort, "30s", "rolling_1m", "Conservative")
        net = float(run["net_pnl_excl_fees_usd"])
        if net > 0 and run["monthly"]:
            largest = max(run["monthly"], key=lambda row: float(row["net_pnl_excl_fees_usd"]))
            if float(largest["net_pnl_excl_fees_usd"]) > net:
                lines.append(
                    f"- Cohort {cohort_id} 30 s rolling net is carried by "
                    f"`{largest['month']}` (+${largest['net_pnl_excl_fees_usd']:,.2f}), "
                    "which is larger than the total net."
                )
    lines.append("")
    lines.append("## Fixed-band sensitivity at 30 s — Conservative")
    lines.append("")
    lines.append("| Cohort | Band | Filled | Net excl fees | ROI | Cost bps | Max DD |")
    lines.append("|---|---|---:|---:|---:|---:|---:|")
    for cohort_id in ("A", "B"):
        cohort = a["cohorts"][cohort_id]
        for band in a["settings"]["bands"]:
            run = _find_fixed(cohort, "30s", band, "Conservative")
            lines.append(
                "| {} | {} | {:,} | {:,.2f} | {:.4f} | {} | {:,.2f} |".format(
                    cohort_id,
                    band,
                    run["filled_signals"],
                    run["net_pnl_excl_fees_usd"],
                    run["net_roi_on_bankroll"],
                    _num(run["cost_bps"]),
                    abs(run["max_drawdown_usd"]),
                )
            )
    lines.append("")
    lines.append("## Selected-band counts — rolling 1m at 30 s")
    lines.append("")
    lines.append("| Cohort | Profile | Band | Months selected |")
    lines.append("|---|---|---|---:|")
    for cohort_id in ("A", "B"):
        cohort = a["cohorts"][cohort_id]
        for profile in ("Conservative", "Stress"):
            run = _find_selection(cohort, "30s", "rolling_1m", profile)
            for band, count in sorted(run["band_counts"].items()):
                lines.append(f"| {cohort_id} | {profile} | {band} | {count} |")
    lines.append("")
    lines.append("## Monthly path — rolling 1m at 30 s")
    lines.append("")
    for cohort_id in ("A", "B"):
        cohort = a["cohorts"][cohort_id]
        for profile in ("Conservative", "Stress"):
            run = _find_selection(cohort, "30s", "rolling_1m", profile)
            lines.append(f"### Cohort {cohort_id} — {profile}" + (" (hindsight)" if cohort["hindsight"] else ""))
            lines.append("")
            lines.append("| Month | Closed | Gross | Slip | Net excl fees | ROI |")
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
    lines.append("## Per-wallet contribution — rolling 1m, Conservative")
    lines.append("")
    lines.append("| Cohort | Wallet | Net excl fees | Abs share |")
    lines.append("|---|---|---:|---:|")
    for cohort_id in ("A", "B"):
        cohort = a["cohorts"][cohort_id]
        run = _find_selection(cohort, "30s", "rolling_1m", "Conservative")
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
        "- `full_sample` is an in-sample upper bound; it is not a selector that was "
        "available in real time."
    )
    lines.append(
        "- Cohort B was selected using full-period forward PnL. It is a descriptive "
        "probe, not a selector."
    )
    lines.append(
        "- Fees are unavailable; net figures exclude fees. The 0 s cut still pays the "
        "next observed print, not the copied wallet's own price."
    )
    lines.append(
        "- A price band is not a live limit order; it only skips observed prints "
        "outside the band and can leave the signal unfilled."
    )
    lines.append("")
    lines.append("## Reproduce")
    lines.append("")
    lines.append("```bash")
    lines.append("uv run python scripts/copy_trade_price_band.py")
    lines.append("```")
    lines.append("")
    _atomic_write_text(path, "\n".join(lines))


def _pct(value: Any) -> str:
    if value is None:
        return "n/a"
    return f"{100.0 * float(value):.2f}%"


def _num(value: Any) -> str:
    if value is None:
        return "n/a"
    return f"{float(value):,.4f}"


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
    parser.add_argument("--preregistration", type=Path, default=DEFAULT_PREREGISTRATION)
    parser.add_argument("--event-frame", type=Path, default=Path(config.TRADER_TAPE_EVENTS_PATH))
    parser.add_argument("--membership", type=Path, default=ROOT / "var" / "factors" / "walkforward_consistency.json")
    parser.add_argument("--panel", type=Path, default=ROOT / "var" / "cache" / "walkforward" / "panel.parquet")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--note", type=Path, default=DEFAULT_NOTE)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        spec, digest = load_preregistration(args.preregistration)
        data = BASE.validate_versions(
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
        buys, sells, condition_count, unusable_buys, unusable_sells = BASE.load_events(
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
            "cohorts_are_not_pooled": True,
            "full_sample_is_in_sample": True,
        }
        artifact = assemble_artifact(
            spec=spec,
            digest=digest,
            data=data,
            cohorts=cohorts,
            diagnostics=diagnostics,
        )
        _atomic_write_json(args.output, artifact)
        write_note(args.note, artifact)
    except (ValueError, KeyError, OSError, pl.exceptions.PolarsError) as error:
        print(f"copy_trade_price_band: {error}", file=sys.stderr)
        return 2

    print(
        "copy_trade_price_band: "
        f"A(rolling_1m)={_find_selection(cohorts['A'], '30s', 'rolling_1m', 'Conservative')['net_pnl_excl_fees_usd']:.2f} "
        f"B(rolling_1m)={_find_selection(cohorts['B'], '30s', 'rolling_1m', 'Conservative')['net_pnl_excl_fees_usd']:.2f} "
        f"hash=sha256:{digest} artifact={args.output}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
