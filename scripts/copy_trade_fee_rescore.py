#!/usr/bin/env python3
"""Apply the fee regimes to the frozen copy-trade trades and panel.

Implements the re-score half of
``docs/COPY_TRADE_FEE_REGIME_PREREGISTRATION_2026-12-09.md``: a post-hoc cost
layer over the existing gross artifacts.  The trades and the panel are read
only; nothing is re-simulated, no position rule changes and no fill price is
recomputed.  The artifact and its note are written atomically and the note is
rendered from the artifact alone.

The ``historical`` regime resolves the taker rate per row from the row's own
UTC timestamp and league; ``REGIMES["historical"].rate`` is never used as a
global rate.

Research only: no orders, no venue credentials, no fund movement, no
profitability claim.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any

import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import config
from backend.data.copy_trade import fee_rescore
from backend.data.copy_trade.fee_regime import REGIMES

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_TRADES = (
    Path(config.FACTORS_DIR) / "copy_trade_entry_attribution_trades.parquet"
)
DEFAULT_PANEL = Path(config.VAR_DIR) / "research" / "copy_trade_panel.parquet"
DEFAULT_OUTPUT = Path(config.FACTORS_DIR) / "copy_trade_fee_rescore.json"
DEFAULT_NOTE = Path(config.FACTORS_DIR) / "copy_trade_fee_rescore_note.md"
DEFAULT_REGIMES = "gross,cost_5pct,cost_3pct,historical"

SCHEMA = fee_rescore.RESCORE_SCHEMA
LABEL = "copy_trade_fee_rescore"
SETTLEMENT_FEE_RATE = 0.0
SETTLEMENT_FEE_SOURCE = (
    "assumption: settlement is a redemption, not a trade; base case is "
    "fee-free and a positive rate would be a superseding registration"
)

TRADE_COLUMNS: tuple[str, ...] = (
    "cohort",
    "delay_seconds",
    "decision_month",
    "league",
    "signal_ts",
    "entry_ts",
    "exit_kind",
    "copy_entry_vwap",
    "entry_cost_usd",
    "shares",
    "shares_sold",
    "shares_settled",
    "wallet_leg_gross_usd",
    "gross_pnl_usd",
    "slippage_cost_usd",
    "net_pnl_excl_fees_usd",
)

PANEL_COLUMNS: tuple[str, ...] = (
    "wallet",
    "condition_id",
    "token_symbol",
    "timestamp",
    "role",
    "exec_price",
    "shares",
    "cost_usd",
    "league",
    "markout_bp_5s",
    "markout_bp_15s",
    "markout_bp_30s",
    "markout_bp_300s",
)

LIMITATIONS: tuple[str, ...] = (
    "Post-hoc re-score of fixed trades. Entries, exits, gross PnL and slippage "
    "are read from the frozen artifacts; nothing is re-simulated and no "
    "cost-aware entry or exit rule is applied.",
    "A fee is not a signal and net is not a PnL claim: net is gross minus a "
    "modelled cost under one named regime and is always shown with its "
    "regime badge.",
    "The historical regime is accounting only. It applies the published "
    "schedule to each row's own UTC timestamp and league; it is not what a "
    "copier could have known, and it is never a training target.",
    "Wallet-sell exit prices are derived from the copy's wallet-sell leg PnL "
    "(wallet_leg_gross_usd = gross PnL minus the settlement leg), not from "
    "proceeds: exit price = copy_entry_vwap + wallet_leg_gross_usd / "
    "shares_sold. A non-positive share count or an out-of-range implied price "
    "leaves the exit fee null and is counted, never clamped or guessed.",
    "Unresolved trades have no exit leg to charge, so their fee covers the "
    "entry only and the row is labelled unresolved. A fee is not invented "
    "for an exit that was not observed.",
    "Settlement is modelled fee-free in the base case (settlement_fee_rate = "
    "0). This is an assumption, not a published certainty.",
    "The panel net markout subtracts the entry fee in basis points from a "
    "price-move markout. The round-trip column doubles that fee as a labelled "
    "upper bound; neither is a tradable return (spread and impact are not "
    "modelled here). Maker fills pay no taker fee and keep their raw markout.",
    "A null fee is never a zero fee: rows with a missing or invalid price or "
    "share are excluded from net sums and counted. A zero-rate regime is the "
    "one exemption: its fee is zero by definition and needs no price.",
    "Trade-table money columns are summed over the price-valid rows, the rows "
    "whose stored entry and exit prices and share counts can be priced under "
    "every regime, so gross and net-excl are identical across regimes and "
    "gross - slippage - fees = net to the stored precision except on a row "
    "whose stored slippage is authoritative (the stored value is kept, the "
    "disagreement with gross - net-excl is counted, and no value is "
    "overwritten). The all-rows "
    "gross and net-excl sums, the fee charged to a row with no stored net and "
    "the total fee charged are shown in their own columns so a null-fee row "
    "stays visible.",
    "The maker-rebate ledger is out of scope for this artifact and is never "
    "netted into a taker net; the script refuses a maker_rebate regime.",
    "No order was placed, no venue credential exists and no fund moved. "
    "Nothing here says a strategy works or should be traded.",
)


class MissingColumns(ValueError):
    """A required input column is absent; the run fails, never falls back."""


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
        raise MissingColumns(f"{label} missing required column(s): {', '.join(missing)}")


def load_trades(path: Path) -> pl.DataFrame:
    _require_columns(path, TRADE_COLUMNS, "trades")
    return pl.read_parquet(path, columns=list(TRADE_COLUMNS))


def load_panel(path: Path) -> pl.DataFrame:
    _require_columns(path, PANEL_COLUMNS, "panel")
    return pl.read_parquet(path, columns=list(PANEL_COLUMNS))


def parse_regimes(raw: str) -> list[str]:
    regimes = [item.strip() for item in raw.split(",") if item.strip()]
    if not regimes:
        raise ValueError("no fee regime selected")
    unknown = [item for item in regimes if item not in REGIMES]
    if unknown:
        raise ValueError(f"unknown fee regime(s): {', '.join(unknown)}")
    if "maker_rebate" in regimes:
        raise ValueError(
            "maker_rebate is a role-conditional rebate ledger, not a taker fee "
            "regime; it is out of scope for this artifact"
        )
    return regimes


def build_artifact(
    *,
    trades: pl.DataFrame,
    panel: pl.DataFrame,
    trades_path: Path,
    panel_path: Path,
    regimes: list[str],
    output_path: Path | None = None,
    note_path: Path | None = None,
) -> dict[str, Any]:
    trades_aggregates: dict[str, list[dict[str, Any]]] = {}
    panel_aggregates: dict[str, list[dict[str, Any]]] = {}
    badges: dict[str, str] = {}
    statuses: dict[str, dict[str, int]] = {}
    panel_statuses: dict[str, dict[str, int]] = {}
    slippage_sources: dict[str, dict[str, int]] = {}
    trades_identity_mismatch_count: dict[str, int] = {}
    trades_identity_membership_mismatch_count: dict[str, int] = {}
    trades_identity_arithmetic_mismatch_count: dict[str, int] = {}
    trades_stored_slippage_mismatch_count: dict[str, int] = {}
    trades_identity_max_abs_delta_usd: dict[str, float] = {}
    trades_identity_max_abs_residual_usd: dict[str, float] = {}
    trades_identity_max_abs_stored_slippage_departure_usd: dict[str, float] = {}
    for regime in regimes:
        rescored_trades = fee_rescore.rescore_trades(
            trades, regime, settlement_fee_rate=SETTLEMENT_FEE_RATE
        )
        trades_aggregated = fee_rescore.aggregate_trades(rescored_trades)
        trades_aggregates[regime] = trades_aggregated.to_dicts()
        # Fail closed here, before any write: ``assert_trade_identity`` is the
        # single gate and its summary is the same one published below, so the
        # check and the artifact counts cannot drift.
        identity = fee_rescore.assert_trade_identity(trades_aggregated, regime=regime)
        trades_identity_mismatch_count[regime] = int(identity["mismatch_count"])
        trades_identity_membership_mismatch_count[regime] = int(
            identity["membership_mismatch_count"]
        )
        trades_identity_arithmetic_mismatch_count[regime] = int(
            identity["arithmetic_mismatch_count"]
        )
        trades_stored_slippage_mismatch_count[regime] = int(
            identity["stored_slippage_mismatch_count"]
        )
        trades_identity_max_abs_delta_usd[regime] = float(
            identity["max_abs_delta_usd"]
        )
        trades_identity_max_abs_residual_usd[regime] = float(
            identity["max_abs_residual_usd"]
        )
        trades_identity_max_abs_stored_slippage_departure_usd[regime] = float(
            identity["max_abs_stored_slippage_departure_usd"]
        )

        rescored_panel = fee_rescore.rescore_panel(panel, regime)
        panel_aggregates[regime] = fee_rescore.aggregate_panel(rescored_panel).to_dicts()

        badges[regime] = REGIMES[regime].description
        statuses[regime] = (
            rescored_trades.group_by("fee_status")
            .len()
            .sort("fee_status")
            .to_dicts()
        )
        panel_statuses[regime] = (
            rescored_panel.group_by("fee_status")
            .len()
            .sort("fee_status")
            .to_dicts()
        )
        slippage_sources[regime] = (
            rescored_trades.group_by("slippage_source")
            .len()
            .sort("slippage_source")
            .to_dicts()
        )

    trades_digest = _sha256_file(trades_path)
    panel_digest = _sha256_file(panel_path)
    output = output_path if output_path is not None else DEFAULT_OUTPUT
    note = note_path if note_path is not None else DEFAULT_NOTE
    return {
        "schema": SCHEMA,
        "schema_version": fee_rescore.RESCORE_SCHEMA_VERSION,
        "artifact_paths": {
            "json": _relative(output),
            "note": _relative(note),
        },
        "code_version": {
            "git_sha": config.code_version(),
            "script_sha256_16": _sha256_file(Path(__file__).resolve())[:16],
        },
        "settlement_fee_rate": SETTLEMENT_FEE_RATE,
        "settlement_fee_source": SETTLEMENT_FEE_SOURCE,
        "regimes": regimes,
        "regime_badges": badges,
        "fee_status_counts": {
            regime: {str(row["fee_status"]): int(row["len"]) for row in rows}
            for regime, rows in statuses.items()
        },
        "panel_fee_status_counts": {
            regime: {str(row["fee_status"]): int(row["len"]) for row in rows}
            for regime, rows in panel_statuses.items()
        },
        "slippage_source_counts": {
            regime: {str(row["slippage_source"]): int(row["len"]) for row in rows}
            for regime, rows in slippage_sources.items()
        },
        "inputs": {
            "trades": {
                "path": _relative(trades_path),
                "sha256_16": trades_digest[:16],
                "rows": int(trades.height),
            },
            "panel": {
                "path": _relative(panel_path),
                "sha256_16": panel_digest[:16],
                "rows": int(panel.height),
            },
        },
        "trades": trades_aggregates,
        "trades_identity_mismatch_count": trades_identity_mismatch_count,
        "trades_identity_membership_mismatch_count": (
            trades_identity_membership_mismatch_count
        ),
        "trades_identity_arithmetic_mismatch_count": (
            trades_identity_arithmetic_mismatch_count
        ),
        "trades_stored_slippage_mismatch_count": trades_stored_slippage_mismatch_count,
        "trades_identity_max_abs_delta_usd": trades_identity_max_abs_delta_usd,
        "trades_identity_max_abs_residual_usd": (
            trades_identity_max_abs_residual_usd
        ),
        "trades_identity_max_abs_stored_slippage_departure_usd": (
            trades_identity_max_abs_stored_slippage_departure_usd
        ),
        "trades_identity_tolerance_usd": float(fee_rescore.IDENTITY_TOLERANCE_USD),
        "panel": panel_aggregates,
        "limitations": list(LIMITATIONS),
    }


def _fmt(value: Any, digits: int = 3) -> str:
    if value is None:
        return "not available"
    return f"{float(value):,.{digits}f}"


def _fmt_bp(value: Any) -> str:
    if value is None:
        return "not available"
    return f"{float(value):,.2f}"


def render_note(artifact: dict[str, Any]) -> str:
    """Render the note from the artifact alone; no number is typed by hand."""

    source = artifact.get("artifact_paths", {}).get(
        "json", str(DEFAULT_OUTPUT)
    )
    lines: list[str] = [
        "# Copy-trade fee re-score — result",
        "",
        f"> Generated by `scripts/copy_trade_fee_rescore.py` from `{source}`; "
        "every number below is read from that artifact. Historical simulation "
        "only: no order was placed, no fund moved, and nothing here says a "
        "strategy is profitable.",
        "",
        "## Question",
        "",
        "How much of the measured taker markout and copied-trade PnL survives "
        "published Polymarket fees, under one constant-rate view and under the "
        "historical dated schedule? Each regime is reported on its own and is "
        "never averaged with another.",
        "",
        "## Trades (post-hoc re-score of fixed trades)",
        "",
        "| regime | cohort | delay s | month | trades | priced | fees null | "
        "gross USD | gross all rows USD | slippage USD | net excl fees USD | "
        "net excl all rows USD | fees USD | fees no net USD | fees charged USD | "
        "net after fees USD | fee bps | net ROI |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for regime, rows in artifact["trades"].items():
        for row in rows:
            lines.append(
                f"| {regime} | {row.get('cohort')} | {row.get('delay_seconds')} | "
                f"{row.get('decision_month')} | {row['n_trades']:,} | "
                f"{row['n_price_valid']:,} | {row['n_fees_null']:,} | "
                f"{_fmt(row['gross_pnl_usd'], 2)} | "
                f"{_fmt(row.get('gross_pnl_all_rows_usd'), 2)} | "
                f"{_fmt(row.get('slippage_cost_usd'), 2)} | "
                f"{_fmt(row.get('net_pnl_excl_fees_usd'), 2)} | "
                f"{_fmt(row.get('net_pnl_excl_all_rows_usd'), 2)} | "
                f"{_fmt(row['fees_usd'], 2)} | "
                f"{_fmt(row.get('fees_without_net_usd'), 2)} | "
                f"{_fmt(row.get('fees_charged_usd'), 2)} | "
                f"{_fmt(row['net_pnl_after_fees_usd'], 2)} | "
                f"{_fmt_bp(row['fee_bps_of_notional'])} | "
                f"{_fmt(row['net_roi_on_notional'], 6)} |"
            )
    lines += [
        "",
        "Net is gross minus slippage minus the modelled fee, always with its "
        "regime badge. The priced money columns (gross, slippage, net-excl, "
        "fees, net-after) use the price-valid rows, the common row set under "
        "every regime, so gross and net-excl are comparable across regimes and "
        "gross - slippage - fees = net on every line unless that line's stored "
        "slippage is authoritative, in which case the stored value is kept and "
        "the disagreement is counted in its own section rather than "
        "overwritten. A fee charged to a row "
        "with no stored net is shown in its own column; the all-rows gross and "
        "net-excl sums keep the excluded rows visible. A null fee is counted "
        "and excluded from net, never treated as zero.",
        "",
        "## Panel (entry-fee-adjusted markout)",
        "",
        "| regime | role | fills | notional USD | fee bps | net 30 s (bp) | "
        "round-trip 30 s (bp) | null 30 s |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for regime, rows in artifact["panel"].items():
        for row in rows:
            lines.append(
                f"| {regime} | {row.get('role')} | {row['n_fills']:,} | "
                f"{_fmt(row['notional_usd'], 2)} | "
                f"{_fmt_bp(row.get('fee_bps_entry'))} | "
                f"{_fmt_bp(row.get('net_markout_bp_30s'))} | "
                f"{_fmt_bp(row.get('net_markout_roundtrip_bp_30s'))} | "
                f"{row.get('n_null_markout_bp_30s', 0):,} |"
            )
    lines += [
        "",
        "Panel net markout subtracts the entry fee in basis points from the "
        "price-move markout; the round-trip column is a labelled upper bound "
        "(entry plus exit). Neither is a tradable return.",
        "",
        "## Fee status",
        "",
    ]
    for regime, counts in artifact["fee_status_counts"].items():
        rendered = ", ".join(
            f"{status} {count:,}" for status, count in sorted(counts.items())
        )
        lines.append(f"- trades `{regime}`: {rendered if rendered else 'no rows'}")
    for regime, counts in artifact.get("panel_fee_status_counts", {}).items():
        rendered = ", ".join(
            f"{status} {count:,}" for status, count in sorted(counts.items())
        )
        lines.append(f"- panel `{regime}`: {rendered if rendered else 'no rows'}")
    for regime, counts in artifact.get("slippage_source_counts", {}).items():
        rendered = ", ".join(
            f"{status} {count:,}" for status, count in sorted(counts.items())
        )
        lines.append(f"- slippage source `{regime}`: {rendered if rendered else 'no rows'}")
    departures = artifact.get(
        "trades_identity_max_abs_stored_slippage_departure_usd", {}
    )
    residuals = artifact.get("trades_identity_max_abs_residual_usd", {})
    for regime, count in artifact.get("trades_stored_slippage_mismatch_count", {}).items():
        lines.append(
            f"- stored slippage kept over gross - net-excl `{regime}`: {count:,} "
            f"row(s), max |departure| {_fmt(departures.get(regime), 2)} USD, "
            f"max |residual| {_fmt(residuals.get(regime), 2)} USD"
        )
    lines += [
        "",
        "## Limits",
        "",
    ]
    lines += [f"- {item}" for item in artifact["limitations"]]
    lines += [
        "",
        "## Provenance",
        "",
        f"- regimes: {', '.join(artifact['regimes'])}",
        f"- settlement fee rate: {artifact['settlement_fee_rate']} "
        f"({artifact['settlement_fee_source']})",
        f"- trades `{artifact['inputs']['trades']['path']}` sha256[:16] "
        f"`{artifact['inputs']['trades']['sha256_16']}` "
        f"({artifact['inputs']['trades']['rows']:,} rows)",
        f"- panel `{artifact['inputs']['panel']['path']}` sha256[:16] "
        f"`{artifact['inputs']['panel']['sha256_16']}` "
        f"({artifact['inputs']['panel']['rows']:,} rows)",
        f"- git sha `{artifact.get('code_version', {}).get('git_sha') or 'unknown'}`",
        f"- note `{artifact.get('artifact_paths', {}).get('note', 'not available')}`",
        "",
        f"Schema `{artifact['schema']}` (version "
        f"{artifact.get('schema_version', 'not available')}).",
        "",
    ]
    return "\n".join(lines)


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trades", type=Path, default=DEFAULT_TRADES)
    parser.add_argument("--panel", type=Path, default=DEFAULT_PANEL)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--note", type=Path, default=DEFAULT_NOTE)
    parser.add_argument("--regimes", type=str, default=DEFAULT_REGIMES)
    args = parser.parse_args(argv)

    for path, label in ((args.trades, "trades"), (args.panel, "panel")):
        if not path.is_file():
            return _fail(f"missing {label} input: {path}")
    try:
        regimes = parse_regimes(args.regimes)
    except ValueError as error:
        return _fail(str(error))

    try:
        artifact = build_artifact(
            trades=load_trades(args.trades),
            panel=load_panel(args.panel),
            trades_path=args.trades,
            panel_path=args.panel,
            regimes=regimes,
            output_path=args.output,
            note_path=args.note,
        )
    except MissingColumns as error:
        return _fail(str(error))
    except (OSError, ValueError, KeyError) as error:
        return _fail(f"cannot build artifact: {error}")

    payload = json.dumps(artifact, sort_keys=True, indent=2) + "\n"
    _write_atomic(args.output, payload)
    _write_atomic(args.note, render_note(artifact))
    print(
        f"{LABEL}: regimes={','.join(artifact['regimes'])} "
        f"trades={artifact['inputs']['trades']['rows']} "
        f"panel={artifact['inputs']['panel']['rows']}"
    )
    print(f"{LABEL}: wrote {args.output} and {args.note}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
