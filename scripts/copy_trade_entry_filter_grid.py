#!/usr/bin/env python3
"""Grid-wide multiplicity and holdout replication for the Stage 3 filters.

Reads the frozen Stage 3 artifact and the Stage 1 trade rows, verifies every
pin in
``docs/copy_trade_entry_filter_grid_preregistration_2026-12-06.json``, then:

* corrects the whole 231-test spec family (Holm primary, Benjamini-Hochberg
  descriptive) and the 42-cell minima family (Holm sensitivity);
* recomputes the two primary survivors on a deterministic selection/holdout
  split of markets (``condition_id``) and labels the holdout result with the
  registered outcome rule.

Writes one deterministic JSON artifact and a note rendered from that artifact
only. The study is diagnostic: no order, no venue credential, no profitability,
significance, effectiveness or tradeability claim. Fees are unavailable and
stay ``null``.

Usage:
    uv run python scripts/copy_trade_entry_filter_grid.py
    uv run python scripts/copy_trade_entry_filter_grid.py --note-only
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import config
from backend.data.copy_trade.research import policy_common
from backend.data.copy_trade.research.fmt import usd_or_na
from backend.data.copy_trade.entry_filter_grid import (
    cell_minima,
    correct_family,
    replicate_cell,
    spec_tests,
    split_of_condition,
    survivors,
)
from backend.data.factors.preregistration import preregistration_hash
from backend.data.versions import factor_data_version

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REGISTRATION = (
    ROOT / "docs" / "copy_trade_entry_filter_grid_preregistration_v2_2026-12-11.json"
)
V1_REGISTRATION = (
    ROOT / "docs" / "copy_trade_entry_filter_grid_preregistration_2026-12-06.json"
)
# Defaults are the v1-era inputs. A default v2 run refuses loudly on them (the
# v2 registration pins the amended inputs), which is intended: pass
# --stage3-artifact / --trades for the amended rerun. The artifact records the
# paths actually read, so the defaults never appear as provenance by accident.
DEFAULT_STAGE3_ARTIFACT = ROOT / "var" / "factors" / "copy_trade_entry_filters.json"
DEFAULT_TRADES = (
    ROOT / "var" / "factors" / "copy_trade_entry_attribution_trades.parquet"
)
DEFAULT_OUTPUT = ROOT / "var" / "factors" / "copy_trade_entry_filter_grid.json"
DEFAULT_NOTE = ROOT / "var" / "factors" / "copy_trade_entry_filter_grid_note.md"

REGISTRATION_SCHEMA = "copy_trade_entry_filter_grid_preregistration_v1"
ARTIFACT_SCHEMA = "copy_trade_entry_filter_grid_v1"
STAGE3_SCHEMA = "copy_trade_entry_filters_v1"

#: Runtime pins of the frozen registrations: a changed document is a new study.
#: v1 is accepted only with its own pinned inputs (the 85,057-row data), so it
#: keeps refusing the amended rerun. v2 is the default study.
V1_REGISTRATION_SHA256 = (
    "sha256:0256dce270030db9512864cd5a2cd9823305c8a9dce1d42be5ab9f307fc18768"
)
FROZEN_REGISTRATION_SHA256 = (
    "sha256:a85a754007a56726b8181182387d28eccc211a2b42e4e1369945c022688ed52a"
)
PINNED_REGISTRATION_SHA256 = frozenset(
    {V1_REGISTRATION_SHA256, FROZEN_REGISTRATION_SHA256}
)

TRADE_COLUMNS: tuple[str, ...] = (
    "cohort",
    "delay_seconds",
    "condition_id",
    "decision_month",
    "signal_price",
    "wallet_settlement_roi",
    "wallet_insufficient_history",
    "exit_kind",
    "holding_seconds",
    "net_pnl_excl_fees_usd",
    "exit_ts",
)

_P_VALUE_KEYS = frozenset({"p_raw", "p_adj", "p_adjusted", "p_two_sided", "p_holm", "p_bh"})
_PUBLIC_DECIMALS = 6
_P_VALUE_DECIMALS = 10


class RunnerError(RuntimeError):
    """A pinned input or registered rule did not hold."""


_display_path = policy_common.display_path
_sha256_file = policy_common.sha256_file_prefixed
_prefixed = policy_common.prefixed_digest


def _clean(value: Any, *, key: str | None = None) -> Any:
    """JSON-safe copy: scalars unwrapped, floats rounded, NaN -> None."""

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
    decimals = _P_VALUE_DECIMALS if key in _P_VALUE_KEYS else _PUBLIC_DECIMALS
    rounded = round(number, decimals)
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
    if digest not in PINNED_REGISTRATION_SHA256:
        raise RunnerError(
            f"registration hash mismatch for {_display_path(Path(path))}: "
            f"{digest!r} is not a pinned registration {sorted(PINNED_REGISTRATION_SHA256)!r}"
        )
    return spec, digest


def load_stage3_artifact(
    path: Path, *, registration: Mapping[str, Any]
) -> dict[str, Any]:
    pins = registration["inputs"]
    try:
        raw = Path(path).read_bytes()
    except OSError as error:
        raise RunnerError(f"cannot read Stage 3 artifact {path}: {error}") from error
    observed = "sha256:" + hashlib.sha256(raw).hexdigest()
    if observed != pins["stage3_artifact_sha256"]:
        raise RunnerError(
            f"Stage 3 artifact {_display_path(Path(path))} carries SHA-256 "
            f"{observed!r} but the registration pins "
            f"{pins['stage3_artifact_sha256']!r}; the frozen matrix changed"
        )
    try:
        payload = json.loads(raw)
    except ValueError as error:
        raise RunnerError(f"Stage 3 artifact {path} is not valid JSON: {error}") from error
    if not isinstance(payload, dict) or payload.get("schema") != STAGE3_SCHEMA:
        raise RunnerError(
            f"Stage 3 artifact schema is {payload.get('schema') if isinstance(payload, dict) else None!r}, "
            f"expected {STAGE3_SCHEMA!r}"
        )
    if payload.get("registration_sha256") != pins["stage3_registration_sha256"]:
        raise RunnerError(
            "Stage 3 artifact carries registration hash "
            f"{payload.get('registration_sha256')!r} != pinned "
            f"{pins['stage3_registration_sha256']!r}"
        )
    source = payload.get("source")
    if not isinstance(source, Mapping):
        raise RunnerError("Stage 3 artifact has no source block")
    for key in ("current_factor_data_version", "trades_sha256", "trades_rows"):
        if key not in source:
            raise RunnerError(f"Stage 3 artifact source has no {key!r}")
    if source["current_factor_data_version"] != pins["factor_data_version"]:
        raise RunnerError(
            "Stage 3 artifact factor data version "
            f"{source['current_factor_data_version']!r} != pinned "
            f"{pins['factor_data_version']!r}"
        )
    if source["trades_sha256"] != pins["stage1_trades_sha256"]:
        raise RunnerError(
            "Stage 3 artifact trade-row hash "
            f"{source['trades_sha256']!r} != pinned "
            f"{pins['stage1_trades_sha256']!r}"
        )
    if int(source["trades_rows"]) != int(pins["stage1_trades_rows"]):
        raise RunnerError(
            "Stage 3 artifact trade-row count "
            f"{source['trades_rows']!r} != pinned "
            f"{pins['stage1_trades_rows']!r}"
        )
    return payload


def load_rows(path: Path, *, registration: Mapping[str, Any]) -> dict[str, Any]:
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
            f"trade rows {_display_path(path)} carry SHA-256 {observed!r} but the "
            f"registration pins {pins['stage1_trades_sha256']!r}"
        )
    if int(frame.height) != int(pins["stage1_trades_rows"]):
        raise RunnerError(
            f"trade rows {_display_path(path)} hold {frame.height} rows but the "
            f"registration pins {pins['stage1_trades_rows']}"
        )
    missing = [name for name in TRADE_COLUMNS if name not in frame.columns]
    if missing:
        raise RunnerError(
            f"trade rows {_display_path(path)} are missing the columns {missing}"
        )
    current = factor_data_version()
    if current != pins["factor_data_version"]:
        raise RunnerError(
            f"current factor data version {current!r} != pinned "
            f"{pins['factor_data_version']!r}; rebuild the Stage 1 rows"
        )
    return {
        "rows": frame.select(list(TRADE_COLUMNS)).to_dicts(),
        "rows_count": int(frame.height),
        "rows_sha256": observed,
    }


def _expected_survivors(
    registration: Mapping[str, Any],
) -> set[tuple[str, int, str, str, str]]:
    rule = registration["survivor_rule"]
    return {
        (
            str(entry["cohort"]),
            int(entry["delay_s"]),
            str(entry["family"]),
            str(entry["mode"]),
            str(entry["label"]),
        )
        for entry in rule["expected"]
    }


def _test_key(test: Mapping[str, Any]) -> tuple[str, int, str, str, str]:
    return (
        str(test["cohort"]),
        int(test["delay_s"]),
        str(test["family"]),
        str(test["mode"]),
        str(test["label"]),
    )


def _split_rows(
    rows: Sequence[Mapping[str, Any]]
) -> dict[str, list[dict[str, Any]]]:
    halves: dict[str, list[dict[str, Any]]] = {"selection": [], "holdout": []}
    for row in rows:
        halves[split_of_condition(str(row["condition_id"]))].append(dict(row))
    return halves


def _outcome(
    *,
    full_sample: Mapping[str, Any],
    holdout: Mapping[str, Any],
    threshold: float,
    min_months: int,
) -> str:
    paired = holdout.get("paired") or {}
    full_paired = full_sample.get("paired") or {}
    months = holdout.get("paired_months") or []
    if len(months) < min_months or paired.get("n", 0) < min_months:
        return "not_evaluable"
    holdout_mean = paired.get("mean")
    full_mean = full_paired.get("mean")
    if holdout_mean is None or full_mean is None or float(full_mean) == 0.0:
        return "not_evaluable"
    same_sign = (float(holdout_mean) > 0) == (float(full_mean) > 0)
    adjusted = holdout.get("p_adj")
    if same_sign and adjusted is not None and float(adjusted) < threshold:
        return "replicated"
    return "sign_only" if same_sign else "not_replicated"


def build_artifact(
    *,
    registration: Mapping[str, Any],
    registration_sha256: str,
    stage3_artifact_path: str,
    stage3_artifact_sha256: str,
    trades_path: str,
    rows_sha256: str,
    rows_count: int,
    factor_version: str,
    stage3: Mapping[str, Any],
    rows: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    tests = spec_tests(stage3)
    correction = registration["correction"]
    primary_size = int(correction["primary"]["expected_size"])
    secondary_size = int(correction["secondary"]["expected_size"])
    if len(tests) != primary_size:
        raise RunnerError(
            f"Stage 3 artifact holds {len(tests)} spec tests but the registration "
            f"fixes {primary_size}"
        )
    minima = cell_minima(tests)
    if len(minima) != secondary_size:
        raise RunnerError(
            f"Stage 3 artifact holds {len(minima)} cells but the registration "
            f"fixes {secondary_size}"
        )

    rule = registration["survivor_rule"]
    alpha = float(correction["alpha"])
    found = survivors(tests, mode=str(rule["mode"]), threshold=float(rule["threshold"]))
    expected = _expected_survivors(registration)
    observed = {_test_key(test) for test in found}
    if observed != expected:
        raise RunnerError(
            "Stage 3 survivor set differs from the registration; expected "
            f"{sorted(expected)} but observed {sorted(observed)}"
        )

    primary = correct_family(tests, method=str(correction["primary"]["method"]), alpha=alpha)
    secondary = correct_family(
        minima, method=str(correction["secondary"]["method"]), alpha=alpha
    )
    fdr = correct_family(
        tests,
        method=str(correction["descriptive_fdr"]["method"]),
        alpha=float(correction["descriptive_fdr"]["q"]),
    )

    def rejected_keys(family: Mapping[str, Any]) -> set[tuple[str, int, str, str, str]]:
        return {
            (
                str(row["cohort"]),
                int(row["delay_s"]),
                str(row["family"]),
                str(row["mode"]),
                str(row["label"]),
            )
            for row in family["tests"]
            if row.get("reject") is True
        }

    survivor_keys = {_test_key(test) for test in found}
    primary_survivors = sorted(survivor_keys & rejected_keys(primary))
    secondary_survivors = sorted(survivor_keys & rejected_keys(secondary))
    fdr_survivors = sorted(survivor_keys & rejected_keys(fdr))

    primary_by_key = {_test_key(row): row for row in primary["tests"]}
    fdr_by_key = {_test_key(row): row for row in fdr["tests"]}

    def describe(keys: Sequence[tuple[str, int, str, str, str]]) -> list[dict[str, Any]]:
        out = []
        for key in keys:
            row = primary_by_key[key]
            bh = fdr_by_key[key]
            out.append(
                {
                    "cohort": key[0],
                    "delay_s": key[1],
                    "family": key[2],
                    "mode": key[3],
                    "label": key[4],
                    "p_raw": row["p_raw"],
                    "p_adj": full_by_key[key]["p_adj"] if key in full_by_key else None,
                    "p_holm": row["p_adjusted"],
                    "holm_reject": row["reject"],
                    "p_bh": bh["p_adjusted"],
                    "bh_reject": bh["reject"],
                }
            )
        return out

    replication_spec = registration["replication"]
    split_rule = replication_spec["split"]
    halves = _split_rows(rows)
    split_summary = {}
    for label in (split_rule["selection_label"], split_rule["holdout_label"]):
        half_rows = halves[label]
        split_summary[label] = {
            "rows": len(half_rows),
            "conditions": len({str(row["condition_id"]) for row in half_rows}),
        }

    full_by_key: dict[tuple[str, int, str, str, str], Mapping[str, Any]] = {}
    for cell in stage3["cells"]:
        for spec in cell["specs"]:
            full_by_key[
                (
                    str(cell["cohort"]),
                    int(cell["delay_s"]),
                    str(cell["family"]),
                    str(cell["mode"]),
                    str(spec["label"]),
                )
            ] = spec
    replication_cells: list[dict[str, Any]] = []
    for cell_spec in replication_spec["cells"]:
        cohort = str(cell_spec["cohort"])
        delay_s = int(cell_spec["delay_s"])
        family = str(cell_spec["family"])
        mode = str(cell_spec["mode"])
        labels = [str(label) for label in cell_spec["labels"]]
        half_results = {}
        for split_name in ("selection", "holdout"):
            half_results[split_name] = replicate_cell(
                halves[split_name],
                cohort=cohort,
                delay_s=delay_s,
                family=family,
                mode=mode,
                labels=labels,
                min_selection_trades=int(replication_spec["test"]["min_selection_trades"]),
            )
        holdout_specs = {spec["label"]: spec for spec in half_results["holdout"]["specs"]}
        outcomes = []
        for label in labels:
            key = (cohort, delay_s, family, mode, label)
            full = full_by_key.get(key)
            if full is None:
                raise RunnerError(f"survivor {key} is absent from the Stage 3 artifact")
            outcomes.append(
                {
                    "label": label,
                    "full_sample": {
                        "evaluated": full["evaluated"],
                        "paired": full["paired"],
                        "paired_months": full["paired_months"],
                        "p_raw": full["p_raw"],
                        "p_adj": full["p_adj"],
                    },
                    "holdout": holdout_specs[label],
                    "outcome": _outcome(
                        full_sample=full,
                        holdout=holdout_specs[label],
                        threshold=float(rule["threshold"]),
                        min_months=int(
                            replication_spec["outcome_rule"]["min_paired_months"]
                        ),
                    ),
                }
            )
        replication_cells.append(
            {
                "cohort": cohort,
                "delay_s": delay_s,
                "family": family,
                "mode": mode,
                "labels": labels,
                "halves": half_results,
                "outcomes": outcomes,
            }
        )

    return {
        "schema": ARTIFACT_SCHEMA,
        "registration_sha256": registration_sha256,
        "inputs": {
            # The paths the run actually read (CLI-passed), not the defaults.
            "stage3_artifact": stage3_artifact_path,
            "stage3_artifact_sha256": stage3_artifact_sha256,
            "trades": trades_path,
            "trades_sha256": rows_sha256,
            "trades_rows": rows_count,
            "factor_data_version": factor_version,
        },
        "grid": {
            "survivor_rule": {
                "mode": rule["mode"],
                "column": rule["column"],
                "threshold": rule["threshold"],
            },
            "stage3_survivors": describe(sorted(survivor_keys)),
            "primary": primary,
            "secondary_cell_minima": secondary,
            "descriptive_fdr": fdr,
            "survivors_after_primary": describe(primary_survivors),
            "survivors_after_secondary": describe(secondary_survivors),
            "survivors_after_fdr": describe(fdr_survivors),
        },
        "replication": {
            "split": {
                "unit": replication_spec["unit"],
                "rule": split_rule["rule"],
                **split_summary,
            },
            "cells": replication_cells,
        },
        "fees": "null_not_available",
        "generated_from": {
            "code_version": config.code_version(),
            "python": sys.version.split()[0],
            "polars": pl.__version__,
        },
    }


# ---------------------------------------------------------------------------
# Note and CLI
# ---------------------------------------------------------------------------


def _p_value(value: Any) -> str:
    return "n/a" if value is None else f"{float(value):.6f}"


_usd = usd_or_na


def _reject(value: Any) -> str:
    return {True: "yes", False: "no"}.get(value, "n/a")


def render_note(artifact: Mapping[str, Any]) -> str:
    """Deterministic research note rendered from the artifact only."""

    grid = artifact["grid"]
    primary = grid["primary"]
    secondary = grid["secondary_cell_minima"]
    fdr = grid["descriptive_fdr"]
    replication = artifact["replication"]
    inputs = artifact["inputs"]
    lines: list[str] = [
        "# Copy-trade entry filters: grid-wide multiplicity and holdout replication (2026-12-06)",
        "",
        "> Historical simulation output. Diagnostic only: this note makes no",
        "> claim of gain and is not a recommendation. No order was placed, no",
        "> venue credential was used and no fund moved.",
        "",
        f"- Registration SHA-256 (canonical identity): `{artifact['registration_sha256']}`",
        f"- Stage 3 artifact: `{inputs['stage3_artifact']}` "
        f"(SHA-256 `{inputs['stage3_artifact_sha256']}`)",
        f"- Trade rows: `{inputs['trades']}` (SHA-256 `{inputs['trades_sha256']}`, "
        f"{int(inputs['trades_rows']):,} rows)",
        f"- Factor data version: `{inputs['factor_data_version']}`",
        f"- Code version: `{artifact['generated_from']['code_version']}`",
        f"- Fees: `{artifact['fees']}`; every figure is before fees.",
        "",
        "## Grid-wide correction",
        "",
        f"- Primary family `{primary['method']}` over {int(primary['family_size'])} "
        f"spec tests at alpha {primary['alpha']}: "
        f"{int(primary['n_reject'])} rejections.",
        f"- Secondary family `{secondary['method']}` over {int(secondary['family_size'])} "
        f"cell minima at alpha {secondary['alpha']}: "
        f"{int(secondary['n_reject'])} rejections.",
        f"- Descriptive Benjamini-Hochberg at q {fdr['alpha']} over the same "
        f"{int(fdr['family_size'])} tests: {int(fdr['n_reject'])} rejections.",
        "",
        "The two Stage 3 primary-mode survivors and their grid-wide values:",
        "",
        "| Cell | Band | Raw p | Within-cell p | Grid Holm p | Holm reject | BH q-value | BH reject |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for entry in grid["stage3_survivors"]:
        lines.append(
            f"| {entry['cohort']} / {int(entry['delay_s'])} s / "
            f"{entry['family']} / {entry['mode']} | `{entry['label']}` | "
            f"{_p_value(entry['p_raw'])} | {_p_value(entry['p_adj'])} | "
            f"{_p_value(entry['p_holm'])} | {_reject(entry['holm_reject'])} | "
            f"{_p_value(entry['p_bh'])} | {_reject(entry['bh_reject'])} |"
        )
    lines.extend(
        [
            "",
            "Survivors remaining after each correction: "
            f"primary {len(grid['survivors_after_primary'])}, "
            f"cell minima {len(grid['survivors_after_secondary'])}, "
            f"BH {len(grid['survivors_after_fdr'])}.",
            "",
            "## Holdout replication",
            "",
            f"- Unit: `{replication['split']['unit']}`. Rule: "
            f"{replication['split']['rule']}.",
            f"- Selection half: {int(replication['split']['selection']['rows']):,} "
            f"trade rows, {int(replication['split']['selection']['conditions']):,} "
            f"conditions. Holdout half: "
            f"{int(replication['split']['holdout']['rows']):,} trade rows, "
            f"{int(replication['split']['holdout']['conditions']):,} conditions.",
            "",
        ]
    )
    for cell in replication["cells"]:
        lines.extend(
            [
                f"### Cohort {cell['cohort']} / {int(cell['delay_s'])} s / "
                f"{cell['family']} / {cell['mode']}",
                "",
                "| Band | Full-sample paired mean (USD/month) | Full-sample p (within cell) | "
                "Selection-half mean | Holdout mean | Holdout months | "
                "Holdout raw p | Holdout p (within cell) | Outcome |",
                "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
            ]
        )
        selection = {spec["label"]: spec for spec in cell["halves"]["selection"]["specs"]}
        holdout = {spec["label"]: spec for spec in cell["halves"]["holdout"]["specs"]}
        for outcome in cell["outcomes"]:
            label = outcome["label"]
            full = outcome["full_sample"]
            hold = outcome["holdout"]
            lines.append(
                f"| `{label}` | {_usd(full['paired'].get('mean'))} | "
                f"{_p_value(full.get('p_adj'))} | "
                f"{_usd(selection[label]['paired'].get('mean'))} | "
                f"{_usd(hold['paired'].get('mean'))} | "
                f"{len(hold.get('paired_months') or [])} | "
                f"{_p_value(hold.get('p_raw'))} | "
                f"{_p_value(hold.get('p_adj'))} | `{outcome['outcome']}` |"
            )
        lines.append("")

    lines.extend(
        [
            "## Interpretation and limits",
            "",
            "- The correction family is fixed in the registration before this run: "
            "the 231 listed spec tests (154 evaluable; the 77 cohort-B nulls are "
            "excluded) and the 42 cell minima. No test is added or dropped after "
            "seeing a value.",
            "- A rejected grid-wide test is a multiplicity statement about this "
            "historical matrix. It is not evidence of a positive absolute return: "
            "the paired test compares each band with the same cohort and delay's "
            "unfiltered months, and the band's absolute mean can be negative.",
            "- The bands were selected from the full matrix, so the holdout split "
            "is a post-selection stability check, not a clean prospective "
            "holdout. Cohort A membership is itself a point-in-time wallet "
            "selection over the same tape.",
            "- Fees are unavailable on the tape and stay `null`; no fee is "
            "assumed zero.",
            "- Outcomes: `replicated` needs the same sign and a holdout "
            "within-cell Holm p below 0.05; `sign_only` is the same sign without "
            "that threshold; `not_replicated` is the opposite sign; "
            "`not_evaluable` is fewer than two paired months.",
            "",
            "## Reproduce",
            "",
            "```bash",
            "uv run python scripts/copy_trade_entry_filter_grid.py",
            "uv run python scripts/copy_trade_entry_filter_grid.py --note-only",
            "uv run pytest tests/data/test_copy_trade_entry_filter_grid.py -q",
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


def _recorded_path(path: Path) -> str:
    """Path recorded in the artifact: repo-relative under the repo, else as given."""

    candidate = Path(path)
    try:
        return candidate.resolve().relative_to(ROOT.resolve()).as_posix()
    except ValueError:
        return str(path)


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--registration", type=Path, default=DEFAULT_REGISTRATION)
    parser.add_argument(
        "--stage3-artifact", type=Path, default=DEFAULT_STAGE3_ARTIFACT
    )
    parser.add_argument("--trades", type=Path, default=DEFAULT_TRADES)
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
    registration, digest = load_registration(args.registration)
    stage3 = load_stage3_artifact(args.stage3_artifact, registration=registration)
    stage3_sha = _sha256_file(args.stage3_artifact)
    loaded = load_rows(args.trades, registration=registration)
    artifact = build_artifact(
        registration=registration,
        registration_sha256=digest,
        stage3_artifact_path=_recorded_path(args.stage3_artifact),
        stage3_artifact_sha256=stage3_sha,
        trades_path=_recorded_path(args.trades),
        rows_sha256=loaded["rows_sha256"],
        rows_count=loaded["rows_count"],
        factor_version=str(registration["inputs"]["factor_data_version"]),
        stage3=stage3,
        rows=loaded["rows"],
    )
    _atomic_write_json(artifact, output)
    _atomic_write_text(render_note(artifact), note)
    print(
        "copy_trade_entry_filter_grid: "
        f"artifact={_display_path(output)} note={_display_path(note)} "
        f"primary_rejections={artifact['grid']['primary']['n_reject']} "
        f"bh_rejections={artifact['grid']['descriptive_fdr']['n_reject']}"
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
    if artifact.get("registration_sha256") not in PINNED_REGISTRATION_SHA256:
        raise RunnerError(
            f"artifact {args.output} carries registration digest "
            f"{artifact.get('registration_sha256')!r} != a pinned registration; "
            "refusing to render a note"
        )
    for key in ("inputs", "grid", "replication", "fees", "generated_from"):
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
        print(f"copy_trade_entry_filter_grid: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

