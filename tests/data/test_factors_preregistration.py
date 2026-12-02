"""Tests for the frozen P0-b pre-registration loader and hash.

Every fixture below is a hand-written dictionary; nothing here reads the
sibling repository, the network or ``var/``.  The one file that is read is the
checked-in ``docs/p0b_preregistration.json``, and its hash is compared with the
``sha256:`` value printed in the registration document so the prose and the
machine contract cannot drift apart.
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path

import pytest

from backend.data.factors.preregistration import (
    SCHEMA_VERSION,
    PreregistrationError,
    canonicalise_preregistration,
    holdout_month_ends,
    hypotheses_for_family,
    load_preregistration,
    preregistration_hash,
    validate_preregistration,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
SPEC_PATH = REPO_ROOT / "docs" / "p0b_preregistration.json"
DOC_PATH = REPO_ROOT / "docs" / "P0B_PREREGISTRATION_2026-12-02.md"

COHORTS = (
    "a2_scalable_sharp",
    "a3_whale_sharp",
    "active_10k",
    "roi_only",
    "clv_only",
    "random_active",
)


def _spec() -> dict:
    """A valid registration, mirroring the checked-in document."""

    return {
        "schema_version": SCHEMA_VERSION,
        "id": "p0b-test",
        "registered_utc": "2026-12-02",
        "hypotheses": [
            {
                "id": "p0b-a2",
                "cohort": "a2_scalable_sharp",
                "baseline": "active_10k",
                "metric": "paired_month_mean_roi_diff",
                "direction": "two_sided",
                "horizon_months": 2,
                "decision_delay_days": 7,
                "family": "primary",
            },
            {
                "id": "p0b-a3",
                "cohort": "a3_whale_sharp",
                "baseline": "active_10k",
                "metric": "paired_month_mean_roi_diff",
                "direction": "two_sided",
                "horizon_months": 2,
                "decision_delay_days": 7,
                "family": "primary",
            },
        ],
        "evaluation": {
            "holdout_month_ends": [
                "2026-01",
                "2026-02",
                "2026-03",
                "2026-04",
                "2026-05",
                "2026-06",
                "2026-07",
                "2026-08",
                "2026-09",
                "2026-10",
            ]
        },
        "multiplicity": {"family": "primary", "method": "holm", "alpha": 0.05},
        "overlap": {"method": "newey_west", "lag": 1},
        "reference": {"distribution": "student_t", "df": "n_minus_1"},
    }


def _validated(spec: dict) -> None:
    validate_preregistration(spec, allowed_cohorts=COHORTS)


def _rejects(spec: dict, path: str) -> None:
    with pytest.raises(PreregistrationError) as excinfo:
        _validated(spec)
    assert path in str(excinfo.value), str(excinfo.value)


# ---------------------------------------------------------------------------
# the checked-in contract
# ---------------------------------------------------------------------------


def test_checked_in_spec_loads_and_validates() -> None:
    spec = load_preregistration(SPEC_PATH)

    assert spec["schema_version"] == SCHEMA_VERSION == "walkforward_preregistration_v2"
    assert spec["id"] == "p0b-2026-12-02"
    assert spec["registered_utc"] == "2026-12-02"
    assert spec["reference"] == {"distribution": "student_t", "df": "n_minus_1"}
    assert spec["multiplicity"] == {"family": "primary", "method": "holm", "alpha": 0.05}
    assert spec["overlap"] == {"method": "newey_west", "lag": 1}
    _validated(spec)
    assert [h["cohort"] for h in spec["hypotheses"]] == [
        "a2_scalable_sharp",
        "a3_whale_sharp",
    ]
    assert holdout_month_ends(spec)[0] == "2026-01"
    assert holdout_month_ends(spec)[-1] == "2026-10"
    assert len(holdout_month_ends(spec)) == 10


def test_checked_in_hash_matches_the_register_document() -> None:
    spec = load_preregistration(SPEC_PATH)
    digest = preregistration_hash(spec)

    text = DOC_PATH.read_text(encoding="utf-8")
    documented = re.findall(r"sha256:([0-9a-f]{64})", text)

    assert documented, "registration document carries no sha256:<hex> value"
    assert digest in documented
    assert len(set(documented)) == 1, "document prints more than one hash"


def test_checked_in_spec_round_trips_through_json() -> None:
    spec = load_preregistration(SPEC_PATH)
    text = json.dumps(spec)
    assert json.loads(text) == spec
    # and the canonical form of the reloaded copy hashes identically
    assert preregistration_hash(json.loads(text)) == preregistration_hash(spec)


# ---------------------------------------------------------------------------
# canonicalisation and hash
# ---------------------------------------------------------------------------


def test_canonical_form_is_order_invariant_but_semantics_sensitive() -> None:
    spec = _spec()

    reordered = {key: spec[key] for key in reversed(list(spec))}
    reordered["hypotheses"] = [dict(reversed(list(h.items()))) for h in spec["hypotheses"]]

    assert canonicalise_preregistration(reordered) == canonicalise_preregistration(spec)
    assert preregistration_hash(reordered) == preregistration_hash(spec)

    for mutate in (
        lambda s: s["multiplicity"].__setitem__("alpha", 0.1),
        lambda s: s["hypotheses"][0].__setitem__("horizon_months", 3),
        lambda s: s["evaluation"]["holdout_month_ends"].__setitem__(0, "2025-12"),
    ):
        changed = copy.deepcopy(spec)
        mutate(changed)
        assert preregistration_hash(changed) != preregistration_hash(spec)


def test_canonical_form_has_no_whitespace_and_no_trailing_newline() -> None:
    canonical = canonicalise_preregistration(_spec())
    assert " " not in canonical
    assert "\n" not in canonical
    assert not canonical.endswith("\n")


# ---------------------------------------------------------------------------
# top-level shape
# ---------------------------------------------------------------------------


def test_unknown_top_level_key_is_rejected() -> None:
    spec = _spec()
    spec["bonus"] = 1
    _rejects(spec, "bonus")


@pytest.mark.parametrize(
    "key",
    [
        "schema_version",
        "id",
        "registered_utc",
        "hypotheses",
        "evaluation",
        "multiplicity",
        "overlap",
        "reference",
    ],
)
def test_missing_top_level_key_is_rejected(key: str) -> None:
    spec = _spec()
    del spec[key]
    _rejects(spec, key)


def test_wrong_schema_version_is_rejected() -> None:
    spec = _spec()
    spec["schema_version"] = "walkforward_preregistration_v1"
    _rejects(spec, "schema_version")


def test_schema_version_v2_is_required_by_name() -> None:
    spec = _spec()
    spec["schema_version"] = "walkforward_preregistration_v3"
    _rejects(spec, "schema_version")


@pytest.mark.parametrize(
    "bad",
    ["", "not-a-date", "2026-1-1", "20261202", "2026-13-45", "2026-02-30", "2026-00-10", "2026-04-31"],
)
def test_bad_registered_utc_is_rejected(bad: str) -> None:
    spec = _spec()
    spec["registered_utc"] = bad
    _rejects(spec, "registered_utc")


def test_registered_utc_rejects_non_string() -> None:
    spec = _spec()
    spec["registered_utc"] = 20261202
    _rejects(spec, "registered_utc")


# ---------------------------------------------------------------------------
# hypotheses
# ---------------------------------------------------------------------------


def test_empty_hypotheses_is_rejected() -> None:
    spec = _spec()
    spec["hypotheses"] = []
    _rejects(spec, "hypotheses")


def test_unknown_hypothesis_field_is_rejected() -> None:
    spec = _spec()
    spec["hypotheses"][1]["notes"] = "extra"
    _rejects(spec, "hypotheses[1].notes")


@pytest.mark.parametrize(
    "key",
    [
        "id",
        "cohort",
        "baseline",
        "metric",
        "direction",
        "horizon_months",
        "decision_delay_days",
        "family",
    ],
)
def test_missing_hypothesis_field_is_rejected(key: str) -> None:
    spec = _spec()
    del spec["hypotheses"][0][key]
    _rejects(spec, f"hypotheses[0].{key}")


def test_duplicate_hypothesis_id_is_rejected() -> None:
    spec = _spec()
    spec["hypotheses"][1]["id"] = "p0b-a2"
    _rejects(spec, "hypotheses[1].id")


def test_cohort_outside_the_vocabulary_is_rejected() -> None:
    spec = _spec()
    spec["hypotheses"][1]["cohort"] = "mystery_cohort"
    _rejects(spec, "hypotheses[1].cohort")


def test_baseline_outside_the_vocabulary_is_rejected() -> None:
    spec = _spec()
    spec["hypotheses"][0]["baseline"] = "mystery_cohort"
    _rejects(spec, "hypotheses[0].baseline")


def test_cohort_equal_to_baseline_is_rejected() -> None:
    spec = _spec()
    spec["hypotheses"][0]["baseline"] = "a2_scalable_sharp"
    _rejects(spec, "hypotheses[0].baseline")


@pytest.mark.parametrize("bad", ["one_sided", "TWO_SIDED", ""])
def test_bad_direction_is_rejected(bad: str) -> None:
    spec = _spec()
    spec["hypotheses"][0]["direction"] = bad
    _rejects(spec, "hypotheses[0].direction")


def test_non_primary_metric_is_rejected() -> None:
    spec = _spec()
    spec["hypotheses"][0]["metric"] = "sharpe"
    _rejects(spec, "hypotheses[0].metric")


@pytest.mark.parametrize("bad", [0, 4, -1, 2.0, True, "2"])
def test_bad_horizon_months_is_rejected(bad: object) -> None:
    spec = _spec()
    spec["hypotheses"][1]["horizon_months"] = bad
    _rejects(spec, "hypotheses[1].horizon_months")


@pytest.mark.parametrize("bad", [-1, 91, 7.0, True, "7"])
def test_bad_decision_delay_days_is_rejected(bad: object) -> None:
    spec = _spec()
    spec["hypotheses"][1]["decision_delay_days"] = bad
    _rejects(spec, "hypotheses[1].decision_delay_days")


@pytest.mark.parametrize("bad", ["", "  "])
def test_empty_hypothesis_family_is_rejected(bad: str) -> None:
    spec = _spec()
    spec["hypotheses"][0]["family"] = bad
    _rejects(spec, "hypotheses[0].family")


# ---------------------------------------------------------------------------
# evaluation window
# ---------------------------------------------------------------------------


def test_empty_holdout_months_is_rejected() -> None:
    spec = _spec()
    spec["evaluation"]["holdout_month_ends"] = []
    _rejects(spec, "evaluation.holdout_month_ends")


def test_unknown_evaluation_field_is_rejected() -> None:
    spec = _spec()
    spec["evaluation"]["start"] = "2026-01"
    _rejects(spec, "evaluation.start")


@pytest.mark.parametrize("bad", ["2026-13", "2026-00", "2026/01", "26-01", "2026-1"])
def test_malformed_holdout_month_is_rejected(bad: str) -> None:
    spec = _spec()
    spec["evaluation"]["holdout_month_ends"][0] = bad
    _rejects(spec, "evaluation.holdout_month_ends[0]")


def test_holdout_month_must_be_a_string() -> None:
    spec = _spec()
    spec["evaluation"]["holdout_month_ends"][0] = 202601
    _rejects(spec, "evaluation.holdout_month_ends[0]")


def test_duplicate_holdout_month_is_rejected() -> None:
    spec = _spec()
    spec["evaluation"]["holdout_month_ends"][1] = "2026-01"
    _rejects(spec, "evaluation.holdout_month_ends[1]")


def test_non_increasing_holdout_months_are_rejected() -> None:
    spec = _spec()
    spec["evaluation"]["holdout_month_ends"][2] = "2025-12"
    _rejects(spec, "evaluation.holdout_month_ends[2]")


# ---------------------------------------------------------------------------
# multiplicity and overlap
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad", ["bonferroni", "fdr_bh", "", "HOLM"])
def test_unknown_multiplicity_method_is_rejected(bad: str) -> None:
    spec = _spec()
    spec["multiplicity"]["method"] = bad
    _rejects(spec, "multiplicity.method")


@pytest.mark.parametrize("bad", [0, 1, -0.05, 1.5, True, "0.05"])
def test_bad_alpha_is_rejected(bad: object) -> None:
    spec = _spec()
    spec["multiplicity"]["alpha"] = bad
    _rejects(spec, "multiplicity.alpha")


def test_multiplicity_family_must_be_declared() -> None:
    spec = _spec()
    spec["multiplicity"]["family"] = "secondary"
    _rejects(spec, "multiplicity.family")


def test_unknown_multiplicity_field_is_rejected() -> None:
    spec = _spec()
    spec["multiplicity"]["seed"] = 1
    _rejects(spec, "multiplicity.seed")


@pytest.mark.parametrize("bad", ["newey-west", "hac", ""])
def test_overlap_method_must_be_newey_west(bad: str) -> None:
    spec = _spec()
    spec["overlap"]["method"] = bad
    _rejects(spec, "overlap.method")


@pytest.mark.parametrize("bad", [-1, 13, 1.0, True, "1"])
def test_bad_overlap_lag_is_rejected(bad: object) -> None:
    spec = _spec()
    spec["overlap"]["lag"] = bad
    _rejects(spec, "overlap.lag")


def test_unknown_overlap_field_is_rejected() -> None:
    spec = _spec()
    spec["overlap"]["kernel"] = "bartlett"
    _rejects(spec, "overlap.kernel")


# ---------------------------------------------------------------------------
# reference distribution
# ---------------------------------------------------------------------------


def test_missing_reference_block_is_rejected() -> None:
    spec = _spec()
    del spec["reference"]
    _rejects(spec, "reference")


@pytest.mark.parametrize("key", ["distribution", "df"])
def test_missing_reference_key_is_rejected(key: str) -> None:
    spec = _spec()
    del spec["reference"][key]
    _rejects(spec, f"reference.{key}")


def test_unknown_reference_key_is_rejected() -> None:
    spec = _spec()
    spec["reference"]["scale"] = 1.0
    _rejects(spec, "reference.scale")


@pytest.mark.parametrize("bad", ["normal", "student-t", "Student_t", ""])
def test_non_student_t_reference_is_rejected(bad: str) -> None:
    spec = _spec()
    spec["reference"]["distribution"] = bad
    _rejects(spec, "reference.distribution")


@pytest.mark.parametrize("bad", ["n", "n-1", "n_minus_2", 9, "", None])
def test_non_registered_reference_df_is_rejected(bad: object) -> None:
    spec = _spec()
    spec["reference"]["df"] = bad
    _rejects(spec, "reference.df")


def test_reference_block_is_not_a_free_object() -> None:
    spec = _spec()
    spec["reference"] = ["student_t", "n_minus_1"]
    _rejects(spec, "reference")


def test_reference_choice_is_part_of_the_hash() -> None:
    spec = _spec()
    assert preregistration_hash({**spec, "reference": {"distribution": "student_t", "df": "n"}}) != (
        preregistration_hash(spec)
    )


# ---------------------------------------------------------------------------
# loader: malformed documents
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("payload", ['{"alpha": NaN}', '{"alpha": Infinity}', '{"alpha": -Infinity}'])
def test_loader_rejects_non_finite_literals(tmp_path: Path, payload: str) -> None:
    path = tmp_path / "spec.json"
    path.write_text(payload, encoding="utf-8")
    with pytest.raises(PreregistrationError):
        load_preregistration(path)


@pytest.mark.parametrize("payload", ["{", "not json", "[]", "null", '"text"'])
def test_loader_rejects_malformed_documents(tmp_path: Path, payload: str) -> None:
    path = tmp_path / "spec.json"
    path.write_text(payload, encoding="utf-8")
    with pytest.raises(PreregistrationError):
        load_preregistration(path)


def test_loader_rejects_a_structurally_invalid_spec(tmp_path: Path) -> None:
    spec = _spec()
    spec["hypotheses"][0]["horizon_months"] = 0
    path = tmp_path / "spec.json"
    path.write_text(json.dumps(spec), encoding="utf-8")
    with pytest.raises(PreregistrationError) as excinfo:
        load_preregistration(path)
    assert "hypotheses[0].horizon_months" in str(excinfo.value)


def test_loader_does_not_impose_a_cohort_vocabulary(tmp_path: Path) -> None:
    """The loader checks shape; only the runner knows the evaluable cohorts."""

    spec = _spec()
    spec["hypotheses"][0]["cohort"] = "future_cohort"
    path = tmp_path / "spec.json"
    path.write_text(json.dumps(spec), encoding="utf-8")

    loaded = load_preregistration(path)
    assert loaded["hypotheses"][0]["cohort"] == "future_cohort"
    with pytest.raises(PreregistrationError) as excinfo:
        _validated(loaded)
    assert "hypotheses[0].cohort" in str(excinfo.value)


# ---------------------------------------------------------------------------
# family helpers
# ---------------------------------------------------------------------------


def test_hypotheses_for_family_preserves_spec_order() -> None:
    spec = _spec()
    selected = hypotheses_for_family(spec, "primary")
    assert [h["id"] for h in selected] == ["p0b-a2", "p0b-a3"]

    # a copy, not a live view of the spec
    selected[0]["id"] = "mutated"
    assert spec["hypotheses"][0]["id"] == "p0b-a2"


def test_hypotheses_for_family_defaults_to_primary() -> None:
    assert [h["id"] for h in hypotheses_for_family(_spec())] == ["p0b-a2", "p0b-a3"]


def test_hypotheses_for_family_rejects_absent_family() -> None:
    with pytest.raises(PreregistrationError) as excinfo:
        hypotheses_for_family(_spec(), "secondary")
    assert "hypotheses" in str(excinfo.value)


def test_holdout_month_ends_returns_a_copy_in_order() -> None:
    spec = _spec()
    months = holdout_month_ends(spec)
    assert months == spec["evaluation"]["holdout_month_ends"]
    months.append("2026-11")
    assert "2026-11" not in spec["evaluation"]["holdout_month_ends"]
