#!/usr/bin/env python3
"""Stop-only policies v2: risk-to-stop sizing and the full metric set.

Fourteen frozen policies (two wallet anchors x four fixed-stake stops x three
risk-to-stop stops), common-entry intersection across all of them, and the
stop/take handoff metric set on that common set. Deterministic artifact plus a
note rendered from it.

Diagnostic only: no order, no venue credential, no profitability,
effectiveness or tradeability claim. Fees are unavailable and stay ``null``.

Usage:
    uv run python scripts/copy_trade_stop_policy_v2.py
    uv run python scripts/copy_trade_stop_policy_v2.py --note-only
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import config
from backend.data.copy_trade.research import policy_common
from backend.data.copy_trade.research.fmt import usd_or_na
from backend.data.copy_trade.stop_policy import (
    common_entry,
    run_policy,
    summarise_policy,
)
from backend.data.factors.preregistration import preregistration_hash
from backend.data.versions import factor_data_version

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REGISTRATION = (
    ROOT / "docs" / "copy_trade_stop_policy_v2_preregistration_2026-12-06.json"
)
DEFAULT_OUTPUT = ROOT / "var" / "factors" / "copy_trade_stop_policy_v2.json"
DEFAULT_NOTE = ROOT / "var" / "factors" / "copy_trade_stop_policy_v2_note.md"

REGISTRATION_SCHEMA = "copy_trade_stop_policy_preregistration_v2"
ARTIFACT_SCHEMA = "copy_trade_stop_policy_v2"
FROZEN_REGISTRATION_SHA256 = (
    "sha256:8ad0dcdf4847ca10c1900ee0291edcf66183d92731d14c64a3ea94b34a92dda6"
)
REQUIRED_POLICIES = 14


class RunnerError(RuntimeError):
    """A pinned input or registered rule did not hold."""


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


#: Reuse the v1 script's I/O helpers and the Stage 4 cohort plumbing.
BASE = _load_module(
    "htf_stop_policy_v1", ROOT / "scripts" / "copy_trade_stop_policy.py"
)
EXIT = BASE.EXIT
_clean = BASE._clean
_atomic_write_json = BASE._atomic_write_json
_atomic_write_text = BASE._atomic_write_text
_resolve_output = policy_common.resolve_output
_display_path = policy_common.display_path
_sha256_file = policy_common.sha256_file_prefixed
_prefixed = policy_common.prefixed_digest
_membership_version = policy_common.membership_version


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------


def load_registration(path: Path) -> tuple[dict[str, Any], str]:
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
    digest = _prefixed(preregistration_hash(spec))
    if digest != FROZEN_REGISTRATION_SHA256:
        raise RunnerError(
            f"registration hash mismatch for {_display_path(Path(path))}: "
            f"{digest!r} != pinned {FROZEN_REGISTRATION_SHA256!r}"
        )
    policies = spec.get("policies")
    if not isinstance(policies, list) or len(policies) != REQUIRED_POLICIES:
        raise RunnerError(
            f"registration must freeze exactly {REQUIRED_POLICIES} policies"
        )
    ids = [str(policy.get("id")) for policy in policies]
    if len(set(ids)) != len(ids):
        raise RunnerError(f"registration has duplicate policy ids: {ids}")
    execution = spec.get("execution")
    if not isinstance(execution, Mapping):
        raise RunnerError("registration has no execution block")
    if execution.get("profile") != "conservative":
        raise RunnerError("only the Conservative profile is registered")
    if execution.get("fill_model") != "first_fill_past":
        raise RunnerError("only first_fill_past is registered")
    if execution.get("take_bps") is not None:
        raise RunnerError("the study is stop-only; take_bps must be null")
    for policy in policies:
        if policy.get("sizing_mode") not in ("fixed_stake", "risk_to_stop"):
            raise RunnerError(f"unknown sizing mode in {policy!r}")
        if policy["sizing_mode"] == "risk_to_stop" and policy.get("stop_bps") is None:
            raise RunnerError(f"risk_to_stop policy without a stop: {policy!r}")
    return spec, digest


# ---------------------------------------------------------------------------
# Study
# ---------------------------------------------------------------------------


def _deltas(
    summaries: Mapping[str, Mapping[str, Any]], policies: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    by_key = {
        (str(p["sizing_mode"]), str(p["wallet_exit_policy"]), p.get("stop_bps")): str(
            p["id"]
        )
        for p in policies
    }
    out: dict[str, Any] = {}
    for policy in policies:
        policy_id = str(policy["id"])
        summary = summaries[policy_id]
        if policy["sizing_mode"] == "risk_to_stop":
            control_id = by_key.get(("fixed_stake", str(policy["wallet_exit_policy"]), policy.get("stop_bps")))
            kind = "risk_vs_fixed_same_stop"
        elif policy.get("stop_bps") is not None:
            control_id = by_key.get(("fixed_stake", str(policy["wallet_exit_policy"]), None))
            kind = "stop_vs_no_stop"
        else:
            out[policy_id] = None
            continue
        if control_id is None:
            out[policy_id] = None
            continue
        control = summaries[control_id]
        out[policy_id] = {
            "kind": kind,
            "control": control_id,
            "net_pnl_usd": (
                summary["net_pnl_excl_fees_usd"] - control["net_pnl_excl_fees_usd"]
            ),
            "max_drawdown_usd": (
                None
                if summary["max_drawdown_usd"] is None
                or control["max_drawdown_usd"] is None
                else summary["max_drawdown_usd"] - control["max_drawdown_usd"]
            ),
            "average_position_usd": (
                None
                if summary["average_position_usd"] is None
                or control["average_position_usd"] is None
                else summary["average_position_usd"] - control["average_position_usd"]
            ),
            "peak_utilization": (
                None
                if summary["peak_utilization"] is None
                or control["peak_utilization"] is None
                else summary["peak_utilization"] - control["peak_utilization"]
            ),
        }
    return out


def build_artifact(
    *,
    spec: Mapping[str, Any],
    digest: str,
    event_frame: Path,
    membership: Path,
    cohorts: Mapping[str, Any],
    data_counts: Mapping[str, Any],
) -> dict[str, Any]:
    execution = spec["execution"]
    base_usd = float(execution["base_capital_usd"])
    fixed_stake = float(execution["fixed_stake_usd"])
    risk_fraction = float(execution["risk_fraction"])
    policies = [dict(policy) for policy in spec["policies"]]
    delays = [int(value) for value in spec["delays_seconds"]]
    cohort_spec = spec["cohorts"]

    cohort_blocks: dict[str, Any] = {}
    for cohort_id in ("A", "B"):
        cohort = cohorts[cohort_id]
        events, diagnostics = EXIT.load_inventory_events(
            event_frame=event_frame,
            signals=cohort.signals,
            wallets=cohort.wallets,
        )
        positions = EXIT.wallet_position_list(cohort.signals, events)
        delay_blocks: list[dict[str, Any]] = []
        for delay in delays:
            rows_by_policy: dict[str, list[dict[str, Any]]] = {}
            counters_by_policy: dict[str, dict[str, Any]] = {}
            for policy in policies:
                policy_id = str(policy["id"])
                rows, counters = run_policy(
                    cohort,
                    delay,
                    policy,
                    positions,
                    fixed_stake_usd=fixed_stake,
                    risk_fraction=risk_fraction,
                )
                rows_by_policy[policy_id] = rows
                counters_by_policy[policy_id] = counters
                print(
                    f"  {cohort_id} {delay}s {policy_id}: {len(rows)} filled",
                    file=sys.stderr,
                    flush=True,
                )
            common = common_entry(rows_by_policy)
            summaries = {
                str(policy["id"]): summarise_policy(
                    common["rows"][str(policy["id"])],
                    policy,
                    base_usd=base_usd,
                    counters=counters_by_policy[str(policy["id"])],
                )
                for policy in policies
            }
            delay_blocks.append(
                {
                    "delay_seconds": delay,
                    "common_n": int(common["common_n"]),
                    "deltas": _deltas(summaries, policies),
                    "policies": [summaries[str(p["id"])] for p in policies],
                    "entry_sample": {
                        str(p["id"]): {
                            "n": len(rows_by_policy[str(p["id"])]),
                            "counters": dict(counters_by_policy[str(p["id"])]),
                        }
                        for p in policies
                    },
                }
            )
        cohort_blocks[cohort_id] = {
            "role": cohort_spec[cohort_id]["role"],
            "label": cohort_spec[cohort_id]["label"],
            "inventory": dict(diagnostics),
            "delays": delay_blocks,
        }

    return {
        "schema": ARTIFACT_SCHEMA,
        "registration_sha256": digest,
        "supersedes": dict(spec["supersedes"]),
        "inputs": {
            "event_frame": _display_path(event_frame),
            "event_frame_sha256": _sha256_file(event_frame),
            "membership": _display_path(membership),
            "membership_sha256": _sha256_file(membership),
            "membership_data_version": _membership_version(membership),
            "factor_data_version": factor_data_version(),
            "data_counts": dict(data_counts),
        },
        "execution": {
            "profile": execution["profile"],
            "fill_model": execution["fill_model"],
            "take_bps": execution["take_bps"],
            "position_policy": execution["position_policy"],
            "base_capital_usd": base_usd,
            "fixed_stake_usd": fixed_stake,
            "risk_fraction": risk_fraction,
            "caps": dict(execution["caps"]),
        },
        "comparison": dict(spec["comparison"]),
        "cohorts": cohort_blocks,
        "fees": "null_not_available",
        "generated_from": {
            "code_version": config.code_version(),
            "python": sys.version.split()[0],
        },
    }


# ---------------------------------------------------------------------------
# Note
# ---------------------------------------------------------------------------


_usd = usd_or_na


def _pct_fraction(value: Any) -> str:
    return "n/a" if value is None else f"{float(value) * 100.0:.2f} %"


def _pct_points(value: Any) -> str:
    return "n/a" if value is None else f"{float(value):.2f} %"


def _num(value: Any, digits: int = 2) -> str:
    return "n/a" if value is None else f"{float(value):,.{digits}f}"


def _mix(row: Mapping[str, Any]) -> str:
    return ", ".join(f"{k} {v}" for k, v in row["exit_mix"].items()) or "none"


def render_note(artifact: Mapping[str, Any]) -> str:
    inputs = artifact["inputs"]
    execution = artifact["execution"]
    lines: list[str] = [
        "# Copy-trade stop-only policies v2: risk-to-stop and full metrics (2026-12-06)",
        "",
        "> Historical simulation output. Diagnostic only: this note makes no",
        "> claim of gain and is not a recommendation. No order was placed, no",
        "> venue credential was used and no fund moved.",
        "",
        f"- Registration SHA-256 (canonical identity): `{artifact['registration_sha256']}`",
        f"- Supersedes: `{artifact['supersedes']['registration']}` "
        f"(`{artifact['supersedes']['registration_sha256']}`), artifact not rerun",
        f"- Event frame: `{inputs['event_frame']}` (SHA-256 `{inputs['event_frame_sha256']}`)",
        f"- Membership: `{inputs['membership']}` "
        f"(data version `{inputs['membership_data_version']}`)",
        f"- Factor data version: `{inputs['factor_data_version']}`",
        f"- Code version: `{artifact['generated_from']['code_version']}`",
        f"- Execution: `{execution['profile']}`, `{execution['fill_model']}` fills, "
        f"stop-only, fixed stake {_usd(execution['fixed_stake_usd'])} USD, "
        f"risk {_pct_fraction(execution['risk_fraction'])} of bankroll, "
        f"base {_usd(execution['base_capital_usd'])} USD.",
        f"- Fees: `{artifact['fees']}`; every figure is before fees.",
        "",
        "Metrics are on the **common-entry set**: signals entered by all 14",
        "policies at that cohort and delay. `ROI` is net over entry cost;",
        "`cost bps` is slippage over entry cost; `turnover` is entry cost over",
        "base capital. MFE/MAE use the future path for evaluation only.",
        "",
    ]
    for cohort_id in ("A", "B"):
        block = artifact["cohorts"][cohort_id]
        lines.extend([f"## Cohort {cohort_id}", "", f"{block['label']}.", ""])
        for delay_block in block["delays"]:
            lines.extend(
                [
                    f"### {int(delay_block['delay_seconds'])} s — common entries "
                    f"{int(delay_block['common_n']):,}",
                    "",
                    "| Policy | Sizing | Stop | n | Net USD | ROI | Gross | Slip | "
                    "Cost bps | Turnover | Max DD | Peak util. | Avg pos. | "
                    "Avg risk | Stop hit | Hold (h) |",
                    "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | "
                    "---: | ---: | ---: | ---: | ---: | ---: | ---: |",
                ]
            )
            for p in delay_block["policies"]:
                stop = (
                    "none"
                    if p["stop_bps"] is None
                    else f"{float(p['stop_bps']) / 100.0:.0f} %"
                )
                lines.append(
                    f"| `{p['policy']}` | {p['sizing_mode']} | {stop} | "
                    f"{int(p['n'])} | {_usd(p['net_pnl_excl_fees_usd'])} | "
                    f"{_pct_fraction(p['roi'])} | {_usd(p['gross_pnl_usd'])} | "
                    f"{_usd(p['slippage_usd'])} | {_num(p['cost_bps'])} | "
                    f"{_num(p['turnover'])} | {_usd(p['max_drawdown_usd'])} | "
                    f"{_pct_fraction(p['peak_utilization'])} | "
                    f"{_usd(p['average_position_usd'])} | "
                    f"{_usd(p['average_risk_usd'])} | "
                    f"{_pct_fraction(p['stop_hit_rate'])} | "
                    f"{_num(None if p['average_holding_seconds'] is None else p['average_holding_seconds'] / 3600.0)} |"
                )
            lines.append("")
            lines.append(
                "| Policy | Delta vs | Net Δ USD | Max DD Δ USD | Avg pos Δ USD |"
            )
            lines.append("| --- | --- | ---: | ---: | ---: |")
            for p in delay_block["policies"]:
                delta = delay_block["deltas"].get(p["policy"])
                if delta is None:
                    continue
                lines.append(
                    f"| `{p['policy']}` | `{delta['control']}` | "
                    f"{_usd(delta['net_pnl_usd'])} | "
                    f"{_usd(delta['max_drawdown_usd'])} | "
                    f"{_usd(delta['average_position_usd'])} |"
                )
            lines.append("")
            lines.append(
                "Full per-policy metrics (win rate, median holding, MFE/MAE, risk, "
                "cap reasons, concentration, monthly path) are in the artifact."
            )
            lines.append("")
    lines.extend(
        [
            "## Interpretation and limits",
            "",
            "- `risk_to_stop` sizes each signal to risk 0.5 % of bankroll between",
            "  entry and the stop; `fixed_stake` is 1,000 USD. The two arms are",
            "  compared at the same anchor and stop width.",
            "- This is a descriptive contrast on common entries. No hypothesis",
            "  test, no multiplicity correction, and no stop width is labelled",
            "  best.",
            "- Equity is realised only; open positions are never marked. MFE/MAE",
            "  are evaluation-only and never feed a decision.",
            "- Common entries remove entry-selection differences, not every",
            "  liquidity interaction.",
            "- Fees are unavailable and stay `null`; every figure is before fees.",
            "- Cohort B is a hindsight set, shown separately and never pooled.",
            "",
            "## Reproduce",
            "",
            "```bash",
            "uv run python scripts/copy_trade_stop_policy_v2.py",
            "uv run python scripts/copy_trade_stop_policy_v2.py --note-only",
            "uv run pytest tests/data/test_copy_trade_stop_policy_v2.py -q",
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
    parser.add_argument("--event-frame", type=Path, default=BASE.DEFAULT_EVENT_FRAME)
    parser.add_argument("--membership", type=Path, default=BASE.DEFAULT_MEMBERSHIP)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--note", type=Path, default=DEFAULT_NOTE)
    parser.add_argument("--note-only", action="store_true")
    return parser.parse_args(argv)


def run(args: argparse.Namespace) -> int:
    output = _resolve_output(args.output, label="artifact output")
    note = _resolve_output(args.note, label="note output")
    spec, digest = load_registration(args.registration)
    membership_version = _membership_version(args.membership)
    if membership_version != spec["inputs"]["membership_data_version"]:
        raise RunnerError(
            f"membership {_display_path(args.membership)} carries data version "
            f"{membership_version!r} but the registration pins "
            f"{spec['inputs']['membership_data_version']!r}"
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
        event_frame=args.event_frame,
        membership=args.membership,
        cohorts=cohorts,
        data_counts=data_counts,
    )
    _atomic_write_json(artifact, output)
    _atomic_write_text(render_note(artifact), note)
    print(
        "copy_trade_stop_policy_v2: "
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
    if artifact.get("registration_sha256") != FROZEN_REGISTRATION_SHA256:
        raise RunnerError(
            f"artifact {args.output} carries registration digest "
            f"{artifact.get('registration_sha256')!r} != pinned "
            f"{FROZEN_REGISTRATION_SHA256!r}; refusing to render a note"
        )
    for key in ("inputs", "execution", "comparison", "cohorts", "fees", "generated_from"):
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
        print(f"copy_trade_stop_policy_v2: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
