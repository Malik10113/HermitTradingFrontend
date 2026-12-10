#!/usr/bin/env python3
"""Stage 3 entry-filter study runner: one pre-signal band at a time.

Reads the Stage 1 attribution trade rows, verifies the Stage 1 artifact's
registration hash and data version against the frozen Stage 1 registration,
then runs the frozen family x cohort x delay x selection-mode matrix through
``backend.data.copy_trade.entry_filters.run_matrix``.  Writes one deterministic
JSON artifact and a research note rendered from that artifact only.

The study is a diagnostic comparison.  It places no order, uses no venue
credential and makes no claim that any filter improves returns or should be
traded.  Fees are unavailable in the tape and stay ``null``; every money figure
excludes fees.

Usage:
    uv run python scripts/copy_trade_entry_filters.py
    uv run python scripts/copy_trade_entry_filters.py --cohort A --delay 30
    uv run python scripts/copy_trade_entry_filters.py --family price_band --mode expanding
    uv run python scripts/copy_trade_entry_filters.py --note-only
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
from backend.data.copy_trade import entry_filter_contracts as contracts
from backend.data.copy_trade.entry_filter_contracts import registration_hash
from backend.data.copy_trade.entry_filters import run_matrix
from backend.data.versions import factor_data_version

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_TRADES = (
    ROOT / "var" / "factors" / "copy_trade_entry_attribution_trades.parquet"
)
DEFAULT_STAGE1_ARTIFACT = ROOT / "var" / "factors" / "copy_trade_entry_attribution.json"
DEFAULT_OUTPUT = ROOT / "var" / "factors" / "copy_trade_entry_filters.json"
DEFAULT_NOTE = ROOT / "var" / "factors" / "copy_trade_entry_filters_note.md"

ARTIFACT_SCHEMA = "copy_trade_entry_filters_v1"
STAGE1_SCHEMA = "copy_trade_entry_attribution_v1"
STAGE1_REGENERATE = "uv run python scripts/copy_trade_entry_attribution.py"
NO_MONTH_DIMENSION = "no_month_dimension"

#: Runtime pin of the frozen Stage 3 registration.  A changed document is a
#: different study; fail closed before reading any input.
FROZEN_REGISTRATION_SHA256 = (
    "sha256:be0d9f5d9055c06df03db7f13ce1e41e83ebf56c3eb2f6b05db8928d5a6d5ae3"
)

#: Floats rounded to ten decimals so a small p-value is not stored as 0.0.
_P_VALUE_KEYS = frozenset({"p_raw", "p_adj", "p_adjusted", "p_two_sided"})
_PUBLIC_DECIMALS = 6
_P_VALUE_DECIMALS = 10

#: Columns the library reads.  ``holding_seconds`` and ``exit_kind`` feed
#: ``summarise_rows``; the rest feed the filter and the monthly aggregation.
TRADE_COLUMNS: tuple[str, ...] = (
    "cohort",
    "delay_seconds",
    "condition_id",
    "decision_month",
    "exit_ts",
    "signal_price",
    "wallet_settlement_roi",
    "wallet_insufficient_history",
    "exit_kind",
    "holding_seconds",
    "net_pnl_excl_fees_usd",
)

COHORT_ORDER: tuple[str, ...] = ("A", "B")


def _fail(message: str) -> None:
    raise ValueError(message)


def _stage3_registration() -> str:
    """The Stage 3 registration hash, pinned: a changed file is a new study."""

    stage3 = _prefixed(registration_hash(contracts.load_registration()))
    if stage3 != FROZEN_REGISTRATION_SHA256:
        _fail(
            "Stage 3 registration hash mismatch for "
            f"{_display_path(contracts.REGISTRATION_PATH)}: {stage3!r} != pinned "
            f"{FROZEN_REGISTRATION_SHA256!r}; the frozen study changed, so this "
            "runner refuses to write an artifact"
        )
    return stage3


def _display_path(path: Path) -> str:
    """Repo-relative path when possible, else the bare file name."""

    candidate = Path(path)
    try:
        return candidate.relative_to(ROOT).as_posix()
    except ValueError:
        return candidate.name


def _prefixed(digest: str) -> str:
    """``sha256:<hex>`` for a bare hex digest; idempotent on a prefixed value."""

    return digest if digest.startswith("sha256:") else f"sha256:{digest}"


def _clean(value: Any, *, key: str | None = None) -> Any:
    """JSON-safe copy: numpy scalars unwrapped, floats rounded, NaN -> None.

    Ordinary floats keep six decimals; p-values keep ten so a small p is not
    silently stored as ``0.0``.
    """

    if isinstance(value, Mapping):
        return {str(name): _clean(item, key=str(name)) for name, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(item, key=key) for item in value]
    if isinstance(value, bool) or value is None or isinstance(value, (str, int)):
        return value
    if hasattr(value, "item") and callable(value.item):
        # numpy / polars scalars: ``item`` gives the nearest Python type.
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


# ---------------------------------------------------------------------------
# Stage 1 inputs
# ---------------------------------------------------------------------------


def load_stage1_artifact(path: Path) -> dict[str, Any]:
    """Load and verify the Stage 1 artifact; fail closed, never fall back."""

    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        _fail(
            f"cannot read the Stage 1 artifact {path}: {error}; "
            f"regenerate it with: {STAGE1_REGENERATE}"
        )
    if not isinstance(payload, dict):
        _fail(
            f"Stage 1 artifact {path} is not a JSON object; "
            f"regenerate it with: {STAGE1_REGENERATE}"
        )
    if payload.get("schema") != STAGE1_SCHEMA:
        _fail(
            f"Stage 1 artifact schema is {payload.get('schema')!r}, expected "
            f"{STAGE1_SCHEMA!r}; regenerate it with: {STAGE1_REGENERATE}"
        )

    generated = payload.get("generated_from")
    if not isinstance(generated, dict):
        _fail(
            f"Stage 1 artifact {path} has no 'generated_from' object; "
            f"regenerate it with: {STAGE1_REGENERATE}"
        )
    registration_sha256 = generated.get("registration_sha256")
    data_version = generated.get("factor_data_version")
    registration_path = generated.get("registration_path")
    for key, value in (
        ("generated_from.registration_sha256", registration_sha256),
        ("generated_from.factor_data_version", data_version),
        ("generated_from.registration_path", registration_path),
    ):
        if not isinstance(value, str) or not value:
            _fail(
                f"Stage 1 artifact {path} does not expose {key}; "
                f"regenerate it with: {STAGE1_REGENERATE}"
            )

    spec_path = Path(registration_path)
    if not spec_path.is_absolute():
        spec_path = ROOT / spec_path
    try:
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        _fail(
            f"cannot read the Stage 1 registration {spec_path}: {error}; "
            f"regenerate it with: {STAGE1_REGENERATE}"
        )
    if not isinstance(spec, dict):
        _fail(f"Stage 1 registration {spec_path} is not a JSON object")

    expected = _prefixed(registration_hash(spec))
    recorded = _prefixed(str(registration_sha256))
    if recorded != expected:
        _fail(
            "Stage 1 artifact registration hash mismatch: "
            f"{recorded!r} != recomputed {expected!r}; the artifact no longer "
            "matches the frozen Stage 1 registration. Regenerate it with: "
            f"{STAGE1_REGENERATE}"
        )

    return {
        "registration_sha256": recorded,
        "data_version": str(data_version),
        "registration_path": _display_path(spec_path),
        "rows_written": _stage1_rows_written(payload),
        "cohort_rows": _stage1_cohort_rows(payload),
    }


def _stage1_rows_written(payload: Mapping[str, Any]) -> int | None:
    """``diagnostics.rows_written`` when the Stage 1 artifact reports it."""

    diagnostics = payload.get("diagnostics")
    if not isinstance(diagnostics, Mapping):
        return None
    value = diagnostics.get("rows_written")
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _stage1_cohort_rows(payload: Mapping[str, Any]) -> dict[str, int]:
    """Per-cohort row totals, summed from each cohort's per-delay ``filled``.

    The Stage 1 artifact has no explicit per-cohort row field; ``filled`` is
    the row count it reports for that cohort at that delay.
    """

    cohorts = payload.get("cohorts")
    if not isinstance(cohorts, Mapping):
        return {}
    totals: dict[str, int] = {}
    for cohort, entry in cohorts.items():
        if not isinstance(entry, Mapping):
            continue
        delays = entry.get("delays")
        if not isinstance(delays, list) or not delays:
            continue
        counts = [
            delay.get("filled")
            for delay in delays
            if isinstance(delay, Mapping)
        ]
        if len(counts) != len(delays) or any(
            isinstance(value, bool) or not isinstance(value, int) for value in counts
        ):
            continue
        totals[str(cohort)] = int(sum(counts))
    return totals


def stage1_row_count(stage1: Mapping[str, Any]) -> tuple[int | None, str]:
    """The row count the Stage 1 artifact implies, and where it came from.

    The per-cohort totals (summed from each cohort's per-delay ``filled``) are
    preferred because they cover the whole trade file; ``rows_written`` is the
    fallback.  ``None`` means the artifact exposes no row count at all, and the
    caller records the parquet's own count with that fact.
    """

    cohort_rows = stage1.get("cohort_rows") or {}
    if cohort_rows:
        return int(sum(cohort_rows.values())), "cohorts_delays_filled_sum"
    rows_written = stage1.get("rows_written")
    if isinstance(rows_written, int) and not isinstance(rows_written, bool):
        return rows_written, "diagnostics.rows_written"
    return None, "unavailable"


def load_rows(path: Path) -> dict[str, Any]:
    """The trade rows the library needs, their count and their byte hash."""

    path = Path(path)
    try:
        raw = path.read_bytes()
        frame = pl.read_parquet(path)
    except (OSError, pl.exceptions.PolarsError) as error:
        _fail(
            f"cannot read the trade rows {path}: {error}; "
            f"regenerate them with: {STAGE1_REGENERATE}"
        )
    missing = [name for name in TRADE_COLUMNS if name not in frame.columns]
    if missing:
        _fail(
            f"trade rows {path} are missing the columns {missing}; "
            f"regenerate them with: {STAGE1_REGENERATE}"
        )
    return {
        "rows": frame.select(list(TRADE_COLUMNS)).to_dicts(),
        "trades_rows": int(frame.height),
        "trades_sha256": "sha256:" + hashlib.sha256(raw).hexdigest(),
    }


# ---------------------------------------------------------------------------
# selection
# ---------------------------------------------------------------------------


def _ordered(requested: Sequence[str] | None, order: Sequence[str], name: str) -> list[str]:
    """``order`` filtered to ``requested``; an unknown value is a hard error."""

    if not requested:
        return list(order)
    unknown = sorted(set(requested) - set(order))
    if unknown:
        _fail(f"unregistered {name}: {unknown}; registered values are {list(order)}")
    return [value for value in order if value in requested]


def _ordered_delays(requested: Sequence[int] | None) -> list[int]:
    if not requested:
        return list(contracts.DELAYS_SECONDS)
    unknown = sorted(set(requested) - set(contracts.DELAYS_SECONDS))
    if unknown:
        _fail(
            f"unregistered delays: {unknown}; registered delays are "
            f"{list(contracts.DELAYS_SECONDS)}"
        )
    return [delay for delay in contracts.DELAYS_SECONDS if delay in requested]


def modes_for_cohort(cohort: str, requested: str | None) -> list[str]:
    """The selection modes this cohort may run, honouring an explicit request."""

    registered = contracts.COHORT_MODES[cohort]
    if requested is None:
        return list(registered)
    if requested not in registered:
        if cohort == "B":
            _fail(
                f"cohort B has no per-month decision point: reason "
                f"{NO_MONTH_DIMENSION}; mode {requested!r} is not registered for "
                f"cohort B (registered: {list(registered)})"
            )
        _fail(
            f"mode {requested!r} is not registered for cohort {cohort} "
            f"(registered: {list(registered)})"
        )
    return [requested]


def build_cells(
    rows: Sequence[Mapping[str, Any]],
    *,
    families: Sequence[str],
    cohorts: Sequence[str],
    delays: Sequence[int],
    modes: Mapping[str, Sequence[str]],
) -> list[dict[str, Any]]:
    """Every requested matrix cell, in registration order."""

    cells: list[dict[str, Any]] = []
    for family in families:
        for cohort in cohorts:
            for delay in delays:
                for mode in modes[cohort]:
                    cell = run_matrix(
                        rows,
                        family=family,
                        cohort=cohort,
                        delay_s=delay,
                        mode=mode,
                        min_selection_trades=contracts.MIN_SELECTION_TRADES,
                    )
                    assert cell["cohort"] == cohort
                    cells.append(cell)
    return cells


def assemble_artifact(
    *,
    registration_sha256: str,
    source: Mapping[str, Any],
    cells: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """The artifact the note and every later reader is rendered from."""

    return _clean(
        {
            "schema": ARTIFACT_SCHEMA,
            "registration_sha256": registration_sha256,
            "source": dict(source),
            "generated_from": {
                "code_version": config.code_version(),
                "python": sys.version.split()[0],
                "polars": pl.__version__,
            },
            "cells": list(cells),
            "fees": "null_not_available",
        }
    )


# ---------------------------------------------------------------------------
# note (rendered from the artifact only)
# ---------------------------------------------------------------------------


def _cell(
    cells: Sequence[Mapping[str, Any]],
    *,
    family: str,
    cohort: str,
    delay: int,
    mode: str,
) -> Mapping[str, Any] | None:
    for cell in cells:
        if (
            cell["family"] == family
            and cell["cohort"] == cohort
            and int(cell["delay_s"]) == delay
            and cell["mode"] == mode
        ):
            return cell
    return None


def _spec(cell: Mapping[str, Any], label: str) -> Mapping[str, Any] | None:
    for spec in cell["specs"]:
        if spec["label"] == label:
            return spec
    return None


def _dollars(value: Any) -> str:
    if value is None:
        return "n/a"
    return f"{float(value):,.2f}"


def _p(value: Any) -> str:
    if value is None:
        return "n/a"
    # Four significant digits: a tiny p keeps its magnitude instead of
    # printing as 0.0000.
    return f"{float(value):.4g}"


def _display(label: Any) -> str:
    """The human band label; the frozen id is a key, not display text."""

    return contracts.DISPLAY_LABEL.get(str(label), str(label))


def _int(value: Any) -> str:
    if value is None:
        return "n/a"
    return f"{int(value)}"


def render_note(artifact: Mapping[str, Any]) -> str:
    """Markdown note built only from ``artifact``; no number is invented."""

    source = artifact["source"]
    cells = artifact["cells"]
    lines: list[str] = [
        "# Copy-trade entry filters — Stage 3 note",
        "",
        f"Artifact schema: `{artifact['schema']}`.",
        "",
        f"Stage 3 registration: `{artifact['registration_sha256']}`.",
        "",
        f"Stage 1 factor data version: `{source['stage1_factor_data_version']}`.",
        "",
        f"Current factor data version: `{source['current_factor_data_version']}`.",
        "",
        f"Stage 1 artifact: `{source['stage1_artifact']}` (trades: `{source['trades']}`).",
        "",
        f"Trade rows: {source.get('trades_rows', 'not recorded')} "
        f"(`{source.get('trades_sha256', 'not recorded')}`).",
        "",
        (
            f"Stage 1 row count: {source['stage1_rows']} "
            f"(`{source['stage1_rows_source']}`)."
            if source.get("stage1_rows") is not None
            else "Stage 1 artifact reports no row count; the trade row count "
            "above is recorded from the parquet alone."
        ),
        "",
        "Fees: `null_not_available` — every net figure in this note excludes fees.",
        "",
    ]

    families: list[str] = []
    for cell in cells:
        if cell["family"] not in families:
            families.append(cell["family"])
    cohorts = [cohort for cohort in COHORT_ORDER if any(c["cohort"] == cohort for c in cells)]

    lines.append("## Filter grids")
    lines.append("")
    for family in families:
        labels: list[str] = []
        for cell in cells:
            if cell["family"] != family:
                continue
            for spec in cell["specs"]:
                display = _display(spec["label"])
                if display not in labels:
                    labels.append(display)
        rendered = ", ".join(f"`{label}`" for label in labels)
        lines.append(f"- `{family}` bands, in registration order: {rendered}.")
    lines.append("")
    lines.append(
        "One band is tested at a time; no combination of bands is formed. "
        "`full_sample` nets every band's rows in sample (an in-sample upper "
        "bound); `expanding` selects a month only on months strictly before it."
    )
    lines.append("")
    lines.append(
        "The paired p-values compare a band's monthly net with the all-rows "
        "baseline on shared months, lag 0 (Newey-West); `full_sample` uses every "
        "shared month, while `expanding` uses only the months its walk-forward "
        "path selected. Raw p-values are Holm-adjusted within the cell."
    )
    lines.append("")

    for cohort in cohorts:
        suffix = " (hindsight set, not a selector)" if cohort == "B" else ""
        for family in families:
            lines.append(f"## Cohort {cohort} — `{family}`{suffix}")
            lines.append("")
            header = (
                "| Delay s | Band | Kept n | Unresolved | Baseline n | Baseline net "
                "| Full-sample net | Paired p (Holm), full sample "
                "| Expanding selected n | Expanding selected net "
                "| Paired p (Holm), expanding selected months |"
            )
            lines.append(header)
            lines.append(
                "|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"
            )
            for delay in sorted(
                {int(cell["delay_s"]) for cell in cells if cell["family"] == family and cell["cohort"] == cohort}
            ):
                full = _cell(
                    cells, family=family, cohort=cohort, delay=delay, mode="full_sample"
                )
                expanding = _cell(
                    cells, family=family, cohort=cohort, delay=delay, mode="expanding"
                )
                anchor = full if full is not None else expanding
                assert anchor is not None
                baseline = anchor["baseline"]
                for spec in anchor["specs"]:
                    raw_label = spec["label"]
                    label = _display(raw_label)
                    full_spec = _spec(full, raw_label) if full is not None else None
                    expanding_spec = (
                        _spec(expanding, raw_label) if expanding is not None else None
                    )
                    lines.append(
                        "| {delay} | `{label}` | {kept} | {unresolved} | {bn} | {bnet} "
                        "| {fnet} | {fp} | {en} | {enet} | {ep} |".format(
                            delay=delay,
                            label=label,
                            kept=_int(spec["coverage"]["kept"]),
                            unresolved=_int(spec["evaluated"]["unresolved"]),
                            bn=_int(baseline["n"]),
                            bnet=_dollars(baseline["net_pnl_usd"]),
                            fnet=(
                                _dollars(full_spec["evaluated"]["net_pnl_usd"])
                                if full_spec is not None
                                else "not run"
                            ),
                            fp=(
                                _p(full_spec["p_adj"])
                                if full_spec is not None
                                else "not run"
                            ),
                            en=(
                                _int(expanding_spec["walk_forward"]["selected_n"])
                                if expanding_spec is not None
                                else "not run"
                            ),
                            enet=(
                                _dollars(
                                    expanding_spec["walk_forward"]["selected_net_pnl_usd"]
                                )
                                if expanding_spec is not None
                                else "not run"
                            ),
                            ep=(
                                _p(expanding_spec["p_adj"])
                                if expanding_spec is not None
                                else "not run"
                            ),
                        )
                    )
            lines.append("")

    lines.append("## Clustered interval at the 30 s delay")
    lines.append("")
    lines.append(
        "| Cohort | Family | Band | n resolved | Mean net | CI low | CI high "
        "| Clusters | Unresolved |"
    )
    lines.append("|---|---|---|---:|---:|---:|---:|---:|---:|")
    interval_rows = 0
    for cohort in cohorts:
        for family in families:
            cell = _cell(cells, family=family, cohort=cohort, delay=30, mode="full_sample")
            if cell is None:
                cell = _cell(
                    cells, family=family, cohort=cohort, delay=30, mode="expanding"
                )
            if cell is None:
                continue
            for spec in cell["specs"]:
                interval_rows += 1
                evaluated = spec["evaluated"]
                interval = evaluated["clustered_ci"] or {}
                lines.append(
                    "| {cohort} | `{family}` | `{label}` | {n} | {mean} | {low} "
                    "| {high} | {clusters} | {unresolved} |".format(
                        cohort=cohort,
                        family=family,
                        label=_display(spec["label"]),
                        n=_int(evaluated["n_resolved"]),
                        mean=_dollars(evaluated["mean_pnl_usd"]),
                        low=_dollars(interval.get("ci_low")),
                        high=_dollars(interval.get("ci_high")),
                        clusters=_int(interval.get("n_clusters")),
                        unresolved=_int(evaluated["unresolved"]),
                    )
                )
    if interval_rows == 0:
        lines.append("")
        lines.append("The 30 s delay is not present in this artifact.")
    lines.append("")

    lines.append("## Limits and statements")
    lines.append("")
    lines.append("- Fees are null; every net figure excludes fees.")
    lines.append(
        "- Cohort B is a hindsight wallet set with no per-month decision point; it "
        "is not a selector available in real time."
    )
    lines.append(
        "- `full_sample` is an in-sample upper bound, not a real-time selector; "
        "only `expanding` acts on months strictly before the month it decides."
    )
    lines.append(
        "- Unresolved rows are counted and excluded from net, never zeroed; the "
        "unresolved column reports them."
    )
    lines.append(
        "- This is a diagnostic comparison; it makes no claim that any filter "
        "improves returns, generalises out of sample, or should be traded."
    )
    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# IO
# ---------------------------------------------------------------------------


def _atomic_write_text(path: Path, text: str) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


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


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--family",
        action="append",
        choices=contracts.FILTER_FAMILIES,
        default=None,
        help="filter family to run (repeatable; default: every registered family)",
    )
    parser.add_argument(
        "--cohort",
        action="append",
        choices=COHORT_ORDER,
        default=None,
        help="cohort to run (repeatable; default: both)",
    )
    parser.add_argument(
        "--delay",
        action="append",
        type=int,
        default=None,
        help="delay in seconds (repeatable; default: the registered ladder)",
    )
    parser.add_argument(
        "--mode",
        choices=contracts.SELECTION_MODES,
        default=None,
        help="selection mode (default: each cohort's registered modes)",
    )
    parser.add_argument("--trades", type=Path, default=DEFAULT_TRADES)
    parser.add_argument(
        "--stage1-artifact", type=Path, default=DEFAULT_STAGE1_ARTIFACT
    )
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--note", type=Path, default=DEFAULT_NOTE)
    parser.add_argument("--note-only", action="store_true")
    return parser


def run(args: argparse.Namespace) -> int:
    families = _ordered(args.family, contracts.FILTER_FAMILIES, "filter families")
    cohorts = _ordered(args.cohort, COHORT_ORDER, "cohorts")
    delays = _ordered_delays(args.delay)
    # Resolve and validate every cohort's mode before any input is read, so a
    # rejected selection cannot leave a stale artifact behind.
    modes = {cohort: modes_for_cohort(cohort, args.mode) for cohort in cohorts}

    stage3 = _stage3_registration()
    stage1 = load_stage1_artifact(args.stage1_artifact)
    current_version = factor_data_version()
    if stage1["data_version"] != current_version:
        _fail(
            f"Stage 1 artifact {_display_path(args.stage1_artifact)} carries factor "
            f"data version {stage1['data_version']!r} but the current factor data "
            f"version is {current_version!r}; the artifact was built from "
            f"different inputs. Regenerate it with: {STAGE1_REGENERATE}"
        )
    loaded = load_rows(args.trades)
    rows = loaded["rows"]

    expected_rows, rows_source = stage1_row_count(stage1)
    if expected_rows is not None and loaded["trades_rows"] != expected_rows:
        _fail(
            f"trade rows {args.trades} hold {loaded['trades_rows']} rows but the "
            f"Stage 1 artifact reports {expected_rows} for the same cohort set "
            f"({rows_source}); the parquet and the artifact are from different "
            f"runs. Regenerate both with: {STAGE1_REGENERATE}"
        )

    cells = build_cells(
        rows, families=families, cohorts=cohorts, delays=delays, modes=modes
    )
    artifact = assemble_artifact(
        registration_sha256=stage3,
        source={
            "trades": _display_path(args.trades),
            "trades_sha256": loaded["trades_sha256"],
            "trades_rows": loaded["trades_rows"],
            "stage1_artifact": _display_path(args.stage1_artifact),
            "stage1_registration_sha256": stage1["registration_sha256"],
            "stage1_rows": expected_rows,
            "stage1_rows_source": rows_source,
            "stage1_factor_data_version": stage1["data_version"],
            "current_factor_data_version": current_version,
        },
        cells=cells,
    )
    _atomic_write_json(args.output, artifact)
    _atomic_write_text(args.note, render_note(artifact))
    print(
        "copy_trade_entry_filters: "
        f"artifact={args.output} note={args.note} cells={len(cells)}"
    )
    return 0


def run_note_only(args: argparse.Namespace) -> int:
    try:
        artifact = json.loads(Path(args.output).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        _fail(f"cannot read the artifact {args.output}: {error}")
    if not isinstance(artifact, dict):
        _fail(f"artifact {args.output} is not a JSON object")
    if artifact.get("schema") != ARTIFACT_SCHEMA:
        _fail(
            f"artifact schema is {artifact.get('schema')!r}, expected "
            f"{ARTIFACT_SCHEMA!r}"
        )
    expected = _stage3_registration()
    if artifact.get("registration_sha256") != expected:
        _fail(
            "artifact registration hash mismatch: "
            f"{artifact.get('registration_sha256')!r} != {expected!r}; rerun the "
            "study with: uv run python scripts/copy_trade_entry_filters.py"
        )
    _atomic_write_text(args.note, render_note(artifact))
    print(f"copy_trade_entry_filters: note={args.note}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.note_only:
            return run_note_only(args)
        return run(args)
    except (ValueError, KeyError, OSError, pl.exceptions.PolarsError) as error:
        print(f"copy_trade_entry_filters: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
