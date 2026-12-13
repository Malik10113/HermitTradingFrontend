#!/usr/bin/env python3
"""Expanding-window ridge sizing model for copy trades.

Fits the frozen ridge model on strictly prior decision months, predicts the
next month, maps the prediction to a bankroll fraction, removes the 5 %
signal-notional cap, and replays only the out-of-sample months through the
engine. Deterministic artifact plus a note rendered from it.

Diagnostic only: no order, no venue credential, no profitability,
effectiveness or tradeability claim. Fees are unavailable and stay ``null``.

Usage:
    uv run python scripts/copy_trade_sizing_model.py
    uv run python scripts/copy_trade_sizing_model.py --note-only
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import math
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import config
from backend.data.copy_trade import sltp
from backend.data.copy_trade.research.fmt import usd_or_na as _usd
from backend.data.copy_trade.sizing_model import (
    build_rows,
    monthly_fractions,
    vol_only_fractions,
)
from backend.data.copy_trade.sltp_contracts import ExitSpec, SizingSpec
from backend.data.copy_trade.stop_policy import row_from_trade, summarise_policy
from backend.data.copy_trade.volatility import VolatilitySpec, estimate_volatility
from backend.data.factors.preregistration import preregistration_hash
from backend.data.versions import factor_data_version

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REGISTRATION = (
    ROOT / "docs" / "copy_trade_sizing_model_preregistration_v2_2026-12-11.json"
)
DEFAULT_OUTPUT = ROOT / "var" / "factors" / "copy_trade_sizing_model.json"
DEFAULT_NOTE = ROOT / "var" / "factors" / "copy_trade_sizing_model_note.md"
#: The v2 registration pins the amended 87,404-row trades (inputs.stage1_trades).
DEFAULT_TRADES = (
    ROOT / "var" / "rerun_1211b" / "entry_attribution"
    / "copy_trade_entry_attribution_trades.parquet"
)

REGISTRATION_SCHEMA = "copy_trade_sizing_model_preregistration_v1"
ARTIFACT_SCHEMA = "copy_trade_sizing_model_v1"
#: v1 stays pinned to its own 85,057-row trades; v2 is the default study.
V1_REGISTRATION_SHA256 = (
    "sha256:878f8a930b02941576e9ae22b6faca5cf0ea3f0813d330420ab98679cb9788e3"
)
FROZEN_REGISTRATION_SHA256 = (
    "sha256:e8a0dc16f62b3bea9cc6749ca9c4fb67f9e5b46f1ef63f0dec081f28fbeb3577"
)
#: Stage 1 trades each registration may pin (digest -> sha256 of the rows).
PINNED_STAGE1_TRADES_SHA256 = {
    V1_REGISTRATION_SHA256: (
        "sha256:d6802c4534402643ae634275085141102fec307c412add9adc359d90ae4f5ba1"
    ),
    FROZEN_REGISTRATION_SHA256: (
        "sha256:6cfa4f8f9e2ae956924fb7dab83190e3d3d058506ba280848872bcd024ec5e19"
    ),
}
STAGE1_REGISTRATION_SHA256 = (
    "sha256:c8190d4a3b76670aa5da68262bd3304f64a5f746a9efbc12f2c38fc735ff3206"
)
COHORT = "A"
ARMS = (
    ("fixed_stake_1000", "fixed_stake"),
    ("fixed_fraction_2pct", "fixed_fraction"),
    ("vol_only", "override"),
    ("ridge_model", "override"),
)
TRADE_COLUMNS: tuple[str, ...] = (
    "cohort",
    "delay_seconds",
    "wallet",
    "condition_id",
    "token_id",
    "signal_ts",
    "decision_month",
    "signal_price",
    "entry_cost_usd",
    "net_pnl_excl_fees_usd",
    "exit_ts",
    "token_volume_60m_usd",
    "signal_size_to_volume",
    "time_to_scheduled_end_s",
    "wallet_settlement_roi_shrunk",
    "wallet_brier",
    "prior_buys_same_token",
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


BASE = _load_module(
    "htf_sizing_model_stop", ROOT / "scripts" / "copy_trade_stop_policy.py"
)
EXIT = BASE.EXIT
_clean = BASE._clean
_atomic_write_json = BASE._atomic_write_json
_atomic_write_text = BASE._atomic_write_text
_resolve_output = BASE._resolve_output
_display_path = BASE._display_path
_sha256_file = BASE._sha256_file
_membership_version = BASE._membership_version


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
    digest = BASE._prefixed(preregistration_hash(spec))
    if digest not in PINNED_STAGE1_TRADES_SHA256:
        raise RunnerError(
            f"registration hash mismatch for {_display_path(Path(path))}: "
            f"{digest!r} is not a pinned registration "
            f"{sorted(PINNED_STAGE1_TRADES_SHA256)!r}"
        )
    if spec["inputs"]["stage1_trades_sha256"] != PINNED_STAGE1_TRADES_SHA256[digest]:
        raise RunnerError("registration does not pin the observed Stage 1 rows")
    return spec, digest


def _load_rows(path: Path, registration: Mapping[str, Any]) -> list[dict[str, Any]]:
    pins = registration["inputs"]
    path = Path(path)
    try:
        raw = path.read_bytes()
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


def _sigma_by_signal(
    cohort: Any,
    *,
    window_seconds: int,
) -> tuple[dict[tuple[str, int, int], float], dict[str, int]]:
    """Trailing realised sigma per signal from prints strictly before it."""

    spec = VolatilitySpec(
        horizon_seconds=900,
        window_seconds=int(window_seconds),
        ewma_lambda=0.94,
        order_flow_k=None,
        use_spread=False,
    )
    sigmas: dict[tuple[str, int, int], float] = {}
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
        cache_key = (token_id, signal_ts, price)
        estimate = estimates.get(cache_key)
        if estimate is None:
            times, prices, _notionals = cohort.prints.window_before(
                token_id,
                since_ts=signal_ts - int(window_seconds),
                until_ts=signal_ts,
            )
            estimate = volatility_estimate(
                times=times,
                prices=prices,
                signal_ts=signal_ts,
                price=price,
                spec=spec,
            )
            estimates[cache_key] = estimate
        key = (str(signal["wallet"]), token_id, signal_ts)
        if estimate.sigma_logit is not None and math.isfinite(estimate.sigma_logit):
            sigmas[key] = float(estimate.sigma_logit)
        reasons[str(estimate.reason or "none")] = reasons.get(
            str(estimate.reason or "none"), 0
        ) + 1
    return sigmas, reasons


def volatility_estimate(
    *,
    times: Sequence[int],
    prices: Sequence[float],
    signal_ts: int,
    price: float,
    spec: VolatilitySpec,
):
    from backend.data.copy_trade.volatility import estimate_volatility

    return estimate_volatility(
        times=times,
        prices=prices,
        signal_ts=signal_ts,
        price=price,
        tau_seconds=None,
        spread=None,
        volume_usd=None,
        spec=spec,
    )


def _override_list(
    signals: Any,
    fractions: Mapping[tuple[str, int, int], float],
    *,
    base_fraction: float,
) -> tuple[list[float | None], int]:
    values: list[float | None] = []
    missing = 0
    for row in signals.iter_rows(named=True):
        key = (str(row["wallet"]), int(row["token_id"]), int(row["timestamp"]))
        value = fractions.get(key)
        if value is None:
            missing += 1
            value = base_fraction
        values.append(float(value))
    return values, missing


def _arm_spec(arm: str, registration: Mapping[str, Any]) -> SizingSpec:
    execution = registration["execution"]
    signal_cap = execution["caps"].get("signal_notional_fraction")
    if arm == "fixed_stake_1000":
        return SizingSpec(
            mode="fixed_stake",
            fixed_stake_usd=1000.0,
            signal_notional_fraction=signal_cap,
        )
    return SizingSpec(
        mode="fixed_fraction",
        fraction=0.02,
        signal_notional_fraction=signal_cap,
    )


def _policy(arm: str, mode: str) -> dict[str, Any]:
    return {
        "id": arm,
        "wallet_exit_policy": "first_sell",
        "stop_bps": None,
        "sizing_mode": mode,
    }


def _rows_from_result(result: Mapping[str, Any], *, arm: str, delay: int) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for index, trade in enumerate(result["trades"]):
        rows.append(
            row_from_trade(
                cohort_id=COHORT,
                delay_seconds=delay,
                policy=_policy(arm, "override"),
                trade=trade,
                pnl_row=result["profiles"]["conservative"]["_trade_rows"].get(index),
            )
        )
    return rows


def _filter_signals(signals: Any, keys: set[tuple[str, int, int]]) -> Any:
    """Keep only signals whose (wallet, token, timestamp) is in the model universe."""

    mask = [
        (str(row["wallet"]), int(row["token_id"]), int(row["timestamp"])) in keys
        for row in signals.iter_rows(named=True)
    ]
    return signals.filter(pl.Series("keep", mask))


def _input_paths(
    *,
    trades: Path,
    event_frame: Path,
    membership: Path,
) -> dict[str, Any]:
    """Per input: the repo-relative name, the resolved CLI path and its SHA-256.

    ``display_path`` alone reduces a path outside the repo to its file name,
    which cannot identify which file was read; the resolved path can.
    """

    out: dict[str, Any] = {}
    for key, path in (
        ("trades", trades),
        ("event_frame", event_frame),
        ("membership", membership),
    ):
        out[key] = _display_path(path)
        out[f"{key}_path"] = str(Path(path).resolve())
        out[f"{key}_sha256"] = _sha256_file(path)
    return out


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
    sigma, sigma_reasons = _sigma_by_signal(
        cohort, window_seconds=int(spec["model"].get("window_seconds", 3600))
    )
    model = spec["model"]
    sizing = spec["sizing_map"]
    delays = [int(value) for value in model["delays_seconds"]]
    by_delay = {
        delay: build_rows(rows, sigma_by_key=sigma, delay_s=delay) for delay in delays
    }
    model_results = {
        delay: monthly_fractions(
            by_delay[delay],
            alpha=float(model["alpha"]),
            base_fraction=float(sizing["base_fraction"]),
            k=float(sizing["k"]),
            min_fraction=float(sizing["min_fraction"]),
            max_fraction=float(sizing["max_fraction"]),
            min_training_months=int(model["min_training_months"]),
            min_training_rows=int(model["min_training_rows"]),
            lower_quantile=float(spec["target"]["winsor"]["lower_quantile"]),
            upper_quantile=float(spec["target"]["winsor"]["upper_quantile"]),
        )
        for delay in delays
    }
    vol_results = {
        delay: vol_only_fractions(
            by_delay[delay],
            base_fraction=float(sizing["base_fraction"]),
            min_fraction=float(sizing["min_fraction"]),
            max_fraction=float(sizing["max_fraction"]),
            min_training_months=int(model["min_training_months"]),
        )
        for delay in delays
    }
    common_months = sorted(
        set.intersection(*(set(model_results[d]["oos_months"]) for d in delays))
    )
    if not common_months:
        raise RunnerError("no common out-of-sample month across the registered delays")

    base_fraction = float(sizing["base_fraction"])
    delay_blocks: list[dict[str, Any]] = []
    inventory: dict[str, Any] = {}
    for delay in delays:
        keys = {
            (str(row["wallet"]), int(row["token_id"]), int(row["signal_ts"]))
            for row in rows
            if str(row.get("cohort")) == COHORT
            and int(row["delay_seconds"]) == delay
            and str(row["decision_month"]) in common_months
        }
        if not keys:
            raise RunnerError(f"no model signals at delay {delay}")
        filtered = _filter_signals(cohort.signals, keys)
        frame = sltp.build_signal_frame(filtered)
        events, inventory = EXIT.load_inventory_events(
            event_frame=event_frame, signals=filtered, wallets=cohort.wallets
        )
        positions = EXIT.wallet_position_list(filtered, events)
        fractions = {
            "vol_only": vol_results[delay],
            "ridge_model": model_results[delay]["fractions"],
        }
        arms: list[dict[str, Any]] = []
        for arm, kind in ARMS:
            overrides: list[float | None] | None = None
            missing = 0
            if kind == "override":
                overrides, missing = _override_list(
                    filtered, fractions[arm], base_fraction=base_fraction
                )
            cohort.prints.reset()
            result = sltp.simulate(
                signals=frame,
                prints=cohort.prints,
                sells=cohort.sells,
                price_paths=cohort.paths,
                sizing=_arm_spec(arm, spec),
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
                _policy(arm, kind),
                base_usd=float(spec["execution"]["base_capital_usd"]),
                counters=result["counters"],
            )
            arms.append(
                {
                    "arm": arm,
                    "missing_overrides": int(missing),
                    "summary": summary,
                    "counters": dict(result["counters"]),
                }
            )
            print(
                f"  {delay}s {arm}: {len(arm_rows)} filled, "
                f"missing overrides {missing}",
                file=sys.stderr,
                flush=True,
            )
        delay_blocks.append(
            {
                "delay_seconds": delay,
                "oos_months": common_months,
                "signals": int(filtered.height),
                "arms": arms,
                "model": {
                    "oos_r2": model_results[delay]["oos_r2"],
                    "oos_mae": model_results[delay]["oos_mae"],
                    "n_test": model_results[delay]["n_test"],
                    "diagnostics": model_results[delay]["diagnostics"],
                    "coefficients": model_results[delay]["coefficients"],
                },
            }
        )
    return {
        "schema": ARTIFACT_SCHEMA,
        "registration_sha256": digest,
        "inputs": {
            **_input_paths(
                trades=trades_path,
                event_frame=event_frame,
                membership=membership,
            ),
            "membership_data_version": _membership_version(membership),
            "factor_data_version": factor_data_version(),
            "stage1_registration_sha256": STAGE1_REGISTRATION_SHA256,
            "data_counts": dict(data_counts),
            "sigma_reasons": sigma_reasons,
            "inventory": dict(inventory),
        },
        "model": {
            "family": model["family"],
            "alpha": model["alpha"],
            "features": list(spec["features"]),
            "sizing_map": dict(sizing),
        },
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
    lines: list[str] = [
        "# Expanding-window ridge sizing model (2026-12-07)",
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
        f"{_usd(artifact['execution']['base_capital_usd'])} USD base.",
        f"- Caps: signal-notional cap "
        f"`{artifact['execution']['caps']['signal_notional_fraction']}` "
        f"(removed); position {_pct(artifact['execution']['caps']['max_position_fraction'])} "
        f"of bankroll, token {_usd(artifact['execution']['caps']['token_usd'])} USD, "
        f"market {_usd(artifact['execution']['caps']['market_usd'])} USD, total open "
        f"{_usd(artifact['execution']['caps']['total_open_cost_usd'])} USD.",
        f"- Fees: `{artifact['fees']}`; every figure is before fees.",
        "",
        "Out-of-sample months only: each month is predicted by a ridge model",
        "fitted on strictly prior months, then replayed through the engine with",
        "a fresh 100,000 USD at the first out-of-sample month.",
        "",
    ]
    for block in artifact["delays"]:
        delay = int(block["delay_seconds"])
        model = block["model"]
        lines.extend(
            [
                f"## {delay} s — {int(block['signals']):,} signals, "
                f"{len(block['oos_months'])} out-of-sample months",
                "",
                f"Model diagnostics: R² `{_num(model['oos_r2'], 4)}`, "
                f"MAE `{_num(model['oos_mae'], 6)}`, test rows "
                f"{int(model['n_test']):,}.",
                "",
                "| Arm | n | Net USD | Final equity | Return | Max DD | "
                "Turnover | Avg pos. | Avg pos. % bankroll | Peak util. |",
                "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        for arm in block["arms"]:
            summary = arm["summary"]
            lines.append(
                f"| `{arm['arm']}` | {int(summary['n'])} | "
                f"{_usd(summary['net_pnl_excl_fees_usd'])} | "
                f"{_usd(summary['final_equity_usd'])} | "
                f"{_num(summary['total_return_pct'])} % | "
                f"{_usd(summary['max_drawdown_usd'])} | "
                f"{_num(summary['turnover'], 3)} | "
                f"{_usd(summary['average_position_usd'])} | "
                f"{_pct(summary['average_position_pct_bankroll'])} | "
                f"{_pct(summary['peak_utilization'])} |"
            )
        lines.append("")
    lines.extend(
        [
            "## Interpretation and limits",
            "",
            "- The model predicts per-dollar return; size is `clip(2 % × exp(0.5 z),",
            "  0.5 %, 5 %)` of bankroll, where `z` is the prediction relative to the",
            "  training prediction distribution. No evaluation month enters its own",
            "  fit.",
            "- The 5 % signal-notional cap is removed entirely. This is a capacity",
            "  assumption, not a performance finding; bankroll, token, market,",
            "  total-open and concurrency caps still apply.",
            "- `time_to_scheduled_end` is a scheduled-time condition, not a lifecycle",
            "  phase; the tape has no per-signal phase column.",
            "- These are out-of-sample historical months on one tape. No hypothesis",
            "  test, no multiplicity correction, no fee model, realised equity only.",
            "- A missing sigma uses the training median plus a missing flag; it is",
            "  never imputed forward from a future print.",
            "",
            "## Reproduce",
            "",
            "```bash",
            "uv run python scripts/copy_trade_sizing_model.py",
            "uv run python scripts/copy_trade_sizing_model.py --note-only",
            "uv run pytest tests/data/test_copy_trade_sizing_model.py -q",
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
    parser.add_argument("--event-frame", type=Path, default=BASE.DEFAULT_EVENT_FRAME)
    parser.add_argument("--membership", type=Path, default=BASE.DEFAULT_MEMBERSHIP)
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
        "copy_trade_sizing_model: "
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
    if artifact.get("registration_sha256") not in PINNED_STAGE1_TRADES_SHA256:
        raise RunnerError(
            f"artifact {args.output} carries registration digest "
            f"{artifact.get('registration_sha256')!r} != a pinned registration; "
            "refusing to render a note"
        )
    for key in ("inputs", "model", "execution", "cohort", "delays", "fees", "generated_from"):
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
        print(f"copy_trade_sizing_model: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
