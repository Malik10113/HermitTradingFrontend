#!/usr/bin/env python3
"""Two-stage risk sizer: fractional Kelly plus a volatility/liquidity/time overlay.

Stage 1 uses the wallet's smoothed prior win rate in the same price bucket;
Stage 2 scales it by prior-median risk, liquidity and time-to-resolution. The
5 % signal-notional cap is removed. Only the frozen out-of-sample months are
replayed through the engine.

Diagnostic only: no order, no venue credential, no profitability,
effectiveness or tradeability claim. Fees are unavailable and stay ``null``.

Usage:
    uv run python scripts/copy_trade_risk_sizer.py
    uv run python scripts/copy_trade_risk_sizer.py --note-only
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import math
import statistics
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import config
from backend.data.copy_trade import sltp
from backend.data.copy_trade.research.fmt import usd_or_na as _usd
from backend.data.copy_trade.risk_sizer import (
    PRICE_EDGES,
    final_fractions,
    kelly_fractions,
    price_bucket,
    risk_overlay,
    vol_only_fractions,
    wallet_q,
)
from backend.data.copy_trade.sltp_contracts import ExitSpec, SizingSpec
from backend.data.copy_trade.stop_policy import row_from_trade, summarise_policy
from backend.data.copy_trade.volatility import VolatilitySpec, estimate_volatility
from backend.data.factors.preregistration import preregistration_hash
from backend.data.versions import factor_data_version

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REGISTRATION = (
    ROOT / "docs" / "copy_trade_risk_sizer_preregistration_v2_2026-12-11.json"
)
DEFAULT_OUTPUT = ROOT / "var" / "factors" / "copy_trade_risk_sizer.json"
DEFAULT_NOTE = ROOT / "var" / "factors" / "copy_trade_risk_sizer_note.md"
DEFAULT_TRADES = (
    ROOT / "var" / "factors" / "copy_trade_entry_attribution_trades.parquet"
)

REGISTRATION_SCHEMA = "copy_trade_risk_sizer_preregistration_v1"
ARTIFACT_SCHEMA = "copy_trade_risk_sizer_v1"
#: v1 registrations stay pinned to their own (85,057-row) inputs and refuse the
#: amended rerun; the v2 registrations are the default study.
FROZEN_REGISTRATION_SHA256 = (
    "sha256:4b8263864d100043a972f2ca43a3eba6f36c6f5c5789fb28a7c8ae41d1041bbd"
)
REGISTRATION_PINS = {
    "copy_trade_risk_sizer_preregistration_2026-12-07.json": (
        "sha256:20ea837ce06c22b0fe93d626377d1e02bd253e096f061fb73cec81b1e5c176ce"
    ),
    "copy_trade_risk_sizer_preregistration_v2_2026-12-11.json": FROZEN_REGISTRATION_SHA256,
    "copy_trade_risk_sizer_full_delays_preregistration_2026-12-07.json": (
        "sha256:296c362820754c81b46d85c94fa6cc15afb64ecc10dbb7d20e74f8b82ff3d6a5"
    ),
    "copy_trade_risk_sizer_full_delays_preregistration_v2_2026-12-11.json": (
        "sha256:8ea2bf2da47f956dc6a5fb23bfc24770059e8d91aa6e9521812112f3f1e9ba1f"
    ),
}
STAGE1_REGISTRATION_SHA256 = (
    "sha256:c8190d4a3b76670aa5da68262bd3304f64a5f746a9efbc12f2c38fc735ff3206"
)
COHORT = "A"
ARMS = ("fixed_stake_1000", "fixed_fraction_2pct", "kelly_only", "kelly_risk_overlay", "vol_only")
TRADE_COLUMNS: tuple[str, ...] = (
    "cohort",
    "delay_seconds",
    "wallet",
    "condition_id",
    "token_id",
    "signal_ts",
    "exit_ts",
    "exit_kind",
    "decision_month",
    "signal_price",
    "entry_cost_usd",
    "net_pnl_excl_fees_usd",
    "token_volume_60m_usd",
    "time_to_scheduled_end_s",
)


class RunnerError(RuntimeError):
    """A pinned input or registered rule did not hold."""


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


SM = _load_module("htf_risk_sizer_model", ROOT / "scripts" / "copy_trade_sizing_model.py")
EXIT = SM.EXIT
_clean = SM._clean
_atomic_write_json = SM._atomic_write_json
_atomic_write_text = SM._atomic_write_text
_resolve_output = SM._resolve_output
_display_path = SM._display_path
_sha256_file = SM._sha256_file
_membership_version = SM._membership_version


def _load_registration(path: Path) -> tuple[dict[str, Any], str]:
    try:
        spec = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise RunnerError(f"cannot read registration {path}: {error}") from error
    if not isinstance(spec, dict):
        raise RunnerError(f"registration {path} is not a JSON object")
    if spec.get("schema") != REGISTRATION_SCHEMA:
        raise RunnerError(
            f"registration schema {spec.get('schema')!r} != {REGISTRATION_SCHEMA!r}"
        )
    if spec.get("status") != "frozen":
        raise RunnerError(f"registration {path} is not frozen")
    digest = SM.BASE._prefixed(preregistration_hash(spec))
    expected = REGISTRATION_PINS.get(Path(path).name)
    if expected is None:
        raise RunnerError(
            f"unregistered study file {Path(path).name!r}; known registrations are "
            f"{sorted(REGISTRATION_PINS)}"
        )
    if digest != expected:
        raise RunnerError(
            f"registration hash mismatch for {_display_path(Path(path))}: "
            f"{digest!r} != pinned {expected!r}"
        )
    return spec, digest


def _load_rows(path: Path, registration: Mapping[str, Any]) -> list[dict[str, Any]]:
    pins = registration["inputs"]
    try:
        raw = Path(path).read_bytes()
        frame = pl.read_parquet(path)
    except (OSError, pl.exceptions.PolarsError) as error:
        raise RunnerError(f"cannot read trade rows {path}: {error}") from error
    observed = "sha256:" + hashlib.sha256(raw).hexdigest()
    if observed != pins["stage1_trades_sha256"]:
        raise RunnerError(
            f"trade rows carry SHA-256 {observed!r} but the registration pins "
            f"{pins['stage1_trades_sha256']!r}"
        )
    if int(frame.height) != int(pins["stage1_trades_rows"]):
        raise RunnerError(
            f"trade rows hold {frame.height} rows, pinned {pins['stage1_trades_rows']}"
        )
    missing = [name for name in TRADE_COLUMNS if name not in frame.columns]
    if missing:
        raise RunnerError(f"trade rows are missing the columns {missing}")
    return frame.select(list(TRADE_COLUMNS)).to_dicts()


def _sigma_by_signal(cohort: Any) -> tuple[dict[tuple[str, int, int], dict[str, float | None]], dict[str, int]]:
    spec = VolatilitySpec(
        horizon_seconds=900,
        window_seconds=3600,
        ewma_lambda=0.94,
        order_flow_k=None,
        use_spread=False,
    )
    values: dict[tuple[str, int, int], dict[str, float]] = {}
    reasons: dict[str, int] = {}
    # Several wallets can copy the same (token, signal second) at the same price;
    # the market history is then identical, so the estimate is computed once per
    # unique key and reused.  The cache only saves the computation: the tally
    # below still counts every cohort signal row, so a cache hit is counted in
    # exactly the bucket its own estimate would have produced.
    estimates: dict[tuple[int, int, float], Any] = {}
    for signal in cohort.signals.iter_rows(named=True):
        token_id = int(signal["token_id"])
        signal_ts = int(signal["timestamp"])
        price = float(signal["signal_price"])
        key = (token_id, signal_ts, price)
        estimate = estimates.get(key)
        if estimate is None:
            times, prices, _notionals = cohort.prints.window_before(
                token_id, since_ts=signal_ts - 3600, until_ts=signal_ts
            )
            estimate = estimate_volatility(
                times=times,
                prices=prices,
                signal_ts=signal_ts,
                price=price,
                tau_seconds=None,
                spread=None,
                volume_usd=None,
                spec=spec,
            )
            estimates[key] = estimate
        # One tally entry per cohort row, hit or miss alike, so the reason
        # counts describe the cohort rather than its unique keys.
        reason = str(estimate.reason or "none")
        reasons[reason] = reasons.get(reason, 0) + 1
        # ``None`` for insufficient history: no sigma was measured. The registered
        # missing-sigma rule then applies in build_artifact (overlay 1.0, counted).
        # Never a substitute 0.
        values[(str(signal["wallet"]), token_id, signal_ts)] = {
            "logit": None if estimate.sigma_logit is None else float(estimate.sigma_logit),
            "price": None if estimate.sigma_price is None else float(estimate.sigma_price),
        }
    return values, reasons


def _input_path(path: Path) -> str:
    """The input path as passed on the CLI.

    Inside the repository it is recorded repo-relative; outside it is recorded
    exactly as given. The bare file name is never used, so a recorded path
    always names the file that was read.
    """

    candidate = Path(path)
    try:
        return candidate.relative_to(ROOT).as_posix()
    except ValueError:
        return str(candidate)


def _override_list(
    signals: Any,
    fractions: Mapping[tuple[str, int, int], float],
    *,
    fallback: float,
) -> tuple[list[float | None], int]:
    values: list[float | None] = []
    missing = 0
    for row in signals.iter_rows(named=True):
        key = (str(row["wallet"]), int(row["token_id"]), int(row["timestamp"]))
        value = fractions.get(key)
        if value is None:
            missing += 1
            value = fallback
        values.append(float(value))
    return values, missing


def _arm_spec(arm: str) -> SizingSpec:
    if arm == "fixed_stake_1000":
        return SizingSpec(
            mode="fixed_stake", fixed_stake_usd=1000.0, signal_notional_fraction=None
        )
    return SizingSpec(
        mode="fixed_fraction", fraction=0.02, signal_notional_fraction=None
    )


def _rows_from_result(result: Mapping[str, Any], *, arm: str, delay: int) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for index, trade in enumerate(result["trades"]):
        rows.append(
            row_from_trade(
                cohort_id=COHORT,
                delay_seconds=delay,
                policy={
                    "id": arm,
                    "wallet_exit_policy": "first_sell",
                    "stop_bps": None,
                    "sizing_mode": "override",
                },
                trade=trade,
                pnl_row=result["profiles"]["conservative"]["_trade_rows"].get(index),
            )
        )
    return rows


def build_artifact(
    *,
    spec: Mapping[str, Any],
    digest: str,
    trades_path: Path,
    event_frame: Path,
    membership: Path,
    cohort: Any,
    data_counts: Mapping[str, Any],
) -> dict[str, Any]:
    rows = _load_rows(trades_path, spec)
    sigma, sigma_reasons = _sigma_by_signal(cohort)
    stage1 = spec["stage1_baseline"]
    smoothing = stage1["smoothing"]
    delays = [int(value) for value in spec["execution"].get("delays_seconds", (10, 30))]
    oos_months = [str(value) for value in spec["evaluation"]["months"]]
    delay_blocks: list[dict[str, Any]] = []
    inventory: dict[str, Any] = {}
    for delay in delays:
        delay_rows = [
            row
            for row in rows
            if str(row["cohort"]) == COHORT and int(row["delay_seconds"]) == delay
        ]
        q_by_key = wallet_q(
            delay_rows,
            k=float(smoothing["k"]),
            alpha=float(smoothing["alpha"]),
        )
        kelly = kelly_fractions(
            delay_rows,
            q_by_key,
            fractional=float(stage1["fractional_kelly"]),
        )
        # Only measured sigmas reach the overlay. An unmeasured one is absent from
        # the map and takes the registered missing-sigma rule: risk_overlay gives
        # it overlay 1.0 and vol_only_fractions its base fraction (0.02, i.e.
        # overlay 1.0). kelly_only has no sigma term and is unchanged.
        sigma_map = {
            key: value["price"] for key, value in sigma.items() if value["price"] is not None
        }
        insufficient = {key for key, value in sigma.items() if value["price"] is None}
        overlay, overlay_diag = risk_overlay(
            delay_rows,
            sigma_map,
            horizon_minutes=float(spec["stage2_risk_overlay"]["horizon_minutes"]),
        )
        combined = final_fractions(kelly, overlay, cap=0.05)
        vol = vol_only_fractions(
            delay_rows,
            sigma_map,
            base_fraction=0.02,
            min_fraction=0.005,
            max_fraction=0.05,
        )
        universe = {
            (str(row["wallet"]), int(row["token_id"]), int(row["signal_ts"]))
            for row in delay_rows
            if str(row["decision_month"]) in oos_months
        }
        filtered = SM._filter_signals(cohort.signals, universe)
        # Unit: distinct (wallet, token, second) keys in the out-of-sample
        # filtered cohort with no measured sigma, the same unit as
        # skipped_no_edge. Duplicate cohort rows for one key count once.
        sigma_missing_overlay_defaulted = len(
            {
                (str(row["wallet"]), int(row["token_id"]), int(row["timestamp"]))
                for row in filtered.iter_rows(named=True)
            }
            & insufficient
        )
        frame = sltp.build_signal_frame(filtered)
        events, inventory = EXIT.load_inventory_events(
            event_frame=event_frame, signals=filtered, wallets=cohort.wallets
        )
        positions = EXIT.wallet_position_list(filtered, events)
        fractions = {
            "kelly_only": kelly,
            "kelly_risk_overlay": combined,
            "vol_only": vol,
        }
        arms: list[dict[str, Any]] = []
        # Distinct keys in the universe with no edge (fraction <= 0). Signals with
        # no measured sigma are sized by the registered rule, not excluded here.
        skipped = {
            key: sum(
                1
                for signal_key, value in values.items()
                if signal_key in universe and value <= 0.0
            )
            for key, values in fractions.items()
        }
        for arm in ARMS:
            overrides: list[float | None] | None = None
            missing = 0
            if arm in fractions:
                overrides, missing = _override_list(
                    filtered,
                    fractions[arm],
                    fallback=0.0 if arm != "vol_only" else 0.02,
                )
            cohort.prints.reset()
            result = sltp.simulate(
                signals=frame,
                prints=cohort.prints,
                sells=cohort.sells,
                price_paths=cohort.paths,
                sizing=_arm_spec(arm),
                exit_spec=ExitSpec(
                    stop_bps=None,
                    take_bps=None,
                    fill_model="wallet_only",
                    wallet_exit_policy="first_sell",
                ),
                delay_s=delay,
                profiles=("conservative",),
                collect_trades=True,
                position_policy="permanent",
                wallet_positions=list(positions),
                fraction_overrides=overrides,
            )
            arm_rows = _rows_from_result(result, arm=arm, delay=delay)
            summary = summarise_policy(
                arm_rows,
                {"id": arm, "wallet_exit_policy": "first_sell", "stop_bps": None, "sizing_mode": "override"},
                base_usd=float(spec["execution"]["base_capital_usd"]),
                counters=result["counters"],
            )
            positive = [value for value in (overrides or []) if value is not None and value > 0.0]
            summary["median_fraction"] = (
                statistics.median(positive) if positive else None
            )
            arms.append(
                {
                    "arm": arm,
                    "summary": summary,
                    "counters": dict(result["counters"]),
                    "missing_overrides": int(missing),
                    "skipped_no_edge": (
                        int(skipped.get(arm, 0)) if arm in fractions else 0
                    ),
                }
            )
            print(
                f"  {delay}s {arm}: {len(arm_rows)} filled, "
                f"missing overrides {missing}",
                file=sys.stderr,
                flush=True,
            )
        q_values = [entry["q"] for entry in q_by_key.values()]
        q_diag = {
            "mean_q": (sum(q_values) / len(q_values)) if q_values else None,
            "share_q_at_or_below_price": (
                sum(1 for row in delay_rows if q_by_key[(str(row["wallet"]), int(row["token_id"]), int(row["signal_ts"]))]["q"] <= float(row["signal_price"])) / len(delay_rows)
                if delay_rows
                else None
            ),
            "share_no_wallet_history": (
                sum(1 for entry in q_by_key.values() if entry["n"] == 0) / len(q_by_key)
                if q_by_key
                else None
            ),
            "mean_wallet_n": (
                sum(entry["n"] for entry in q_by_key.values()) / len(q_by_key)
                if q_by_key
                else None
            ),
        }
        delay_blocks.append(
            {
                "delay_seconds": delay,
                "oos_months": oos_months,
                "signals": int(filtered.height),
                "arms": arms,
                "q_diagnostics": q_diag,
                # Per delay, all months of the delay's rows (not the out-of-sample
                # keys counted below).
                "overlay_diagnostics": overlay_diag,
                "sigma_reasons": sigma_reasons,
                # Out-of-sample signals with no measured sigma: the registered
                # missing-sigma rule (overlay 1.0, counted) sizes them in every
                # overlay arm. Identical for every arm; not a skip.
                "sigma_missing_overlay_defaulted": int(sigma_missing_overlay_defaulted),
                "sigma_missing_overlay_defaulted_unit": (
                    "distinct (wallet, token, second) keys"
                ),
            }
        )
    return {
        "schema": ARTIFACT_SCHEMA,
        "registration_sha256": digest,
        "inputs": {
            "trades": _input_path(trades_path),
            "trades_sha256": _sha256_file(trades_path),
            "event_frame": _input_path(event_frame),
            "event_frame_sha256": _sha256_file(event_frame),
            "membership": _input_path(membership),
            "membership_sha256": _sha256_file(membership),
            "membership_data_version": _membership_version(membership),
            "factor_data_version": factor_data_version(),
            "stage1_registration_sha256": STAGE1_REGISTRATION_SHA256,
            "data_counts": dict(data_counts),
            "inventory": dict(inventory),
        },
        "stage1": {
            "name": stage1["name"],
            "buckets": [list(bucket) for bucket in PRICE_EDGES],
            "smoothing": dict(smoothing),
            "fractional_kelly": stage1["fractional_kelly"],
        },
        "stage2": dict(spec["stage2_risk_overlay"]),
        "execution": {
            "profile": spec["execution"]["profile"],
            "fill_model": spec["execution"]["fill_model"],
            "exit_policy": spec["execution"]["exit_policy"],
            "base_capital_usd": spec["execution"]["base_capital_usd"],
            "caps": dict(spec["execution"]["caps"]),
        },
        "cohort": COHORT,
        "delays": delay_blocks,
        "fees": "null_not_available",
        "generated_from": {
            "code_version": config.code_version(),
            "python": sys.version.split()[0],
        },
    }


# ---------------------------------------------------------------------------
# Note
# ---------------------------------------------------------------------------


def _pct(value: Any) -> str:
    return "n/a" if value is None else f"{float(value) * 100.0:.2f} %"


def _num(value: Any, digits: int = 2) -> str:
    return "n/a" if value is None else f"{float(value):,.{digits}f}"


def render_note(artifact: Mapping[str, Any]) -> str:
    inputs = artifact["inputs"]
    stage1 = artifact["stage1"]
    stage2 = artifact["stage2"]
    lines: list[str] = [
        "# Two-stage risk sizer: fractional Kelly + risk overlay (2026-12-07)",
        "",
        "> Historical simulation output. Diagnostic only: this note makes no",
        "> claim of gain and is not a recommendation. No order was placed, no",
        "> venue credential was used and no fund moved.",
        "",
        f"- Registration SHA-256 (canonical identity): `{artifact['registration_sha256']}`",
        f"- Trade rows: `{inputs['trades']}` (SHA-256 `{inputs['trades_sha256']}`)",
        f"- Event frame: `{inputs['event_frame']}` (SHA-256 `{inputs['event_frame_sha256']}`)",
        f"- Membership data version: `{inputs['membership_data_version']}`",
        f"- Factor data version: `{inputs['factor_data_version']}`",
        f"- Code version: `{artifact['generated_from']['code_version']}`",
        f"- Execution: `{artifact['execution']['profile']}`, "
        f"`{artifact['execution']['exit_policy']}` exit, no stop, "
        f"{_usd(artifact['execution']['base_capital_usd'])} USD base; "
        f"signal-notional cap `{artifact['execution']['caps']['signal_notional_fraction']}` (removed).",
        f"- Fees: `{artifact['fees']}`; every figure is before fees.",
        "",
        "Stage 1: `q = (wins + k × pooled_rate) / (n + k)`, "
        f"`pooled_rate = (pooled_wins + alpha × p) / (pooled_n + alpha)`, "
        f"`k = {_num(stage1['smoothing']['k'], 1)}`, "
        f"`alpha = {_num(stage1['smoothing']['alpha'], 1)}`; "
        f"fractional Kelly `{_num(stage1['fractional_kelly'], 2)}`.",
        "",
        "Stage 2: volatility × liquidity overlay at a fixed 60-minute horizon,",
        "using prior-month medians; the Stage 1 rows have no scheduled-end",
        "source, so no time-to-end is invented. A missing sigma uses overlay 1.0",
        "and is counted; the signal is still sized (no skip).",
        "",
    ]
    for block in artifact["delays"]:
        lines.extend(
            [
                f"## {int(block['delay_seconds'])} s — {int(block['signals']):,} signals, "
                f"{len(block['oos_months'])} out-of-sample months",
                "",
                "| Arm | n | Net USD | Return | Max DD | Turnover | Avg pos. | "
                "Skipped no-edge |",
                "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        for arm in block["arms"]:
            summary = arm["summary"]
            lines.append(
                f"| `{arm['arm']}` | {int(summary['n'])} | "
                f"{_usd(summary['net_pnl_excl_fees_usd'])} | "
                f"{_num(summary['total_return_pct'])} % | "
                f"{_usd(summary['max_drawdown_usd'])} | "
                f"{_num(summary['turnover'], 3)} | "
                f"{_usd(summary['average_position_usd'])} | "
                f"{int(arm['skipped_no_edge'])} |"
            )
        q = block["q_diagnostics"]
        lines.extend(
            [
                "",
                f"q diagnostics: mean `{_num(q['mean_q'], 4)}`, "
                f"share at/below price `{_pct(q['share_q_at_or_below_price'])}`, "
                f"share with no wallet history `{_pct(q['share_no_wallet_history'])}`, "
                f"mean wallet n `{_num(q['mean_wallet_n'], 1)}`.",
                f"Overlay diagnostics: missing sigma "
                f"{int(block['overlay_diagnostics']['missing_sigma'])} (rows, all months), "
                f"horizon {_num(block['overlay_diagnostics']['horizon_minutes'], 0)} min. "
                f"Out-of-sample signals with missing sigma (overlay 1.0): "
                f"{int(block['sigma_missing_overlay_defaulted'])} (distinct keys).",
                "",
            ]
        )
    lines.extend(
        [
            "## Interpretation and limits",
            "",
            "- Stage 1 is a win-rate proxy for the wallet, not a calibrated",
            "  settlement probability; the two-level smoothing is fixed before the",
            "  run. `q <= price` means no bet for that signal.",
            "- Stage 2 scales a bet by prior-median volatility, liquidity and",
            "  time-to-resolution. It does not forecast returns.",
            "- The 5 % signal-notional cap is removed entirely; this is a capacity",
            "  assumption, not a performance finding. Bankroll, token, market,",
            "  total-open and concurrency caps remain.",
            "- Six out-of-sample months on one tape, before fees, realised equity",
            "  only; no hypothesis test or multiplicity correction.",
            "",
            "## Reproduce",
            "",
            "```bash",
            "uv run python scripts/copy_trade_risk_sizer.py",
            "uv run python scripts/copy_trade_risk_sizer.py --note-only",
            "uv run pytest tests/data/test_copy_trade_risk_sizer.py -q",
            "```",
            "",
        ]
    )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--registration", type=Path, default=DEFAULT_REGISTRATION)
    parser.add_argument("--trades", type=Path, default=DEFAULT_TRADES)
    parser.add_argument("--event-frame", type=Path, default=SM.BASE.DEFAULT_EVENT_FRAME)
    parser.add_argument("--membership", type=Path, default=SM.BASE.DEFAULT_MEMBERSHIP)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--note", type=Path, default=DEFAULT_NOTE)
    parser.add_argument("--note-only", action="store_true")
    return parser.parse_args(argv)


def run(args: argparse.Namespace) -> int:
    output = _resolve_output(args.output, label="artifact output")
    note = _resolve_output(args.note, label="note output")
    spec, digest = _load_registration(args.registration)
    membership_version = _membership_version(args.membership)
    if membership_version != spec["inputs"]["membership_data_version"]:
        raise RunnerError(
            f"membership carries data version {membership_version!r} but the "
            f"registration pins {spec['inputs']['membership_data_version']!r}"
        )
    current = factor_data_version()
    if current != spec["inputs"]["factor_data_version"]:
        raise RunnerError(
            f"current factor data version {current!r} != pinned "
            f"{spec['inputs']['factor_data_version']!r}"
        )
    cohorts, data_counts = EXIT.SLTP.load_cohorts(
        event_frame=args.event_frame, membership_path=args.membership
    )
    artifact = build_artifact(
        spec=spec,
        digest=digest,
        trades_path=args.trades,
        event_frame=args.event_frame,
        membership=args.membership,
        cohort=cohorts[COHORT],
        data_counts=data_counts,
    )
    _atomic_write_json(artifact, output)
    _atomic_write_text(render_note(artifact), note)
    print(
        "copy_trade_risk_sizer: "
        f"artifact={_display_path(output)} note={_display_path(note)}"
    )
    return 0


def note_only(args: argparse.Namespace) -> int:
    note = _resolve_output(args.note, label="note output")
    try:
        artifact = json.loads(Path(args.output).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise RunnerError(f"cannot read artifact {args.output}: {error}") from error
    if not isinstance(artifact, Mapping) or artifact.get("schema") != ARTIFACT_SCHEMA:
        schema = artifact.get("schema") if isinstance(artifact, Mapping) else None
        raise RunnerError(
            f"artifact {args.output} has schema {schema!r}, expected {ARTIFACT_SCHEMA!r}"
        )
    if artifact.get("registration_sha256") not in REGISTRATION_PINS.values():
        raise RunnerError(
            f"artifact {args.output} carries registration digest "
            f"{artifact.get('registration_sha256')!r} != a pinned registration; "
            "refusing to render a note"
        )
    for key in ("inputs", "stage1", "stage2", "execution", "cohort", "delays", "fees", "generated_from"):
        if key not in artifact:
            raise RunnerError(
                f"artifact {args.output} has no {key!r} block; refusing to render a note"
            )
    _atomic_write_text(render_note(artifact), note)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        if args.note_only:
            return note_only(args)
        return run(args)
    except (RunnerError, ValueError) as error:
        print(f"copy_trade_risk_sizer: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
