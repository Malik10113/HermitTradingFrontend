#!/usr/bin/env python3
"""Stop-only exit-policy study with realised-equity portfolio reporting.

Runs the eight frozen policies (two wallet anchors x four stop widths) through
the existing engine, intersects their entries per cohort and delay, and reports
portfolio drawdown and utilisation on that common set. Deterministic artifact
plus a note rendered from it.

Diagnostic only: no order, no venue credential, no profitability,
effectiveness or tradeability claim. Fees are unavailable and stay ``null``.

Usage:
    uv run python scripts/copy_trade_stop_policy.py
    uv run python scripts/copy_trade_stop_policy.py --note-only
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import config
from backend.data.copy_trade.stop_policy import (
    common_entry,
    run_policy,
    summarise_policy,
)
from backend.data.factors.preregistration import preregistration_hash
from backend.data.versions import factor_data_version

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REGISTRATION = (
    ROOT / "docs" / "copy_trade_stop_policy_preregistration_2026-12-06.json"
)
DEFAULT_OUTPUT = ROOT / "var" / "factors" / "copy_trade_stop_policy.json"
DEFAULT_NOTE = ROOT / "var" / "factors" / "copy_trade_stop_policy_note.md"
DEFAULT_EVENT_FRAME = Path(config.TRADER_TAPE_EVENTS_PATH)
DEFAULT_MEMBERSHIP = ROOT / "var" / "factors" / "walkforward_consistency.json"

REGISTRATION_SCHEMA = "copy_trade_stop_policy_preregistration_v1"
ARTIFACT_SCHEMA = "copy_trade_stop_policy_v1"

#: Runtime pin: a changed registration document is a different study.
FROZEN_REGISTRATION_SHA256 = (
    "sha256:5b227e52543cf9869b737456a1e937e8565bbc0c8b3b21b07ef1fc572aa46154"
)

_P_VALUE_KEYS = frozenset({"p_raw", "p_adj", "p_adjusted", "p_two_sided"})
_PUBLIC_DECIMALS = 6


class RunnerError(RuntimeError):
    """A pinned input or registered rule did not hold."""


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


#: Reuse the Stage 4 cohort and wallet-position plumbing unchanged.
EXIT = _load_module(
    "htf_stop_policy_exit", ROOT / "scripts" / "copy_trade_exit_policy.py"
)


def _display_path(path: Path) -> str:
    candidate = Path(path)
    try:
        return candidate.relative_to(ROOT).as_posix()
    except ValueError:
        return candidate.name


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return "sha256:" + digest.hexdigest()


def _prefixed(digest: str) -> str:
    return digest if digest.startswith("sha256:") else f"sha256:{digest}"


def _clean(value: Any, *, key: str | None = None) -> Any:
    if isinstance(value, Mapping):
        return {str(name): _clean(item, key=str(name)) for name, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(item, key=key) for item in value]
    if isinstance(value, bool) or value is None or isinstance(value, (str, int)):
        return value
    if hasattr(value, "item") and callable(value.item):
        value = value.item()
        if isinstance(value, bool) or value is None or isinstance(value, (str, int)):
            return value
    try:
        number = float(value)
    except (TypeError, ValueError):
        return value
    if number != number or number in (float("inf"), float("-inf")):
        return None
    rounded = round(number, _PUBLIC_DECIMALS)
    return 0.0 if rounded == 0 else rounded


def _atomic_write_json(payload: Mapping[str, Any], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    try:
        with temp.open("w", encoding="utf-8") as handle:
            json.dump(_clean(payload), handle, sort_keys=True, indent=2, allow_nan=False)
            handle.write("\n")
        os.replace(temp, path)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise


def _atomic_write_text(text: str, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    try:
        temp.write_text(text, encoding="utf-8")
        os.replace(temp, path)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise


# ---------------------------------------------------------------------------
# Frozen inputs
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
    return spec, digest


def _validate_spec(spec: Mapping[str, Any]) -> None:
    policies = spec.get("policies")
    if not isinstance(policies, list) or len(policies) != 8:
        raise RunnerError("registration must freeze exactly eight policies")
    ids = [str(policy.get("id")) for policy in policies]
    if len(set(ids)) != len(ids):
        raise RunnerError(f"registration has duplicate policy ids: {ids}")
    execution = spec.get("execution")
    if not isinstance(execution, Mapping):
        raise RunnerError("registration has no execution block")
    for key in (
        "profile",
        "fill_model",
        "sizing",
        "fixed_stake_usd",
        "position_policy",
        "base_capital_usd",
    ):
        if key not in execution:
            raise RunnerError(f"execution block has no {key!r}")
    if execution["profile"] != "conservative":
        raise RunnerError("only the Conservative profile is registered")
    if execution["fill_model"] != "first_fill_past":
        raise RunnerError("only first_fill_past is registered")
    if execution["take_bps"] is not None:
        raise RunnerError("the study is stop-only; take_bps must be null")


def _membership_version(path: Path) -> str:
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise RunnerError(f"cannot read membership {path}: {error}") from error
    version = payload.get("data_version")
    if not isinstance(version, str) or not version:
        raise RunnerError(f"membership {path} has no data_version")
    return version


# ---------------------------------------------------------------------------
# Study
# ---------------------------------------------------------------------------


def build_artifact(
    *,
    spec: Mapping[str, Any],
    digest: str,
    event_frame: Path,
    membership: Path,
    cohorts: Mapping[str, Any],
    data_counts: Mapping[str, Any],
) -> dict[str, Any]:
    _validate_spec(spec)
    execution = spec["execution"]
    base_usd = float(execution["base_capital_usd"])
    fixed_stake = float(execution["fixed_stake_usd"])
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
                    common["rows"][str(policy["id"])], policy, base_usd=base_usd
                )
                for policy in policies
            }
            baseline = {
                (str(p["wallet_exit_policy"]), p.get("stop_bps")): str(p["id"])
                for p in policies
            }
            for policy in policies:
                policy_id = str(policy["id"])
                anchor = str(policy["wallet_exit_policy"])
                none_id = baseline.get((anchor, None))
                summary = summaries[policy_id]
                if policy.get("stop_bps") is None or none_id is None:
                    summary["delta_vs_no_stop"] = None
                    continue
                control = summaries[none_id]
                summary["delta_vs_no_stop"] = {
                    "policy": none_id,
                    "net_pnl_usd": (
                        summary["net_pnl_excl_fees_usd"]
                        - control["net_pnl_excl_fees_usd"]
                    ),
                    "mean_pnl_usd": (
                        None
                        if summary["mean_pnl_usd"] is None
                        or control["mean_pnl_usd"] is None
                        else summary["mean_pnl_usd"] - control["mean_pnl_usd"]
                    ),
                    "max_drawdown_usd": (
                        None
                        if summary["max_drawdown_usd"] is None
                        or control["max_drawdown_usd"] is None
                        else summary["max_drawdown_usd"] - control["max_drawdown_usd"]
                    ),
                    "peak_utilization": (
                        None
                        if summary["peak_utilization"] is None
                        or control["peak_utilization"] is None
                        else summary["peak_utilization"] - control["peak_utilization"]
                    ),
                }
            delay_blocks.append(
                {
                    "delay_seconds": delay,
                    "common_n": int(common["common_n"]),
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
            "sizing": execution["sizing"],
            "fixed_stake_usd": fixed_stake,
            "position_policy": execution["position_policy"],
            "base_capital_usd": base_usd,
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
# Note and CLI
# ---------------------------------------------------------------------------


def _usd(value: Any) -> str:
    return "n/a" if value is None else f"{float(value):,.2f}"


def _fraction_pct(value: Any) -> str:
    return "n/a" if value is None else f"{float(value) * 100.0:.2f} %"


def _pct_points(value: Any) -> str:
    return "n/a" if value is None else f"{float(value):.2f} %"


def _rate(value: Any) -> str:
    return "n/a" if value is None else f"{float(value):.4f}"


def _exit_mix(row: Mapping[str, Any]) -> str:
    mix = row["exit_mix"]
    return ", ".join(f"{kind} {count}" for kind, count in mix.items()) or "none"


def render_note(artifact: Mapping[str, Any]) -> str:
    inputs = artifact["inputs"]
    execution = artifact["execution"]
    lines: list[str] = [
        "# Copy-trade stop-only policies with portfolio reporting (2026-12-06)",
        "",
        "> Historical simulation output. Diagnostic only: this note makes no",
        "> claim of gain and is not a recommendation. No order was placed, no",
        "> venue credential was used and no fund moved.",
        "",
        f"- Registration SHA-256 (canonical identity): `{artifact['registration_sha256']}`",
        f"- Event frame: `{inputs['event_frame']}` (SHA-256 `{inputs['event_frame_sha256']}`)",
        f"- Membership: `{inputs['membership']}` "
        f"(data version `{inputs['membership_data_version']}`)",
        f"- Factor data version: `{inputs['factor_data_version']}`",
        f"- Code version: `{artifact['generated_from']['code_version']}`",
        f"- Execution: `{execution['profile']}` profile, "
        f"`{execution['fill_model']}` fills, stop-only (no take), "
        f"{_usd(execution['fixed_stake_usd'])} USD fixed stake, "
        f"{_usd(execution['base_capital_usd'])} USD base capital.",
        f"- Fees: `{artifact['fees']}`; every figure is before fees.",
        "",
        "Portfolio metrics below are computed on the **common-entry set**: only",
        "signals entered by every policy at that cohort and delay. Trade-level",
        "net is on the same rows. All-entry samples are in the artifact.",
        "",
    ]
    for cohort_id in ("A", "B"):
        block = artifact["cohorts"][cohort_id]
        lines.extend([f"## Cohort {cohort_id}", "", f"{block['label']}.", ""])
        for delay_block in block["delays"]:
            lines.extend(
                [
                    f"### {int(delay_block['delay_seconds'])} s — "
                    f"common entries {int(delay_block['common_n']):,}",
                    "",
                    "| Policy | n | Net USD | Mean USD | Win rate | Max DD USD | "
                    "DD % base | Peak util. | Peak concurrent | Exit mix |",
                    "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
                ]
            )
            for policy in delay_block["policies"]:
                lines.append(
                    f"| `{policy['policy']}` | {int(policy['n'])} | "
                    f"{_usd(policy['net_pnl_excl_fees_usd'])} | "
                    f"{_usd(policy['mean_pnl_usd'])} | {_rate(policy['win_rate'])} | "
                    f"{_usd(policy['max_drawdown_usd'])} | "
                    f"{_pct_points(policy['max_drawdown_pct_base'])} | "
                    f"{_fraction_pct(policy['peak_utilization'])} | "
                    f"{int(policy['peak_open_positions'])} | {_exit_mix(policy)} |"
                )
            lines.append("")
            lines.append("Stop vs the same wallet exit with no stop (net / max DD):")
            lines.append("")
            lines.append(
                "A negative max-drawdown delta means the stop lowered realised "
                "drawdown; a positive net delta means it lost less (or gained)."
            )
            lines.append("")
            lines.append("| Policy | Net delta USD | Max DD delta USD |")
            lines.append("| --- | ---: | ---: |")
            for policy in delay_block["policies"]:
                delta = policy.get("delta_vs_no_stop")
                if delta is None:
                    continue
                lines.append(
                    f"| `{policy['policy']}` | {_usd(delta['net_pnl_usd'])} | "
                    f"{_usd(delta['max_drawdown_usd'])} |"
                )
            lines.append("")
    lines.extend(
        [
            "## Interpretation and limits",
            "",
            "- This is a descriptive contrast on common entries. There is no",
            "  hypothesis test and no multiplicity correction; no stop width is",
            "  labelled best.",
            "- Equity is realised only: open positions are never marked. A stop",
            "  that exits before a settlement loss can change realised drawdown",
            "  without changing the underlying thesis.",
            "- Exit priority is the frozen engine order: stop, then the mirrored",
            "  wallet sell, then settlement. A clamped stop at or above entry is",
            "  counted by the engine as `invalid_levels`, not forced.",
            "- Common entries remove entry-selection differences, not every",
            "  liquidity interaction: entry fills can still differ because the",
            "  shared print pool is consumed in policy-specific order.",
            "- Fees are unavailable and stay `null`; every figure is before fees.",
            "",
            "## Reproduce",
            "",
            "```bash",
            "uv run python scripts/copy_trade_stop_policy.py",
            "uv run python scripts/copy_trade_stop_policy.py --note-only",
            "uv run pytest tests/data/test_copy_trade_stop_policy.py -q",
            "```",
            "",
        ]
    )
    return "\n".join(lines)


def _resolve_output(path: Path, *, label: str) -> Path:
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


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--registration", type=Path, default=DEFAULT_REGISTRATION)
    parser.add_argument("--event-frame", type=Path, default=DEFAULT_EVENT_FRAME)
    parser.add_argument("--membership", type=Path, default=DEFAULT_MEMBERSHIP)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--note", type=Path, default=DEFAULT_NOTE)
    parser.add_argument(
        "--note-only",
        action="store_true",
        help="re-render the note from an existing artifact; reads no data",
    )
    return parser.parse_args(argv)


def run(args: argparse.Namespace) -> int:
    output = _resolve_output(args.output, label="artifact output")
    note = _resolve_output(args.note, label="note output")
    spec, digest = load_registration(args.registration)
    _validate_spec(spec)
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
        "copy_trade_stop_policy: "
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
        print(f"copy_trade_stop_policy: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
