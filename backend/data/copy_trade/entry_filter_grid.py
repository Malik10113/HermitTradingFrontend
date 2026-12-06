"""Grid-wide multiplicity and holdout replication for the Stage 3 filters.

The Stage 3 study corrected p-values only within each
``family x cohort x delay x mode`` cell. This module supplies the two pieces
its follow-up registration fixes in writing:

* flatten the frozen Stage 3 artifact into one family of spec-level tests and
  correct that whole family with the shared step procedures;
* assign each market (``condition_id``) to a deterministic selection or
  holdout half and recompute a frozen cell on each half.

It never re-selects a band, re-edges a band, adds a delay or edits the Stage 3
artifact. A missing cell or band is an error, never a silent skip.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from typing import Any

from backend.data.copy_trade.entry_filters import run_matrix
from backend.data.factors.walkforward_stats import adjust_p_values

__all__ = [
    "CELL_KEYS",
    "cell_minima",
    "correct_family",
    "split_of_condition",
    "spec_tests",
    "survivors",
    "replicate_cell",
]

#: Columns that identify one Stage 3 matrix cell.
CELL_KEYS: tuple[str, ...] = ("cohort", "delay_s", "family", "mode")


class GridError(ValueError):
    """A frozen input or rule did not hold."""


def _cell_key(cell: Mapping[str, Any]) -> tuple[str, int, str, str]:
    try:
        return (
            str(cell["cohort"]),
            int(cell["delay_s"]),
            str(cell["family"]),
            str(cell["mode"]),
        )
    except (KeyError, TypeError, ValueError) as error:
        raise GridError(f"cell has no complete key: {error}") from error


def spec_tests(artifact: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Every spec-level test in the artifact, in artifact order.

    A test carries the cell key, the band label, the stored raw and within-cell
    adjusted p-value. ``p_raw`` may be ``None`` (not evaluable); the correction
    then excludes it from the family but keeps its aligned entry.
    """

    cells = artifact.get("cells")
    if not isinstance(cells, Sequence) or isinstance(cells, (str, bytes)):
        raise GridError("artifact has no cells sequence")
    tests: list[dict[str, Any]] = []
    for cell in cells:
        if not isinstance(cell, Mapping):
            raise GridError("artifact cell is not an object")
        cohort, delay_s, family, mode = _cell_key(cell)
        specs = cell.get("specs")
        if not isinstance(specs, Sequence) or isinstance(specs, (str, bytes)):
            raise GridError(f"cell {cohort}/{delay_s}/{family}/{mode} has no specs")
        for spec in specs:
            if not isinstance(spec, Mapping) or "label" not in spec:
                raise GridError("spec has no label")
            tests.append(
                {
                    "cohort": cohort,
                    "delay_s": delay_s,
                    "family": family,
                    "mode": mode,
                    "label": str(spec["label"]),
                    "p_raw": spec.get("p_raw"),
                    "p_adj": spec.get("p_adj"),
                }
            )
    if not tests:
        raise GridError("artifact has no spec tests")
    return tests


def correct_family(
    tests: Sequence[Mapping[str, Any]],
    *,
    method: str,
    alpha: float,
) -> dict[str, Any]:
    """Correct ``p_raw`` over the whole input family, preserving order."""

    corrected = adjust_p_values(
        [test.get("p_raw") for test in tests], method=method, alpha=alpha
    )
    rows: list[dict[str, Any]] = []
    for test, result in zip(tests, corrected["tests"]):
        rows.append(
            {
                "cohort": test["cohort"],
                "delay_s": test["delay_s"],
                "family": test["family"],
                "mode": test["mode"],
                "label": test["label"],
                "p_raw": result["p_raw"],
                "p_adjusted": result["p_adjusted"],
                "reject": result["reject"],
            }
        )
    return {
        "method": corrected["method"],
        "alpha": corrected["alpha"],
        "family_size": corrected["family_size"],
        "n_missing": corrected["n_missing"],
        "n_reject": sum(1 for row in rows if row["reject"] is True),
        "tests": rows,
    }


def cell_minima(tests: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """One value per cell: the smallest available raw p among its bands."""

    grouped: dict[tuple[str, int, str, str], dict[str, Any]] = {}
    for test in tests:
        key = (
            str(test["cohort"]),
            int(test["delay_s"]),
            str(test["family"]),
            str(test["mode"]),
        )
        entry = grouped.setdefault(
            key,
            {
                "cohort": key[0],
                "delay_s": key[1],
                "family": key[2],
                "mode": key[3],
                "p_raw": None,
                "label": None,
                "n_tests": 0,
            },
        )
        p_raw = test.get("p_raw")
        if p_raw is None:
            continue
        entry["n_tests"] += 1
        value = float(p_raw)
        if entry["p_raw"] is None or value < entry["p_raw"]:
            entry["p_raw"] = value
            entry["label"] = str(test["label"])
    return [grouped[key] for key in sorted(grouped)]


def split_of_condition(condition_id: str) -> str:
    """Deterministic market split: first hash byte below 128 is selection."""

    digest = hashlib.sha256(str(condition_id).encode("utf-8")).digest()
    return "selection" if digest[0] < 128 else "holdout"


def survivors(
    tests: Sequence[Mapping[str, Any]], *, mode: str, threshold: float
) -> list[dict[str, Any]]:
    """Specs whose stored within-cell ``p_adj`` is below ``threshold``."""

    found = [
        dict(test)
        for test in tests
        if str(test["mode"]) == mode
        and test.get("p_adj") is not None
        and float(test["p_adj"]) < threshold
    ]
    return sorted(
        found,
        key=lambda test: (
            str(test["cohort"]),
            int(test["delay_s"]),
            str(test["family"]),
            str(test["label"]),
        ),
    )


def replicate_cell(
    rows: Sequence[Mapping[str, Any]],
    *,
    cohort: str,
    delay_s: int,
    family: str,
    mode: str,
    labels: Sequence[str],
    min_selection_trades: int,
) -> dict[str, Any]:
    """Recompute one frozen cell on the rows of one split.

    ``run_matrix`` filters only by cohort and delay; the caller passes the
    split's rows, so the baseline and every band are built inside that split.
    """

    cell = run_matrix(
        rows,
        family=family,
        cohort=cohort,
        delay_s=delay_s,
        mode=mode,
        min_selection_trades=min_selection_trades,
    )
    by_label = {spec["label"]: spec for spec in cell["specs"]}
    missing = [label for label in labels if label not in by_label]
    if missing:
        raise GridError(
            f"replicated band(s) {missing} are absent from "
            f"{cohort}/{delay_s}/{family}/{mode}"
        )
    return {
        "baseline": cell["baseline"],
        "n_rows": cell["n_rows"],
        "specs": [
            {
                "label": label,
                "evaluated": by_label[label]["evaluated"],
                "paired": by_label[label]["paired"],
                "paired_months": by_label[label]["paired_months"],
                "p_raw": by_label[label]["p_raw"],
                "p_adj": by_label[label]["p_adj"],
                "walk_forward": by_label[label]["walk_forward"],
            }
            for label in labels
        ],
    }
