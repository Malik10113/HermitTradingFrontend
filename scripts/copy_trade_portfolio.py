#!/usr/bin/env python3
"""Portfolio reporting for the registered copy-trade matrix.

Applies the metrics of :mod:`backend.data.copy_trade.portfolio` to the frozen
copy-trade matrix in
``docs/copy_trade_portfolio_preregistration_2026-12-06.json``: cohorts A and B
at the 30 s delay, sizing modes ``fixed_stake`` and ``fixed_fraction``, the
frictionless profile and the ``first_sell`` exit policy.  ``risk_to_stop`` is
part of the frozen matrix but cannot be evaluated under an exit policy that
carries no stop price; that cell is reported as ``not_applicable`` and never
simulated or zeroed.

Writes one deterministic artifact, one per-trade parquet and a research note
rendered from the artifact only.  Research only: no orders, no venue
credentials, no claim of gain.  Fees are unavailable on the tape and stay
``null``; every net figure is before fees.

Usage:
    uv run python scripts/copy_trade_portfolio.py
    uv run python scripts/copy_trade_portfolio.py --cohort A --sizing fixed_stake
    uv run python scripts/copy_trade_portfolio.py --note-only
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import math
import os
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence

import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import config
from backend.data.copy_trade import model, portfolio, sltp
from backend.data.copy_trade.sltp_contracts import ExitSpec, SizingSpec
from backend.data.factors.preregistration import preregistration_hash
from backend.data.versions import factor_data_version

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REGISTRATION = (
    ROOT / "docs" / "copy_trade_portfolio_preregistration_2026-12-06.json"
)
SIZING_REGISTRATION = (
    ROOT / "docs" / "copy_trade_sizing_sltp_preregistration_2026-12-04.json"
)
DEFAULT_EVENT_FRAME = Path(config.TRADER_TAPE_EVENTS_PATH)
DEFAULT_MEMBERSHIP = ROOT / "var" / "factors" / "walkforward_consistency.json"
DEFAULT_OUTPUT = ROOT / "var" / "factors" / "copy_trade_portfolio.json"
DEFAULT_TRADES = (
    ROOT / "var" / "factors" / "copy_trade_portfolio_trades.parquet"
)
DEFAULT_NOTE = ROOT / "var" / "factors" / "copy_trade_portfolio_note.md"

REGISTRATION_SCHEMA = "copy_trade_portfolio_preregistration_v1"
ARTIFACT_SCHEMA = "copy_trade_portfolio_v1"
#: Pinned canonical hash of the checked-in registration document.
FROZEN_REGISTRATION_SHA256 = (
    "sha256:7bb227c61090661c9dc8453a562bc7c5117f9a170f8266253df99db844531c2d"
)
#: Pinned ``data_version`` of the frozen Experiment C membership artifact, as
#: recorded in ``docs/copy_trade_feasibility_preregistration_v2_2026-12-03.json``
#: (``data.membership_artifact_data_version``).
#:
#: The panel fingerprints its own sources with the ``walk_forward_cohorts_v3``
#: builder token (tape, settlement, lifecycle, results and markets tables),
#: while ``factor_data_version()`` uses ``trader_factors_v2`` over the
#: event-frame inputs. The two version namespaces are deliberately different;
#: comparing them would reject the frozen Cohort A definition on every run.
FROZEN_MEMBERSHIP_DATA_VERSION = (
    "sha256:044734f0ce390844356a68730eaa27bbaab7e424297e50b022c01e8aca808c5a"
)
COHORTS: tuple[str, ...] = ("A", "B")
SIZING_MODES: tuple[str, ...] = (
    "fixed_stake",
    "fixed_fraction",
    "risk_to_stop",
)
#: Sizing modes the frozen ``first_sell`` exit policy can size.
EVALUABLE_SIZING_MODES: tuple[str, ...] = ("fixed_stake", "fixed_fraction")
DELAY_SECONDS = 30
PROFILE = "frictionless"
EXIT_POLICY = "first_sell"
FILL_MODEL = "wallet_only"
BASE_USD = 100_000.0
FIXED_STAKE_USD = 1_000.0
FRACTION = 0.01
RISK_FRACTION = 0.005
COHORT_B_LABEL = "hindsight set, not a tradeable selector"
NOT_APPLICABLE_REASON = "no_stop_in_exit_policy"
FEES = "null_not_available"
ARTIFACT_PATHS = {
    "json": "var/factors/copy_trade_portfolio.json",
    "trades_parquet": "var/factors/copy_trade_portfolio_trades.parquet",
    "note": "var/factors/copy_trade_portfolio_note.md",
}
TRADE_COLUMNS: tuple[str, ...] = (
    "cohort",
    "sizing_mode",
    "trade_index",
    "wallet",
    "token_id",
    "condition_code",
    "entry_ts",
    "exit_ts",
    "entry_cost_usd",
    "realized_net_usd",
    "exit_kind",
    "holding_seconds",
)
TRADE_SCHEMA: dict[str, pl.DataType] = {
    "cohort": pl.String,
    "sizing_mode": pl.String,
    "trade_index": pl.Int64,
    "wallet": pl.String,
    "token_id": pl.Int64,
    "condition_code": pl.Int64,
    "entry_ts": pl.Int64,
    "exit_ts": pl.Int64,
    "entry_cost_usd": pl.Float64,
    "realized_net_usd": pl.Float64,
    "exit_kind": pl.String,
    "holding_seconds": pl.Int64,
}


class RunnerError(ValueError):
    """A configuration or result that cannot be reported as written."""


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------


def _file_sha256(path: Path) -> str:
    """``sha256:<hex>`` over the file bytes, for a pinned input artifact."""

    return "sha256:" + hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load_sizing_registration(path: Path) -> tuple[dict[str, Any], str]:
    """Load the frozen sizing registration and pin the runner's sizing inputs.

    The runner carries the sizing constants as module defaults for the pure
    functions; this reads the registered document and fails closed if any
    constant drifted from it.  The digest is over the file bytes and is
    recorded in the artifact so a later reader can identify the exact pins.
    """

    path = Path(path)
    try:
        raw = path.read_bytes()
    except OSError as error:
        raise RunnerError(f"cannot read sizing registration {path}: {error}") from error
    try:
        spec = json.loads(raw)
    except ValueError as error:
        raise RunnerError(
            f"sizing registration {path} is not valid JSON: {error}"
        ) from error
    if not isinstance(spec, Mapping):
        raise RunnerError(f"sizing registration {path} must be a JSON object")
    sizing = spec.get("sizing")
    if not isinstance(sizing, Mapping):
        raise RunnerError(f"sizing registration {path} has no sizing block")
    caps = sizing.get("caps")
    if not isinstance(caps, Mapping):
        raise RunnerError(f"sizing registration {path} has no sizing.caps block")
    bankroll = sizing.get("bankroll")
    if not isinstance(bankroll, Mapping):
        raise RunnerError(f"sizing registration {path} has no sizing.bankroll block")
    checks = (
        ("sizing.fixed_stake_usd", sizing.get("fixed_stake_usd"), FIXED_STAKE_USD),
        ("sizing.fraction", sizing.get("fraction"), FRACTION),
        ("sizing.risk_fraction", sizing.get("risk_fraction"), RISK_FRACTION),
        (
            "sizing.caps.max_position_fraction",
            caps.get("max_position_fraction"),
            model.CAP_FRACTION,
        ),
        (
            "sizing.caps.signal_notional_fraction",
            caps.get("signal_notional_fraction"),
            model.CAP_FRACTION,
        ),
        ("sizing.caps.token_usd", caps.get("token_usd"), model.TOKEN_CAP_USD),
        ("sizing.caps.market_usd", caps.get("market_usd"), model.MARKET_CAP_USD),
        (
            "sizing.caps.total_open_cost_usd",
            caps.get("total_open_cost_usd"),
            model.TOTAL_OPEN_COST_CAP_USD,
        ),
        (
            "sizing.caps.max_concurrent_positions",
            caps.get("max_concurrent_positions"),
            model.MAX_CONCURRENT_POSITIONS,
        ),
        (
            "sizing.bankroll.base_usd",
            bankroll.get("base_usd"),
            sltp.BASE_BANKROLL_USD,
        ),
    )
    for field, actual, pinned in checks:
        try:
            matches = float(actual) == float(pinned)
        except (TypeError, ValueError):
            matches = False
        if not matches:
            raise RunnerError(
                f"sizing registration {field} is {actual!r}, "
                f"runner pins {pinned!r}"
            )
    # The study's own bankroll alias must agree with the model constant the
    # runner pins; a drift between the two would size off a different base.
    if float(model.PAPER_BANKROLL_USD) != float(sltp.BASE_BANKROLL_USD):
        raise RunnerError(
            "model.PAPER_BANKROLL_USD is "
            f"{model.PAPER_BANKROLL_USD!r} but sltp.BASE_BANKROLL_USD is "
            f"{sltp.BASE_BANKROLL_USD!r}"
        )
    baseline = spec.get("baseline")
    if not isinstance(baseline, Mapping) or baseline.get("fill_model") != FILL_MODEL:
        raise RunnerError(
            f"sizing registration baseline.fill_model must be {FILL_MODEL!r}"
        )
    return (
        {
            "fixed_stake_usd": FIXED_STAKE_USD,
            "fraction": FRACTION,
            "risk_fraction": RISK_FRACTION,
            "fill_model": FILL_MODEL,
            "caps": {
                "max_position_fraction": float(caps["max_position_fraction"]),
                "signal_notional_fraction": float(
                    caps["signal_notional_fraction"]
                ),
                "token_usd": float(caps["token_usd"]),
                "market_usd": float(caps["market_usd"]),
                "total_open_cost_usd": float(caps["total_open_cost_usd"]),
                "max_concurrent_positions": int(caps["max_concurrent_positions"]),
            },
            "bankroll": {"base_usd": float(bankroll["base_usd"])},
        },
        _file_sha256(path),
    )


def read_membership_provenance(
    path: Path, *, expected_version: str
) -> dict[str, Any]:
    """Read the membership artifact's own data version and bytes digest.

    ``prepare_cohorts`` consumes the membership file without checking its
    version, so the runner does it here. Cohort A is taken frozen from
    Experiment C, so the artifact must carry the ``data_version`` pinned in the
    Stage 1 feasibility registration. That version fingerprints the
    ``walk_forward_cohorts_v3`` panel sources and is deliberately not the
    factor input version; a rebuilt panel from other sources must fail closed
    instead of being reported as the frozen cohort. A missing or non-string
    ``data_version`` counts as stale.
    """

    path = Path(path)
    try:
        raw = path.read_bytes()
    except OSError as error:
        raise RunnerError(f"cannot read membership {path}: {error}") from error
    try:
        payload = json.loads(raw)
    except ValueError as error:
        raise RunnerError(f"membership {path} is not valid JSON: {error}") from error
    version = payload.get("data_version") if isinstance(payload, Mapping) else None
    version_text = version if isinstance(version, str) and version else None
    return {
        "membership_path": _display_path(path),
        "membership_data_version": version_text,
        "membership_expected_data_version": expected_version,
        "membership_sha256": "sha256:" + hashlib.sha256(raw).hexdigest(),
        "membership_stale": version_text != expected_version,
    }


def load_registration(path: Path) -> tuple[dict[str, Any], str]:
    """Load the frozen registration and verify its canonical hash.

    The hash is checked first: a document whose canonical form differs from the
    pinned digest is not this study, whatever it says about itself.
    """

    path = Path(path)
    try:
        spec = json.loads(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise RunnerError(f"cannot read registration {path}: {error}") from error
    except ValueError as error:
        raise RunnerError(f"registration {path} is not valid JSON: {error}") from error
    if not isinstance(spec, dict):
        raise RunnerError(f"registration {path} must be a JSON object")
    try:
        digest = "sha256:" + preregistration_hash(spec)
    except (TypeError, ValueError) as error:
        raise RunnerError(
            f"registration {path} cannot be canonicalised: {error}"
        ) from error
    if digest != FROZEN_REGISTRATION_SHA256:
        raise RunnerError(
            f"registration hash mismatch at {path}: "
            f"{digest} != {FROZEN_REGISTRATION_SHA256}"
        )
    validate_registration(spec)
    return spec, digest


def validate_registration(spec: Mapping[str, Any]) -> None:
    """Reject any registration that is not the frozen portfolio matrix."""

    if spec.get("schema") != REGISTRATION_SCHEMA:
        raise RunnerError(
            f"registration schema must be {REGISTRATION_SCHEMA!r}, "
            f"got {spec.get('schema')!r}"
        )
    if spec.get("status") != "frozen":
        raise RunnerError("registration status must be 'frozen'")
    capital = spec.get("capital")
    if not isinstance(capital, Mapping):
        raise RunnerError("registration capital block is required")
    if float(capital.get("base_usd", math.nan)) != BASE_USD:
        raise RunnerError(
            f"registration capital.base_usd must be {BASE_USD}, "
            f"got {capital.get('base_usd')!r}"
        )
    if capital.get("basis") != "closed_trade_realized_net_pnl_only":
        raise RunnerError("registration capital.basis changed")
    if capital.get("open_positions_marked") is not False:
        raise RunnerError("registration must not mark open positions")
    matrix = spec.get("matrix")
    if not isinstance(matrix, Mapping):
        raise RunnerError("registration matrix block is required")
    if tuple(matrix.get("cohorts", ())) != COHORTS:
        raise RunnerError("registration matrix.cohorts changed")
    if tuple(matrix.get("sizing_modes", ())) != SIZING_MODES:
        raise RunnerError("registration matrix.sizing_modes changed")
    if int(matrix.get("delay_seconds", -1)) != DELAY_SECONDS:
        raise RunnerError("registration matrix.delay_seconds changed")
    if matrix.get("profile") != PROFILE:
        raise RunnerError("registration matrix.profile changed")
    if matrix.get("exit_policy") != EXIT_POLICY:
        raise RunnerError("registration matrix.exit_policy changed")
    if spec.get("fees") != FEES:
        raise RunnerError("registration fees must stay 'null_not_available'")
    if spec.get("unresolved_policy") != "counted_with_zero_net":
        raise RunnerError("registration unresolved_policy changed")
    if spec.get("empty_day_policy") != "omit_dates_without_exits":
        raise RunnerError("registration empty_day_policy changed")
    if spec.get("tie_break") != "(exit_ts, wallet, token_id)":
        raise RunnerError("registration tie_break changed")


# ---------------------------------------------------------------------------
# Simulation
# ---------------------------------------------------------------------------


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


_SLTP: Any = None


def _sltp():
    """The sizing/SLTP study module, loaded on first simulation only."""

    global _SLTP
    if _SLTP is None:
        _SLTP = _load_module(
            "htf_portfolio_sltp", ROOT / "scripts" / "copy_trade_sizing_sltp.py"
        )
    return _SLTP


def prepare_cohorts(*, event_frame: Path, membership: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    """Load the two copy cohorts through the frozen study's loader."""

    return _sltp().load_cohorts(
        event_frame=Path(event_frame), membership_path=Path(membership)
    )


def cell_trades(
    cohort: Any,
    sizing_mode: str,
    *,
    delay_s: int = DELAY_SECONDS,
    sizing: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Run one ``(cohort, sizing)`` cell and return its resolved trade rows.

    Every sizing input, including the position-percent and signal-notional
    caps, is taken from the loaded registration; the dataclass defaults are
    never relied on.  A caller that omits ``sizing`` gets the pinned
    registration, so the caps cannot silently drift.
    """

    if sizing_mode not in EVALUABLE_SIZING_MODES:
        raise RunnerError(
            f"sizing mode {sizing_mode!r} is not evaluable under the frozen "
            f"{EXIT_POLICY!r} exit policy"
        )
    if sizing is None:
        sizing, _ = load_sizing_registration(SIZING_REGISTRATION)
    caps = sizing["caps"]
    cohort.prints.reset()
    result = sltp.simulate(
        signals=cohort.signal_frame,
        prints=cohort.prints,
        sells=cohort.sells,
        price_paths=cohort.paths,
        sizing=SizingSpec(
            mode=sizing_mode,
            fixed_stake_usd=float(sizing["fixed_stake_usd"]),
            fraction=float(sizing["fraction"]),
            risk_fraction=float(sizing["risk_fraction"]),
            max_position_fraction=float(caps["max_position_fraction"]),
            signal_notional_fraction=float(caps["signal_notional_fraction"]),
        ),
        exit_spec=ExitSpec(
            stop_bps=None, take_bps=None, fill_model=FILL_MODEL
        ),
        delay_s=int(delay_s),
        profiles=(PROFILE,),
        collect_trades=True,
    )
    return trade_rows(str(cohort.cohort_id), sizing_mode, result)


def trade_rows(
    cohort_id: str,
    sizing_mode: str,
    result: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """Merge the profile net into every engine trade, failing closed on gaps.

    An unresolved exit books zero net by the frozen policy; every other exit
    must carry a closed net row.  A missing net is never reported as zero.
    """

    trades = result.get("trades")
    if not isinstance(trades, list):
        raise RunnerError(
            f"{cohort_id}/{sizing_mode}: simulation returned no trade list "
            "(collect_trades=True was not honoured)"
        )
    profiles = result.get("profiles")
    block = profiles.get(PROFILE) if isinstance(profiles, Mapping) else None
    if not isinstance(block, Mapping) or "_trade_rows" not in block:
        raise RunnerError(
            f"{cohort_id}/{sizing_mode}: simulation result has no "
            f"profiles.{PROFILE}._trade_rows; refusing to invent a realised net"
        )
    net_rows = block["_trade_rows"]
    if not isinstance(net_rows, Mapping):
        raise RunnerError(
            f"{cohort_id}/{sizing_mode}: profiles.{PROFILE}._trade_rows is not a mapping"
        )

    rows: list[dict[str, Any]] = []
    for trade in trades:
        index = int(trade["trade_index"])
        kind = str(trade["exit_kind"])
        if kind == portfolio.UNRESOLVED:
            net = 0.0
        else:
            bucket = net_rows.get(index)
            if not isinstance(bucket, Mapping) or not int(bucket.get("closed", 0)):
                raise RunnerError(
                    f"{cohort_id}/{sizing_mode}: trade {index} ({kind}) has no "
                    "closed net row; refusing to invent one"
                )
            net = float(bucket["net"])
        rows.append(
            {
                "cohort": str(cohort_id),
                "sizing_mode": str(sizing_mode),
                "trade_index": index,
                "wallet": str(trade["wallet"]),
                "token_id": int(trade["token_id"]),
                "condition_code": int(trade["condition_code"]),
                "entry_ts": int(trade["entry_ts"]),
                "exit_ts": int(trade["exit_ts"]),
                "entry_cost_usd": float(trade["entry_cost_usd"]),
                "realized_net_usd": net,
                "exit_kind": kind,
                "holding_seconds": int(trade["holding_seconds"]),
            }
        )
    return rows


# ---------------------------------------------------------------------------
# Artifact
# ---------------------------------------------------------------------------


def build_artifact(
    *,
    registration: Mapping[str, Any],
    registration_sha256: str,
    cohorts: Sequence[str],
    sizing_modes: Sequence[str],
    rows_by_cell: Mapping[tuple[str, str], Sequence[Mapping[str, Any]]],
    generated_from: Mapping[str, Any],
) -> dict[str, Any]:
    """Assemble the canonical artifact from the resolved cell trades."""

    capital = registration["capital"]
    base_usd = float(capital["base_usd"])
    cells: list[dict[str, Any]] = []
    for cohort_id in cohorts:
        for sizing_mode in sizing_modes:
            if sizing_mode not in EVALUABLE_SIZING_MODES:
                cells.append(
                    {
                        "cohort": str(cohort_id),
                        "sizing_mode": str(sizing_mode),
                        "status": "not_applicable",
                        "reason": NOT_APPLICABLE_REASON,
                        "summary": None,
                        "daily_returns": None,
                        "equity_curve": None,
                        "drawdown": None,
                        "utilisation": None,
                        "concurrency": None,
                    }
                )
                continue
            report = portfolio.build_report(
                rows_by_cell[(cohort_id, sizing_mode)], base_usd=base_usd
            )
            cells.append(
                {
                    "cohort": str(cohort_id),
                    "sizing_mode": str(sizing_mode),
                    "status": "ok",
                    "reason": None,
                    "summary": report["summary"],
                    "daily_returns": report["daily_returns"],
                    "equity_curve": report["equity_curve"],
                    "drawdown": report["drawdown"],
                    "utilisation": report["utilisation"],
                    "concurrency": report["concurrency"],
                }
            )
    return {
        "schema": ARTIFACT_SCHEMA,
        "registration_sha256": str(registration_sha256),
        "generated_from": dict(generated_from),
        "capital": {
            "base_usd": base_usd,
            "basis": str(capital["basis"]),
            "open_positions_marked": bool(capital["open_positions_marked"]),
        },
        "matrix": {
            "delay_seconds": int(registration["matrix"]["delay_seconds"]),
            "profile": str(registration["matrix"]["profile"]),
            "exit_policy": str(registration["matrix"]["exit_policy"]),
        },
        "cells": cells,
        "fees": FEES,
    }


def _clean(value: Any) -> Any:
    """Make a value canonical-JSON safe: finite, rounded, recursively."""

    if isinstance(value, dict):
        return {str(key): _clean(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(item) for item in value]
    if isinstance(value, bool) or value is None or isinstance(value, str):
        return value
    if hasattr(value, "item") and not isinstance(value, (int, float)):
        return _clean(value.item())
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        rounded = round(value, 6)
        return 0.0 if rounded == 0 else rounded
    return value


def sort_trade_rows(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Frozen row order: cohort, sizing mode, exit, wallet, token."""

    ordered = sorted(
        rows,
        key=lambda row: (
            str(row["cohort"]),
            str(row["sizing_mode"]),
            int(row["exit_ts"]),
            str(row["wallet"]),
            int(row["token_id"]),
            int(row["trade_index"]),
        ),
    )
    return [dict(row) for row in ordered]


def trade_frame(rows: Sequence[Mapping[str, Any]]) -> pl.DataFrame:
    """Typed frame in the frozen column order."""

    ordered = sort_trade_rows(rows)
    if not ordered:
        return pl.DataFrame(schema=TRADE_SCHEMA)
    data = {name: [row[name] for row in ordered] for name in TRADE_COLUMNS}
    return pl.DataFrame(data, schema=TRADE_SCHEMA)


# ---------------------------------------------------------------------------
# IO
# ---------------------------------------------------------------------------


def _atomic_write_text(path: Path, text: str) -> None:
    path = _resolve_output(path, label="text output")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


def code_version() -> str:
    """Git SHA of the running checkout, or ``"unknown"`` outside a repo."""

    return config.code_version()


def _display_path(path: Path) -> str:
    candidate = Path(path)
    try:
        return candidate.relative_to(ROOT).as_posix()
    except ValueError:
        return candidate.name


def _resolve_output(path: Path, *, label: str) -> Path:
    """Resolve a generated-artifact path and require it under ``<repo>/var/``.

    Every writer funnels through this guard: a run must never overwrite a
    tracked document or anything outside the ignored ``var/`` tree.  The check
    happens before a temporary file is created.
    """

    resolved = Path(path).resolve()
    var_root = (ROOT / "var").resolve()
    try:
        resolved.relative_to(var_root)
    except ValueError as error:
        raise RunnerError(
            f"{label} {path} resolves to {resolved}, outside {var_root}; "
            "generated artifacts must be written under var/"
        ) from error
    return resolved


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    _atomic_write_text(
        path,
        json.dumps(
            _clean(payload),
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        + "\n",
    )


def _atomic_write_parquet(path: Path, frame: pl.DataFrame) -> None:
    path = _resolve_output(path, label="parquet output")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    frame.write_parquet(temporary)
    os.replace(temporary, path)


# ---------------------------------------------------------------------------
# Note
# ---------------------------------------------------------------------------


def _usd(value: Any) -> str:
    if value is None:
        return "n/a"
    return f"{float(value):,.2f}"


def _pct(value: Any) -> str:
    if value is None:
        return "n/a"
    return f"{float(value):.2f} %"


def _fraction_pct(value: Any) -> str:
    if value is None:
        return "n/a"
    return f"{float(value) * 100.0:.2f} %"


def _best_worst(daily: Sequence[Mapping[str, Any]]) -> tuple[float | None, float | None]:
    values = [
        float(row["return_pct"])
        for row in daily
        if row.get("return_pct") is not None
    ]
    if not values:
        return None, None
    return max(values), min(values)


def render_note(artifact: Mapping[str, Any]) -> str:
    """Deterministic research note rendered from the artifact only."""

    capital = artifact["capital"]
    matrix = artifact["matrix"]
    generated = artifact["generated_from"]
    hash_token = str(artifact["registration_sha256"])
    data_version = str(generated["factor_data_version"])
    membership_stale = bool(generated["membership_stale"])
    membership_version = str(generated["membership_data_version"])
    membership_expected = str(generated["membership_expected_data_version"])
    sizing = generated["sizing"]
    lines: list[str] = [
        "# Copy-trade portfolio reporting (2026-12-06)",
        "",
        "> Historical simulation output. Diagnostic only: this note makes no",
        "> claim of gain and is not a recommendation. No order was placed, no",
        "> venue credential was used and no fund moved.",
        "",
        f"- Registration SHA-256 (canonical identity): `{hash_token}`",
        f"- Data version: `{data_version}` (SHA-256 over the factor inputs)",
        f"- Code version: `{generated['code_version']}`",
        f"- Event frame: `{generated['event_frame_path']}`",
        f"- Membership: `{generated['membership_path']}`",
        f"- Membership data version: "
        f"`{membership_version}` "
        f"(file SHA-256 `{generated['membership_sha256']}`)",
        f"- Frozen Stage 1 membership version: `{membership_expected}`",
        "- Membership equals the frozen Stage 1 artifact: "
        + (
            "**no** — the artifact is not the pre-registered Cohort A "
            "definition; its cells are flagged `membership_stale` and must "
            "not be read as the frozen study."
            if membership_stale
            else "yes — the artifact is the pre-registered Cohort A definition."
        ),
        "- The membership version fingerprints the Experiment C panel "
        "(`walk_forward_cohorts_v3`) and deliberately differs from the factor "
        "data version above, which fingerprints the event-frame inputs "
        "(`trader_factors_v2`); the Stage 1 feasibility registration records "
        "that difference.",
        f"- Capital: {_usd(capital['base_usd'])} USD, realised only "
        f"(`{capital['basis']}`); open positions are "
        f"{'marked' if capital['open_positions_marked'] else 'never marked'}.",
        f"- Sizing pins: fixed stake {_usd(sizing['fixed_stake_usd'])} USD, "
        f"fraction {float(sizing['fraction']) * 100.0:.2f} % of bankroll, "
        f"risk fraction {float(sizing['risk_fraction']) * 100.0:.2f} %, fill "
        f"model `{sizing['fill_model']}` (registration SHA-256 "
        f"`{generated['sizing_registration_sha256']}`).",
        f"- Cap pins: max position "
        f"{_fraction_pct(sizing['caps']['max_position_fraction'])} of bankroll, "
        f"signal notional "
        f"{_fraction_pct(sizing['caps']['signal_notional_fraction'])} of the "
        f"signal's notional, token {_usd(sizing['caps']['token_usd'])} USD, "
        f"market {_usd(sizing['caps']['market_usd'])} USD, total open cost "
        f"{_usd(sizing['caps']['total_open_cost_usd'])} USD, max concurrent "
        f"positions {int(sizing['caps']['max_concurrent_positions'])}, bankroll "
        f"{_usd(sizing['bankroll']['base_usd'])} USD.",
        f"- Matrix: delay {int(matrix['delay_seconds'])} s, profile "
        f"`{matrix['profile']}`, exit policy `{matrix['exit_policy']}`.",
        f"- Fees: `{artifact['fees']}`. The tape has no fee column, so every",
        "  figure is before fees and is never shown as net of fees.",
        "",
        "## Metric definitions and denominators",
        "",
        "- Equity at an exit timestamp is the base capital plus the cumulative",
        "  realised net of every exit at or before that timestamp. An unresolved",
        "  exit books zero net and still closes its position.",
        "- Total return is the realised net divided by the base capital.",
        "- Max drawdown is measured against the base capital and against the",
        "  running peak equity, in USD and as a percentage of each denominator.",
        "- Utilisation is the summed entry cost of open positions divided by the",
        "  realised equity at that same timestamp, sampled at every entry and",
        "  exit event tick (not only at exits). Equity is flat across an entry",
        "  tick; open cost is the state after all events at the tick. The",
        "  time-weighted mean weights each interval between event timestamps by",
        "  its duration.",
        "- An interval whose equity is zero or negative is excluded from both",
        "  the numerator and the denominator of the time-weighted mean, because",
        "  the ratio is undefined there; the number of excluded intervals is",
        "  reported as `intervals_skipped_nonpositive_equity`.",
        "- Concurrency counts open positions after all events at a timestamp",
        "  (exits are applied before entries when timestamps tie).",
        "- A daily row exists only for a UTC date with at least one exit; its",
        "  return is that date's realised net divided by the date's start",
        "  equity. Dates without exits are omitted, never interpolated.",
        "",
        "## Results",
        "",
    ]

    for cell in artifact["cells"]:
        cohort_id = str(cell["cohort"])
        sizing_mode = str(cell["sizing_mode"])
        suffix = f" — {COHORT_B_LABEL}" if cohort_id == "B" else ""
        lines.extend([f"### Cohort {cohort_id} — {sizing_mode}{suffix}", ""])
        if cell["status"] != "ok":
            lines.extend(
                [
                    f"Status `{cell['status']}`, reason `{cell['reason']}`.",
                    "",
                    "The frozen `first_sell` exit policy carries no stop price, so",
                    "`backend/data/copy_trade/sizing.py` returns `invalid_risk` for",
                    "`risk_to_stop`. The cell is not simulated and no zero PnL is",
                    "reported.",
                    "",
                ]
            )
            continue
        summary = cell["summary"]
        daily = cell["daily_returns"] or []
        best, worst = _best_worst(daily)
        lines.extend(
            [
                "| Metric | Value |",
                "| --- | --- |",
                f"| Trades | {int(summary['n_trades'])} |",
                f"| Unresolved exits | {int(summary['n_unresolved'])} |",
                f"| Final equity (USD) | {_usd(summary['final_equity_usd'])} |",
                f"| Total return (% of base) | {_pct(summary['total_return_pct'])} |",
                f"| Max drawdown (USD) | {_usd(summary['max_drawdown_usd'])} |",
                f"| Max drawdown (% of base) | {_pct(summary['max_drawdown_pct_base'])} |",
                f"| Max drawdown (% of peak) | {_pct(summary['max_drawdown_pct_peak'])} |",
                f"| Peak utilisation | {_fraction_pct(summary['peak_utilization'])} |",
                "| Time-weighted mean utilisation | "
                f"{_fraction_pct(summary['time_weighted_mean_utilization'])} |",
                "| Intervals skipped (equity <= 0) | "
                f"{int(summary['intervals_skipped_nonpositive_equity'])} |",
                f"| Peak concurrent positions | {int(summary['peak_open_positions'])} |",
                f"| Daily rows (UTC dates with exits) | {int(summary['n_daily_rows'])} |",
                f"| Best day return | {_pct(best)} |",
                f"| Worst day return | {_pct(worst)} |",
                "",
            ]
        )

    stale_lines = (
        [
            "- Membership provenance: the membership artifact does not carry",
            "  the frozen Experiment C data version pinned by the Stage 1",
            "  feasibility registration, so the cohorts are not the",
            "  pre-registered Cohort A definition; the cells are flagged",
            "  `membership_stale`.",
        ]
        if membership_stale
        else []
    )
    lines.extend(
        [
            "## Limitations",
            "",
            "- Equity is realised only: open positions are never marked, so the",
            "  final equity is the base capital plus realised net.",
            "- An unresolved exit books zero net by the frozen policy; it is",
            "  counted as a trade and never reported as a gain or a loss.",
            "- Fees are not available on the tape and stay `null`; every figure is",
            "  before fees.",
            "- Daily rows cover dates with exits only; a date without an exit has",
            "  no row and no return.",
            *stale_lines,
            "- Cohort B is a "
            + COHORT_B_LABEL
            + " and is never pooled with cohort A.",
            "- Metrics are exit-point and event-tick observations of a historical",
            "  simulation; they are not a forecast and not a recommendation.",
            "",
            "## Reproduce",
            "",
            "```bash",
            "uv run python scripts/copy_trade_portfolio.py",
            "uv run python scripts/copy_trade_portfolio.py --note-only",
            "uv run pytest tests/data/test_copy_trade_portfolio_runner.py -q",
            "```",
            "",
        ]
    )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Portfolio reporting for the frozen copy-trade matrix "
            "(A/B, 30 s, frictionless, first_sell)."
        )
    )
    parser.add_argument(
        "--cohort",
        action="append",
        choices=COHORTS,
        dest="cohorts",
        metavar="A|B",
        help="cohort to report; repeatable, default both",
    )
    parser.add_argument(
        "--sizing",
        action="append",
        choices=SIZING_MODES,
        dest="sizing",
        metavar="fixed_stake|fixed_fraction|risk_to_stop",
        help="sizing mode; repeatable, default all (risk_to_stop is not_applicable)",
    )
    parser.add_argument(
        "--event-frame", type=Path, default=DEFAULT_EVENT_FRAME
    )
    parser.add_argument("--membership", type=Path, default=DEFAULT_MEMBERSHIP)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--trades-output", type=Path, default=DEFAULT_TRADES)
    parser.add_argument("--note", type=Path, default=DEFAULT_NOTE)
    parser.add_argument(
        "--allow-stale-membership",
        action="store_true",
        help=(
            "report even when the membership artifact's data_version differs "
            "from the frozen Experiment C version pinned by the Stage 1 "
            "feasibility registration; the artifact and note record "
            "membership_stale=true"
        ),
    )
    parser.add_argument(
        "--note-only",
        action="store_true",
        help="re-render the note from an existing artifact; reads no data",
    )
    return parser.parse_args(argv)


def _selected(requested: Sequence[str] | None, allowed: Sequence[str]) -> list[str]:
    if not requested:
        return list(allowed)
    selected = [value for value in allowed if value in set(requested)]
    if not selected:
        raise RunnerError(f"no known value in {sorted(set(requested))}")
    return selected


def write_trades(path: Path, rows: Sequence[Mapping[str, Any]]) -> None:
    _atomic_write_parquet(path, trade_frame(rows))


def run(args: argparse.Namespace) -> int:
    # Guard every output before reading data or simulating: a rejected path
    # must fail before any temporary file exists.
    for path, label in (
        (args.output, "artifact output"),
        (args.trades_output, "trades output"),
        (args.note, "note output"),
    ):
        _resolve_output(path, label=label)

    spec, digest = load_registration(DEFAULT_REGISTRATION)
    sizing, sizing_sha = load_sizing_registration(SIZING_REGISTRATION)
    factor_version = factor_data_version()
    membership = read_membership_provenance(
        args.membership, expected_version=FROZEN_MEMBERSHIP_DATA_VERSION
    )
    if membership["membership_stale"] and not args.allow_stale_membership:
        raise RunnerError(
            "membership "
            f"{membership['membership_path']} carries data_version "
            f"{membership['membership_data_version']!r} but the frozen "
            "Experiment C artifact recorded in the Stage 1 feasibility "
            f"registration is {FROZEN_MEMBERSHIP_DATA_VERSION!r}; restore the "
            "frozen artifact, or pass --allow-stale-membership to report it "
            "with membership_stale=true"
        )
    cohorts_selected = _selected(args.cohorts, COHORTS)
    modes_selected = _selected(args.sizing, SIZING_MODES)

    rows_by_cell: dict[tuple[str, str], list[dict[str, Any]]] = {}
    all_rows: list[dict[str, Any]] = []
    cohorts, _counts = prepare_cohorts(
        event_frame=args.event_frame, membership=args.membership
    )
    delay_s = int(spec["matrix"]["delay_seconds"])
    for cohort_id in cohorts_selected:
        cohort = cohorts[cohort_id]
        for sizing_mode in modes_selected:
            if sizing_mode not in EVALUABLE_SIZING_MODES:
                print(
                    f"  {cohort_id} {sizing_mode}: not_applicable "
                    f"({NOT_APPLICABLE_REASON})",
                    file=sys.stderr,
                    flush=True,
                )
                continue
            rows = cell_trades(cohort, sizing_mode, delay_s=delay_s, sizing=sizing)
            rows_by_cell[(cohort_id, sizing_mode)] = rows
            all_rows.extend(rows)
            print(
                f"  {cohort_id} {sizing_mode}: {len(rows)} trades",
                file=sys.stderr,
                flush=True,
            )

    artifact = build_artifact(
        registration=spec,
        registration_sha256=digest,
        cohorts=cohorts_selected,
        sizing_modes=modes_selected,
        rows_by_cell=rows_by_cell,
        generated_from={
            "code_version": code_version(),
            "factor_data_version": factor_version,
            "event_frame_path": _display_path(args.event_frame),
            "registration_sha256": digest,
            "sizing": sizing,
            "sizing_registration_sha256": sizing_sha,
            **membership,
        },
    )
    payload = _clean(artifact)
    _atomic_write_json(args.output, payload)
    write_trades(args.trades_output, all_rows)
    _atomic_write_text(args.note, render_note(payload))

    evaluable = sum(1 for cell in payload["cells"] if cell["status"] == "ok")
    print(
        f"wrote {evaluable} evaluable cell(s) and "
        f"{len(payload['cells']) - evaluable} not_applicable cell(s); "
        f"{len(all_rows)} trade row(s)",
        file=sys.stderr,
        flush=True,
    )
    return 0


def note_only(args: argparse.Namespace) -> int:
    _resolve_output(args.note, label="note output")
    try:
        artifact = json.loads(Path(args.output).read_text(encoding="utf-8"))
    except OSError as error:
        raise RunnerError(f"cannot read artifact {args.output}: {error}") from error
    except ValueError as error:
        raise RunnerError(f"artifact {args.output} is not valid JSON: {error}") from error
    if not isinstance(artifact, Mapping) or artifact.get("schema") != ARTIFACT_SCHEMA:
        schema = artifact.get("schema") if isinstance(artifact, Mapping) else None
        raise RunnerError(
            f"artifact {args.output} has schema {schema!r}, "
            f"expected {ARTIFACT_SCHEMA!r}"
        )
    digest = artifact.get("registration_sha256")
    if digest != FROZEN_REGISTRATION_SHA256:
        raise RunnerError(
            f"artifact {args.output} carries registration digest {digest!r} "
            f"!= frozen {FROZEN_REGISTRATION_SHA256}; refusing to render a note"
        )
    generated = artifact.get("generated_from")
    required = (
        "code_version",
        "factor_data_version",
        "event_frame_path",
        "membership_path",
        "membership_data_version",
        "membership_expected_data_version",
        "membership_sha256",
        "membership_stale",
        "registration_sha256",
        "sizing",
        "sizing_registration_sha256",
    )
    if not isinstance(generated, Mapping) or any(
        key not in generated for key in required
    ):
        raise RunnerError(
            f"artifact {args.output} has no complete generated_from provenance "
            f"block ({', '.join(required)}); refusing to render a note"
        )
    sizing = generated.get("sizing")
    if (
        not isinstance(sizing, Mapping)
        or not isinstance(sizing.get("caps"), Mapping)
        or not isinstance(sizing.get("bankroll"), Mapping)
    ):
        raise RunnerError(
            f"artifact {args.output} has no complete sizing provenance block "
            "(sizing.caps, sizing.bankroll); refusing to render a note"
        )
    _atomic_write_text(args.note, render_note(artifact))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        if args.note_only:
            return note_only(args)
        return run(args)
    except RunnerError as error:
        print(f"copy_trade_portfolio: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
