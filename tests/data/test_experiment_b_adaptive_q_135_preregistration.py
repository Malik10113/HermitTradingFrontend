"""The frozen Experiment B adaptive-q 1/3/5 pre-registration (exploratory).

This is a *new exploratory* registration, written after the first adaptive-q run
was seen.  It freezes a second procedure — a smaller grid (`0.01, 0.03, 0.05`)
and a shorter warm-up (6 panel month-ends) — before its own run, so that its
grid and warm-up cannot be tuned to its own result.  Because it was proposed
after earlier results on the same panel, it is marked `exploratory` and cannot
confirm anything; these tests pin that label as firmly as the numbers.

These tests read the two checked-in files only — never the pilot artifact,
`var/`, the sibling repository or the network — and pin: every frozen value, the
`exploratory` mode, the hash printed in the note, and the absence of any
verdict-shaped key.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from backend.data.factors.preregistration import preregistration_hash

REPO_ROOT = Path(__file__).resolve().parents[2]
SPEC_PATH = (
    REPO_ROOT / "docs" / "experiment_b_adaptive_q_135_preregistration.json"
)
DOC_PATH = (
    REPO_ROOT
    / "docs"
    / "EXPERIMENT_B_ADAPTIVE_Q_135_PREREGISTRATION_2026-12-03.md"
)

SHA_PATTERN = re.compile(r"sha256:[0-9a-f]{64}")
FORBIDDEN_KEYS = {"verdict", "p_value", "pvalue", "reject", "significant"}


@pytest.fixture(scope="module")
def spec() -> dict[str, Any]:
    return json.loads(SPEC_PATH.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def note() -> str:
    return DOC_PATH.read_text(encoding="utf-8")


def _keys(value: Any):
    """Every mapping key in ``value``, recursively."""

    if isinstance(value, dict):
        for key, inner in value.items():
            yield key
            yield from _keys(inner)
    elif isinstance(value, list):
        for inner in value:
            yield from _keys(inner)


def test_schema_id_date_and_mode(spec: dict[str, Any]) -> None:
    assert spec["schema_version"] == "adaptive_q_preregistration_v1"
    assert spec["id"] == "experiment-b-adaptive-q-135-2026-12-03"
    assert spec["registered_utc"] == "2026-12-03"
    assert spec["mode"] == "exploratory"


def test_procedure_is_frozen(spec: dict[str, Any]) -> None:
    procedure = spec["procedure"]
    assert procedure == {
        "name": "adaptive_q_rolling_cohort",
        "q_grid": [0.01, 0.03, 0.05],
        "selection_criterion": "highest_mean_past_paired_diff",
        "tie_break": "smallest_q",
        "warmup_months": 6,
        "min_closed_months": 6,
        "window": "next_trading_2",
        "decision_delay_days": 7,
        "eligibility": {
            "activity_days": 31,
            "min_resolved_markets": 20,
            "min_notional_usd": 10000,
        },
        "ranking_metric": "shrunk_roi",
        "baseline": "active_10k",
        "gap_rule": "may_to_same_year_aug_sep",
    }
    assert procedure["q_grid"] == [0.01, 0.03, 0.05]
    assert procedure["warmup_months"] == 6
    assert procedure["min_closed_months"] == 6


def test_test_multiplicity_overlap_reference(spec: dict[str, Any]) -> None:
    assert spec["test"] == {
        "metric": "paired_month_mean_roi_diff",
        "sided": "two_sided",
        "df": "n_minus_1",
        "alpha": 0.05,
    }
    assert spec["multiplicity"] == {
        "family": "primary",
        "method": "none",
        "family_size": 1,
    }
    assert spec["overlap"] == {"method": "newey_west", "lag": 1}
    assert spec["reference"] == {"distribution": "student_t", "df": "n_minus_1"}
    assert spec["comparators"] == (
        "fixed_q_pilot_and_first_adaptive_run_descriptive_only"
    )


def test_note_hash_matches_registration(spec: dict[str, Any], note: str) -> None:
    hashes = SHA_PATTERN.findall(note)
    assert len(hashes) == 1, hashes
    assert "sha256:" + preregistration_hash(spec) == hashes[0]


def test_note_contains_exactly_one_sha_token(note: str) -> None:
    assert note.count("sha256:") == 1


def test_no_verdict_shaped_keys(spec: dict[str, Any]) -> None:
    offending = sorted({key for key in _keys(spec) if key.lower() in FORBIDDEN_KEYS})
    assert offending == []


def test_note_states_the_required_guarantees(note: str) -> None:
    lowered = note.lower()
    assert "no lookahead" in lowered
    assert "no verdict" in lowered
    assert "descriptive" in lowered
    assert "exploratory" in lowered
