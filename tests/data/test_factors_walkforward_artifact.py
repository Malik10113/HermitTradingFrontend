"""The pre-registered verdict, the registration guard and the seasonal block.

The walk-forward artifact carries two readings that are easy to get subtly
wrong and expensive to notice later: the *pre-registered* verdict, which may
read only the registered holdout months and only the registered horizon and
decision delay, and the *seasonal* coverage, which exists so a June hole is
visible instead of averaged into an annual mean.

Every frame below is built by hand — one row per cohort-month, explicit dates,
explicit ROI — so an assertion is about the arithmetic and the guard, never
about a fixture file, the clock, the network or ``var/``.  The one file read is
the checked-in registration, which is exactly what the runner reads.
"""

from __future__ import annotations

import calendar
import importlib.util
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence

import polars as pl
import pytest

from backend import config
from backend.data.factors.preregistration import (
    holdout_month_ends,
    load_preregistration,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
SPEC_PATH = REPO_ROOT / "docs" / "p0b_preregistration.json"

HYPOTHESIS_KEYS = {
    "id",
    "cohort",
    "baseline",
    "horizon_months",
    "decision_delay_days",
    "n_months",
    "paired_month_ends",
    "mean_diff_pp",
    "t_stat",
    "p_raw",
    "p_adjusted",
    "reject",
    "power",
    "mde_pp",
    "outcome",
    "reason",
}

VERDICT_KEYS = {
    "mode",
    "method",
    "alpha",
    "p_method",
    "overlap",
    "family",
    "family_size",
    "n_evaluable",
    "window_mode",
    "trading_months",
    "excluded_months",
    "partial_window_months",
    "power_se",
    "power_alpha",
    "holdout_month_ends",
    "evaluated_month_ends",
    "missing_forward_month_ends",
    "hypotheses",
    "summary",
}

SEASONAL_KEYS = {"summer_month_ends", "per_cohort", "cohorts_missing_summer"}
COHORT_SEASONAL_KEYS = {
    "empty_month_ends",
    "summer_empty_months",
    "summer_thin_months",
}


def _load_script():
    path = Path(config.ROOT) / "scripts" / "build_trader_walkforward.py"
    spec = importlib.util.spec_from_file_location(
        "htf_build_trader_walkforward_artifact", path
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def script():
    return _load_script()


@pytest.fixture(scope="module")
def spec() -> dict:
    return load_preregistration(SPEC_PATH)


def _month_end(label: str) -> datetime:
    year, month = int(label[:4]), int(label[5:7])
    day = calendar.monthrange(year, month)[1]
    return datetime(year, month, day, 23, 59, 59, 999999, tzinfo=timezone.utc)


def _forward_frame(
    per_cohort: dict[str, Sequence[float]], months: Sequence[str]
) -> pl.DataFrame:
    """One row per (wallet, month, cohort) with the given forward ROI."""

    rows: list[dict] = []
    wallet = 0
    for cohort, values in per_cohort.items():
        assert len(values) == len(months)
        for label, value in zip(months, values):
            wallet += 1
            year, month = int(label[:4]), int(label[5:7])
            rows.append(
                {
                    "wallet": f"W{wallet:03d}",
                    "month_index": year * 12 + month - 1,
                    "month_end": _month_end(label),
                    "cohort": cohort,
                    "forward_roi": value,
                }
            )
    return pl.DataFrame(
        rows,
        schema_overrides={"month_end": pl.Datetime("us", "UTC")},
    )


def _per_month_row(
    cohort: str, month: str, *, members: int, realised: int
) -> dict:
    return {
        "cohort": cohort,
        "month": month,
        "members": members,
        "with_realised_fills": realised,
        "pooled_forward_roi": None,
        "mean_forward_roi": None,
        "median_forward_roi": None,
        "positive_transition_rate": None,
    }


# ---------------------------------------------------------------------------
# registration guard
# ---------------------------------------------------------------------------


def test_spec_run_mismatch_names_the_drifted_field(script, spec) -> None:
    assert (
        script.spec_run_mismatch(
            spec, horizon_months=1, decision_delay_days=7
        )
        == "p0b-a2.horizon_months 2 != 1"
    )
    assert (
        script.spec_run_mismatch(
            spec, horizon_months=2, decision_delay_days=0
        )
        == "p0b-a2.decision_delay_days 7 != 0"
    )


def test_spec_run_mismatch_is_silent_on_a_matching_run(script, spec) -> None:
    assert (
        script.spec_run_mismatch(spec, horizon_months=2, decision_delay_days=7)
        is None
    )


def test_holdout_suffix_problem_names_a_missing_month(script, spec) -> None:
    months = ["2025-11", "2025-12"] + holdout_month_ends(spec)
    assert script.holdout_suffix_problem(spec, months) is None

    message = script.holdout_suffix_problem(spec, months[:-1])
    assert "absent from the panel months" in message
    assert months[-1] in message


def test_holdout_suffix_problem_rejects_a_block_that_is_not_the_tail(
    script, spec
) -> None:
    months = holdout_month_ends(spec) + ["2026-11"]
    message = script.holdout_suffix_problem(spec, months)
    assert message is not None
    assert "not a suffix" in message


GAP_MONTHS = [
    "2024-11",
    "2024-12",
    "2025-01",
    "2025-02",
    "2025-03",
    "2025-04",
    "2025-08",
    "2025-09",
    "2025-10",
    "2025-11",
    "2025-12",
    "2026-01",
    "2026-02",
    "2026-03",
    "2026-04",
    "2026-05",
    "2026-08",
]
GAP_EXCLUDED = [
    "2024-10",
    "2025-05",
    "2025-06",
    "2025-07",
    "2026-06",
    "2026-07",
    "2026-09",
    "2026-10",
]


def _gap_spec_document() -> dict:
    """The v2-shaped registration: 17 decision months over a two-month gap window."""

    document = _spec_document(GAP_MONTHS)
    document["evaluation"].update(
        {
            "window_mode": "next_trading",
            "outcome_months": {"2026-05": ["2026-08", "2026-09"]},
            "excluded_months": list(GAP_EXCLUDED),
        }
    )
    for hypothesis in document["hypotheses"]:
        hypothesis["horizon_months"] = 2
    return document


def _gap_suffix_document(*, outcome: str = "2026-09") -> dict:
    """A registration whose decision months end one month before its outcome."""

    document = _spec_document(["2026-07", "2026-08"])
    document["evaluation"].update(
        {
            "window_mode": "next_trading",
            "outcome_months": {"2026-07": [outcome]},
            "excluded_months": ["2026-06", "2026-10"],
        }
    )
    return document


def test_holdout_suffix_problem_accepts_a_gap_aware_tail(script) -> None:
    document = _gap_suffix_document()
    months = ["2026-05", "2026-06", "2026-07", "2026-08", "2026-09", "2026-10"]

    assert script.holdout_suffix_problem(document, months) is None

    # A panel month after the last accounted-for label must be excluded.
    message = script.holdout_suffix_problem(document, months + ["2026-11"])
    assert message is not None
    assert "2026-11" in message

    # An interior month the registration never names is not a gap it covered.
    unexplained = _gap_suffix_document(outcome="2026-11")
    message = script.holdout_suffix_problem(
        unexplained,
        ["2026-05", "2026-06", "2026-07", "2026-08", "2026-09", "2026-10"],
    )
    assert message is not None
    assert "2026-09" in message


def test_holdout_suffix_problem_keeps_the_contiguous_rule(script) -> None:
    document = _gap_suffix_document()
    document["evaluation"] = {"holdout_month_ends": ["2026-08"]}

    assert script.holdout_suffix_problem(document, ["2026-07", "2026-08"]) is None
    message = script.holdout_suffix_problem(document, ["2026-08", "2026-09"])
    assert message is not None
    assert "not a suffix" in message



def test_repo_relative_path_keeps_an_outside_path_as_given(script) -> None:
    assert (
        script.repo_relative_path(str(SPEC_PATH))
        == "docs/p0b_preregistration.json"
    )
    outside = "/tmp/opencode/not-in-the-repo.json"
    assert script.repo_relative_path(outside) == outside


# ---------------------------------------------------------------------------
# holdout filtering
# ---------------------------------------------------------------------------


def test_holdout_frame_keeps_only_the_registered_months(script) -> None:
    frame = _forward_frame(
        {"active_10k": [0.1, 0.2, 0.3]}, ["2026-01", "2026-02", "2026-03"]
    )
    filtered = script.holdout_frame(frame, ["2026-03", "2026-02"])
    labels = (
        filtered["month_end"].dt.strftime("%Y-%m").unique().sort().to_list()
    )
    assert labels == ["2026-02", "2026-03"]
    assert filtered.columns == frame.columns


def test_holdout_frame_raises_naming_a_month_the_frame_lacks(script) -> None:
    frame = _forward_frame({"active_10k": [0.1]}, ["2026-01"])
    with pytest.raises(ValueError) as caught:
        script.holdout_frame(frame, ["2026-01", "2026-02"])
    assert "2026-02" in str(caught.value)


# ---------------------------------------------------------------------------
# seasonal windows
# ---------------------------------------------------------------------------


def test_seasonal_windows_block_reports_empty_and_thin_summer_months(script) -> None:
    months = ["2025-05", "2025-06", "2025-07", "2025-08"]
    per_month = [
        _per_month_row("a2_scalable_sharp", "2025-05", members=3, realised=2),
        _per_month_row("a2_scalable_sharp", "2025-07", members=2, realised=0),
        _per_month_row("a2_scalable_sharp", "2025-08", members=4, realised=3),
        _per_month_row("a3_whale_sharp", "2025-08", members=1, realised=1),
        _per_month_row("active_10k", "2025-05", members=6, realised=5),
        _per_month_row("active_10k", "2025-06", members=6, realised=4),
        _per_month_row("active_10k", "2025-07", members=6, realised=4),
        _per_month_row("active_10k", "2025-08", members=6, realised=5),
    ]
    block = script.seasonal_windows_block(
        per_month, months, ("a2_scalable_sharp", "a3_whale_sharp", "active_10k")
    )

    assert set(block) == SEASONAL_KEYS
    assert block["summer_month_ends"] == ["2025-06", "2025-07"]

    a2 = block["per_cohort"]["a2_scalable_sharp"]
    assert set(a2) == COHORT_SEASONAL_KEYS
    assert a2["empty_month_ends"] == ["2025-06"]
    assert a2["summer_empty_months"] == ["2025-06"]
    assert a2["summer_thin_months"] == ["2025-07"]

    a3 = block["per_cohort"]["a3_whale_sharp"]
    assert a3["empty_month_ends"] == ["2025-05", "2025-06", "2025-07"]
    assert a3["summer_empty_months"] == ["2025-06", "2025-07"]
    assert a3["summer_thin_months"] == []

    # A cohort with both summer months populated is not "missing" summer even
    # though its June is thin-free and its July is not thin here.
    baseline = block["per_cohort"]["active_10k"]
    assert baseline["empty_month_ends"] == []
    assert baseline["summer_empty_months"] == []
    assert baseline["summer_thin_months"] == []

    assert block["cohorts_missing_summer"] == [
        "a2_scalable_sharp",
        "a3_whale_sharp",
    ]
    json.dumps(block, allow_nan=False)


def test_seasonal_windows_block_hardcodes_no_year(script) -> None:
    block = script.seasonal_windows_block(
        [], ["2031-12", "2032-06"], ("a2_scalable_sharp",)
    )
    assert block["summer_month_ends"] == ["2032-06"]
    assert block["per_cohort"]["a2_scalable_sharp"]["summer_empty_months"] == [
        "2032-06"
    ]


# ---------------------------------------------------------------------------
# the verdict
# ---------------------------------------------------------------------------


def test_verdict_is_not_evaluable_below_the_minimum_shared_months(script, spec) -> None:
    months = ["2026-01", "2026-02", "2026-03"]
    frame = _forward_frame(
        {
            "a2_scalable_sharp": [0.10, 0.11, 0.12],
            "active_10k": [0.05, 0.05, 0.05],
        },
        months,
    )
    verdict = script.verdict_block(spec, frame)

    assert set(verdict) == VERDICT_KEYS
    assert verdict["mode"] == "preregistered"
    assert verdict["evaluated_month_ends"] == months
    assert verdict["holdout_month_ends"] == holdout_month_ends(spec)
    assert verdict["family_size"] == 2

    a2 = verdict["hypotheses"][0]
    assert a2["id"] == "p0b-a2"
    assert set(a2) == HYPOTHESIS_KEYS
    assert a2["n_months"] == 3
    assert a2["outcome"] == "not_evaluable"
    assert a2["p_raw"] is None
    assert a2["p_adjusted"] is None
    assert a2["reject"] is None
    assert a2["mean_diff_pp"] is None
    assert a2["power"] is None
    assert a2["mde_pp"] is None
    assert a2["reason"] == "fewer than 6 shared holdout months"

    assert verdict["summary"] == {
        "rejected": 0,
        "failed": 0,
        "not_evaluable": 2,
    }
    json.dumps(verdict, allow_nan=False)


def test_verdict_tests_a_family_once_six_months_are_shared(script, spec) -> None:
    months = [f"2026-0{index}" for index in range(1, 8)]
    frame = _forward_frame(
        {
            "a2_scalable_sharp": [0.10 + 0.01 * i for i in range(len(months))],
            "active_10k": [0.05] * len(months),
        },
        months,
    )
    verdict = script.verdict_block(spec, frame)

    a2 = verdict["hypotheses"][0]
    assert a2["n_months"] == 7
    assert a2["paired_month_ends"] == months
    assert a2["mean_diff_pp"] == pytest.approx(8.0)
    assert a2["t_stat"] is not None
    assert 0.0 <= a2["p_raw"] <= 1.0
    assert 0.0 <= a2["p_adjusted"] <= 1.0
    assert a2["p_adjusted"] >= a2["p_raw"]
    # The registered family has two hypotheses: the correction keeps that size
    # even though only one of them produced a p-value, so the adjusted value is
    # the per-look p-value multiplied by two.
    assert a2["p_adjusted"] == pytest.approx(min(1.0, 2.0 * a2["p_raw"]), abs=1e-12)
    assert a2["outcome"] in {"reject_null", "fail_to_reject"}
    assert isinstance(a2["reject"], bool)
    assert a2["reason"] is None

    # A3 has no row in this frame: its hypothesis is not evaluable, reports no
    # inference at all, and still occupies its registered slot in the family
    # correction so the A2 p-value is not read as an uncorrected single look.
    a3 = verdict["hypotheses"][1]
    assert a3["id"] == "p0b-a3"
    assert a3["n_months"] == 0
    assert a3["paired_month_ends"] == []
    assert a3["p_adjusted"] is None
    assert a3["reject"] is None
    assert a3["outcome"] == "not_evaluable"
    assert "a3_whale_sharp" in a3["reason"]

    assert verdict["family_size"] == 2
    assert verdict["n_evaluable"] == 1
    assert verdict["p_method"] == "student_t_df_n_minus_1"
    assert verdict["summary"]["not_evaluable"] == 1
    assert verdict["summary"]["rejected"] + verdict["summary"]["failed"] == 1

    text = json.dumps(verdict, allow_nan=False)
    assert json.loads(text) == verdict
    for word in ("works", "profitable", "tradeable", "should be traded"):
        assert word not in text.lower()


def test_verdict_reports_the_gap_aware_window_and_power(script) -> None:
    document = _gap_spec_document()
    months = list(GAP_MONTHS)
    frame = _forward_frame(
        {
            "a2_scalable_sharp": [0.10 + 0.02 * (index % 3) for index in range(len(months))],
            "active_10k": [0.05] * len(months),
        },
        months,
    )
    verdict = script.verdict_block(document, frame)

    assert set(verdict) == VERDICT_KEYS
    assert verdict["window_mode"] == "next_trading"
    assert verdict["trading_months"] == months
    assert "2026-05" in verdict["trading_months"]
    assert verdict["excluded_months"] == GAP_EXCLUDED
    assert verdict["evaluated_month_ends"] == months

    a2 = verdict["hypotheses"][0]
    assert set(a2) == HYPOTHESIS_KEYS
    assert a2["outcome"] in {"reject_null", "fail_to_reject"}
    # 17 paired months, a non-zero spread: power and MDE are numbers, and the
    # MDE is in percentage points of the same ROI metric mean_diff_pp reports.
    assert a2["power"] is not None
    assert 0.0 <= a2["power"] <= 1.0
    assert a2["mde_pp"] is not None
    assert a2["mde_pp"] > 0.0

    # A3 has no row, so its hypothesis cannot support a power statement.
    a3 = verdict["hypotheses"][1]
    assert a3["outcome"] == "not_evaluable"
    assert a3["power"] is None
    assert a3["mde_pp"] is None

    text = json.dumps(verdict, allow_nan=False)
    assert json.loads(text) == verdict


def test_verdict_flags_a_window_that_outruns_the_tape(script) -> None:
    document = _gap_spec_document()
    months = list(GAP_MONTHS)
    frame = _forward_frame(
        {
            "a2_scalable_sharp": [0.10 + 0.02 * (index % 3) for index in range(len(months))],
            "active_10k": [0.05] * len(months),
        },
        months,
    )
    coverage = datetime(2026, 10, 5, 12, 0, tzinfo=timezone.utc)
    verdict = script.verdict_block(document, frame, coverage_end=coverage)

    # 2026-08's contiguous two-month window ends 2026-10-31, after the last
    # fill; the 2026-05 gap-aware window ends 2026-09-30 and is complete.
    assert verdict["partial_window_months"] == ["2026-08"]
    assert verdict["power_se"] == "newey_west"
    assert verdict["power_alpha"] == pytest.approx(0.025)


def test_verdict_keeps_the_contiguous_default_when_unregistered(script) -> None:
    months = [f"2026-0{index}" for index in range(1, 8)]
    document = _spec_document(months)
    frame = _forward_frame(
        {
            "a2_scalable_sharp": [0.10 + 0.01 * index for index in range(len(months))],
            "active_10k": [0.05] * len(months),
        },
        months,
    )
    verdict = script.verdict_block(document, frame)

    assert verdict["window_mode"] == "contiguous"
    assert verdict["trading_months"] == months
    assert verdict["excluded_months"] == []


def test_verdict_doubles_a_small_p_value_over_the_registered_family(script, spec) -> None:
    """The one-of-two regression: m must stay 2, so p = 0.03 becomes 0.06."""

    months = [f"2026-0{index}" for index in range(1, 8)]
    # Chosen so the Newey-West paired t (lag 1) has a Student-t tail of 0.03 at
    # df = 6; doubling it crosses alpha = 0.05 while the raw value does not.
    differences = [0.15, -0.11, 0.25, -0.07, 0.13, -0.09, 0.23]
    frame = _forward_frame(
        {
            "a2_scalable_sharp": differences,
            "active_10k": [0.0] * len(months),
        },
        months,
    )
    verdict = script.verdict_block(spec, frame)

    a2 = verdict["hypotheses"][0]
    assert a2["p_raw"] == pytest.approx(0.03, abs=5e-4)
    assert a2["p_adjusted"] == pytest.approx(0.06, abs=1e-3)
    # Exact wiring: the corrected value is the full-family Holm value, never
    # the uncorrected raw one.
    assert a2["p_adjusted"] == pytest.approx(2.0 * a2["p_raw"], abs=1e-12)
    assert a2["p_adjusted"] > spec["multiplicity"]["alpha"]
    assert a2["reject"] is False
    assert a2["outcome"] == "fail_to_reject"

    a3 = verdict["hypotheses"][1]
    assert a3["outcome"] == "not_evaluable"
    assert a3["p_raw"] is None
    assert a3["p_adjusted"] is None
    assert a3["reject"] is None
    assert a3["reason"]

    assert verdict["family_size"] == 2
    assert verdict["n_evaluable"] == 1
    json.dumps(verdict, allow_nan=False)


def _holm(values: Sequence[float]) -> list[float]:
    """Holm step-down adjusted values, written out so the test does not borrow
    the implementation it is checking."""

    order = sorted(range(len(values)), key=lambda index: (values[index], index))
    size = len(order)
    adjusted = [0.0] * size
    running = 0.0
    for rank, index in enumerate(order, start=1):
        running = max(running, (size - rank + 1) * values[index])
        adjusted[index] = min(1.0, running)
    return adjusted


def test_verdict_corrects_both_evaluable_hypotheses_with_holm(script, spec) -> None:
    months = [f"2026-0{index}" for index in range(1, 8)]
    frame = _forward_frame(
        {
            "a2_scalable_sharp": [0.15, -0.11, 0.25, -0.07, 0.13, -0.09, 0.23],
            "a3_whale_sharp": [0.45, -0.33, 0.75, -0.21, 0.39, -0.27, 0.69],
            "active_10k": [0.0] * len(months),
        },
        months,
    )
    verdict = script.verdict_block(spec, frame)

    a2, a3 = verdict["hypotheses"]
    assert verdict["n_evaluable"] == 2
    assert verdict["family_size"] == 2
    assert a2["paired_month_ends"] == months
    assert a3["paired_month_ends"] == months

    expected = _holm([a2["p_raw"], a3["p_raw"]])
    assert [a2["p_adjusted"], a3["p_adjusted"]] == pytest.approx(
        expected, abs=1e-12
    )
    for entry in (a2, a3):
        assert entry["p_adjusted"] >= entry["p_raw"]
        assert isinstance(entry["reject"], bool)
        assert entry["outcome"] in {"reject_null", "fail_to_reject"}

    text = json.dumps(verdict, allow_nan=False)
    assert json.loads(text) == verdict


def test_paired_month_ends_names_only_the_shared_non_null_months(script, spec) -> None:
    months = ["2026-01", "2026-02", "2026-03", "2026-04"]
    frame = _forward_frame(
        {
            "a2_scalable_sharp": [0.10, 0.12, 0.14, 0.16],
            "active_10k": [0.05, None, 0.05, 0.05],
        },
        months,
    )
    verdict = script.verdict_block(spec, frame)

    a2 = verdict["hypotheses"][0]
    # 2026-02 has no realised baseline mean, so it cannot enter a difference
    # even though the frame carries it.
    assert a2["paired_month_ends"] == ["2026-01", "2026-03", "2026-04"]
    assert a2["n_months"] == 3
    assert "2026-02" not in a2["paired_month_ends"]
    # The verdict-level view is every label the holdout frame carries.
    assert verdict["evaluated_month_ends"] == months


# ---------------------------------------------------------------------------
# the artifact through main()
# ---------------------------------------------------------------------------


def _spec_document(holdout: Sequence[str], *, delay: int = 0) -> dict:
    """A small registration over the two cohorts this fixture can evaluate."""

    return {
        "schema_version": "walkforward_preregistration_v2",
        "id": "p0b-artifact-test",
        "registered_utc": "2026-12-02",
        "hypotheses": [
            {
                "id": "test-a2",
                "cohort": "a2_scalable_sharp",
                "baseline": "active_10k",
                "metric": "paired_month_mean_roi_diff",
                "direction": "two_sided",
                "horizon_months": 1,
                "decision_delay_days": delay,
                "family": "primary",
            },
            {
                "id": "test-a3",
                "cohort": "a3_whale_sharp",
                "baseline": "active_10k",
                "metric": "paired_month_mean_roi_diff",
                "direction": "two_sided",
                "horizon_months": 1,
                "decision_delay_days": delay,
                "family": "primary",
            },
        ],
        "evaluation": {"holdout_month_ends": list(holdout)},
        "multiplicity": {"family": "primary", "method": "holm", "alpha": 0.05},
        "overlap": {"method": "newey_west", "lag": 1},
        "reference": {"distribution": "student_t", "df": "n_minus_1"},
    }


def _artifact_forward_frame(months: Sequence[str]) -> pl.DataFrame:
    """A minimal forward frame with the columns the artifact blocks read."""

    rows: list[dict] = []
    wallet = 0
    for label in months:
        year, month = int(label[:4]), int(label[5:7])
        for cohort, roi, pnl in (
            ("a2_scalable_sharp", 0.10, 10.0),
            ("active_10k", 0.05, 5.0),
        ):
            wallet += 1
            rows.append(
                {
                    "wallet": f"W{wallet:03d}",
                    "month_index": year * 12 + month - 1,
                    "month_end": _month_end(label),
                    "cohort": cohort,
                    "forward_fills": 1,
                    "forward_notional_usd": 100.0,
                    "forward_pnl_usd": pnl,
                    "forward_roi": roi,
                    "forward_clv": 0.01,
                    "forward_naked_sells": 0,
                    "data_version": "sha256:fixture",
                }
            )
    return pl.DataFrame(
        rows,
        schema_overrides={"month_end": pl.Datetime("us", "UTC")},
    )


def test_main_writes_the_registered_and_seasonal_blocks(
    script, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    months = ["2026-05", "2026-06"]
    document = _spec_document(list(months))
    spec_path = tmp_path / "preregistration.json"
    spec_path.write_text(json.dumps(document))

    panel = pl.DataFrame(
        {
            "wallet": ["W001", "W002"],
            "month": list(months),
            "data_version": ["sha256:fixture", "sha256:fixture"],
        }
    )
    forward = _artifact_forward_frame(months)
    captured: dict = {}

    def fake_panel(**kwargs) -> pl.DataFrame:
        return panel

    def fake_forward(frame, *args, **kwargs) -> pl.DataFrame:
        captured.update(kwargs)
        return forward

    monkeypatch.setattr(script, "build_wallet_month_panel", fake_panel)
    monkeypatch.setattr(script, "forward_returns", fake_forward)

    output = tmp_path / "trader_walkforward.json"
    code = script.main(
        [
            "--preregistration",
            str(spec_path),
            "--horizon-months",
            "1",
            "--decision-delay-days",
            "0",
            "--n-boot",
            "20",
            "--output",
            str(output),
            "--panel-cache",
            str(tmp_path / "panel.parquet"),
        ]
    )

    assert code == 0
    assert captured["decision_delay_days"] == 0
    assert captured["horizon_months"] == 1
    # A registration without a window_mode keeps the calendar rule and threads
    # it through unchanged; the runner adds no CLI flag of its own.
    assert captured["window_mode"] == "contiguous"
    assert captured["outcome_months"] is None
    artifact = json.loads(output.read_text())

    # The delay is recorded for unregistered runs too: it changes what the
    # window measures, so the artifact must not hide it.
    assert artifact["decision_delay_days"] == 0

    registration = artifact["preregistration"]
    assert registration["id"] == "p0b-artifact-test"
    assert registration["path"] == str(spec_path)
    assert registration["spec"] == document
    assert registration["sha256"] == script.preregistration_hash(document)

    verdict = artifact["verdict"]
    assert set(verdict) == VERDICT_KEYS
    assert verdict["holdout_month_ends"] == months
    assert verdict["evaluated_month_ends"] == months
    assert verdict["window_mode"] == "contiguous"
    assert verdict["trading_months"] == months
    assert verdict["excluded_months"] == []
    assert verdict["family_size"] == 2
    assert verdict["summary"] == {
        "rejected": 0,
        "failed": 0,
        "not_evaluable": 2,
    }

    seasonal = artifact["seasonal_windows"]
    assert set(seasonal) == SEASONAL_KEYS
    assert seasonal["summer_month_ends"] == ["2026-06"]
    # The two cohorts with rows in June are covered; the four this fixture
    # never populates are reported missing rather than silently skipped.
    assert seasonal["cohorts_missing_summer"] == [
        "a3_whale_sharp",
        "roi_only",
        "clv_only",
        "random_active",
    ]
    assert seasonal["per_cohort"]["a2_scalable_sharp"]["summer_thin_months"] == []

    json.dumps(artifact, allow_nan=False)


def test_main_threads_the_gap_aware_window_into_forward_returns(
    script, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    months = ["2026-06", "2026-07", "2026-08"]
    document = _gap_suffix_document()
    spec_path = tmp_path / "preregistration.json"
    spec_path.write_text(json.dumps(document))

    panel = pl.DataFrame(
        {
            "wallet": ["W001", "W002", "W003"],
            "month": list(months),
            "data_version": ["sha256:fixture"] * len(months),
        }
    )
    forward = _artifact_forward_frame(["2026-07", "2026-08"])
    captured: dict = {}

    def fake_forward(frame, *args, **kwargs) -> pl.DataFrame:
        captured.update(kwargs)
        return forward

    monkeypatch.setattr(script, "build_wallet_month_panel", lambda **kw: panel)
    monkeypatch.setattr(script, "forward_returns", fake_forward)

    output = tmp_path / "trader_walkforward.json"
    code = script.main(
        [
            "--preregistration",
            str(spec_path),
            "--horizon-months",
            "1",
            "--decision-delay-days",
            "0",
            "--n-boot",
            "20",
            "--output",
            str(output),
            "--panel-cache",
            str(tmp_path / "panel.parquet"),
        ]
    )

    assert code == 0
    assert captured["window_mode"] == "next_trading"
    assert captured["outcome_months"] == {"2026-07": ["2026-09"]}

    verdict = json.loads(output.read_text())["verdict"]
    assert verdict["window_mode"] == "next_trading"
    assert verdict["trading_months"] == ["2026-07", "2026-08"]
    assert verdict["excluded_months"] == ["2026-06", "2026-10"]
    assert verdict["holdout_month_ends"] == ["2026-07", "2026-08"]


def test_main_refuses_a_gap_registration_the_panel_does_not_cover(
    script, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    document = _gap_suffix_document()
    spec_path = tmp_path / "preregistration.json"
    spec_path.write_text(json.dumps(document))

    panel = pl.DataFrame(
        {
            "wallet": ["W001", "W002", "W003", "W004"],
            "month": ["2026-06", "2026-07", "2026-08", "2026-11"],
            "data_version": ["sha256:fixture"] * 4,
        }
    )
    monkeypatch.setattr(script, "build_wallet_month_panel", lambda **kw: panel)

    def boom(*args, **kwargs):
        raise AssertionError("the holdout guard must run before the forward phase")

    monkeypatch.setattr(script, "forward_returns", boom)

    output = tmp_path / "trader_walkforward.json"
    code = script.main(
        [
            "--preregistration",
            str(spec_path),
            "--output",
            str(output),
            "--panel-cache",
            str(tmp_path / "panel.parquet"),
        ]
    )

    assert code == 2
    assert "2026-11" in capsys.readouterr().err
    assert not output.exists()


def test_main_refuses_a_panel_whose_months_do_not_end_with_the_holdout(
    script, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    document = _spec_document(["2026-06"])
    spec_path = tmp_path / "preregistration.json"
    spec_path.write_text(json.dumps(document))

    panel = pl.DataFrame(
        {
            "wallet": ["W001", "W002"],
            "month": ["2026-06", "2026-07"],
            "data_version": ["sha256:fixture", "sha256:fixture"],
        }
    )
    monkeypatch.setattr(script, "build_wallet_month_panel", lambda **kw: panel)

    def boom(*args, **kwargs):
        raise AssertionError("the holdout guard must run before the forward phase")

    monkeypatch.setattr(script, "forward_returns", boom)

    output = tmp_path / "trader_walkforward.json"
    code = script.main(
        [
            "--preregistration",
            str(spec_path),
            "--output",
            str(output),
            "--panel-cache",
            str(tmp_path / "panel.parquet"),
        ]
    )

    assert code == 2
    assert "not a suffix" in capsys.readouterr().err
    assert not output.exists()


def test_main_reports_a_forward_frame_missing_a_registered_month(
    script, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    months = ["2026-05", "2026-06"]
    document = _spec_document(list(months))
    spec_path = tmp_path / "preregistration.json"
    spec_path.write_text(json.dumps(document))

    # The panel ends with the registered block, so the suffix guard passes; the
    # forward frame then loses the last registered month, which only the
    # holdout filter can see.  That is reported, not refused: an empty month-end
    # is a missing observation, never a number.
    panel = pl.DataFrame(
        {
            "wallet": ["W001", "W002"],
            "month": list(months),
            "data_version": ["sha256:fixture"] * 2,
        }
    )
    forward = _artifact_forward_frame(["2026-05"])
    monkeypatch.setattr(script, "build_wallet_month_panel", lambda **kw: panel)
    monkeypatch.setattr(script, "forward_returns", lambda *args, **kwargs: forward)

    output = tmp_path / "trader_walkforward.json"
    code = script.main(
        [
            "--preregistration",
            str(spec_path),
            "--horizon-months",
            "1",
            "--decision-delay-days",
            "0",
            "--n-boot",
            "20",
            "--output",
            str(output),
            "--panel-cache",
            str(tmp_path / "panel.parquet"),
        ]
    )

    assert code == 0
    verdict = json.loads(output.read_text())["verdict"]
    assert verdict["holdout_month_ends"] == months
    assert verdict["missing_forward_month_ends"] == ["2026-06"]
    assert verdict["evaluated_month_ends"] == ["2026-05"]
    paired = {
        entry["id"]: entry for entry in verdict["hypotheses"]
    }["test-a2"]
    assert paired["paired_month_ends"] == ["2026-05"]
    assert paired["n_months"] == 1
    assert paired["outcome"] == "not_evaluable"
    json.dumps(verdict, allow_nan=False)


def test_verdict_names_missing_months_in_registered_order(script) -> None:
    months = ["2026-01", "2026-02", "2026-03", "2026-04"]
    document = _spec_document(months)
    forward = _artifact_forward_frame(["2026-01", "2026-02"])

    verdict = script.verdict_block(
        document,
        forward,
        # Deliberately out of order: the report follows the registration.
        missing_forward_month_ends=["2026-04", "2026-03"],
    )

    assert verdict["holdout_month_ends"] == months
    assert verdict["missing_forward_month_ends"] == ["2026-03", "2026-04"]
    assert verdict["evaluated_month_ends"] == ["2026-01", "2026-02"]
    paired = {
        entry["id"]: entry for entry in verdict["hypotheses"]
    }["test-a2"]
    assert paired["paired_month_ends"] == ["2026-01", "2026-02"]
    assert paired["n_months"] == 2
    assert "2026-03" not in paired["paired_month_ends"]
    assert "2026-04" not in paired["paired_month_ends"]
    json.dumps(verdict, allow_nan=False)


def test_write_artifact_refuses_a_non_finite_value(script, tmp_path: Path) -> None:
    output = tmp_path / "trader_walkforward.json"
    with pytest.raises(ValueError):
        script.write_artifact({"value": float("nan")}, output)
    assert not output.exists()
    assert list(tmp_path.iterdir()) == []


# ---------------------------------------------------------------------------
# CLI guard
# ---------------------------------------------------------------------------


def test_cli_refuses_a_horizon_that_does_not_match_the_registration(
    script, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    output = tmp_path / "trader_walkforward.json"

    def boom(*args, **kwargs):
        raise AssertionError("the guard must run before any build")

    monkeypatch.setattr(script, "build_wallet_month_panel", boom)
    monkeypatch.setattr(script, "build_artifact", boom)

    code = script.main(
        [
            "--preregistration",
            str(SPEC_PATH),
            "--horizon-months",
            "1",
            "--output",
            str(output),
            "--panel-cache",
            str(tmp_path / "panel.parquet"),
        ]
    )

    assert code == 2
    assert "preregistration mismatch: p0b-a2.horizon_months 2 != 1" in (
        capsys.readouterr().err
    )
    assert not output.exists()


def test_cli_refuses_an_invalid_registration(
    script, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    broken = tmp_path / "preregistration.json"
    broken.write_text('{"schema_version": "walkforward_preregistration_v1"}')

    def boom(*args, **kwargs):
        raise AssertionError("the guard must run before any build")

    monkeypatch.setattr(script, "build_wallet_month_panel", boom)
    monkeypatch.setattr(script, "build_artifact", boom)

    output = tmp_path / "trader_walkforward.json"
    code = script.main(
        ["--preregistration", str(broken), "--output", str(output)]
    )

    assert code == 2
    assert "preregistration invalid:" in capsys.readouterr().err
    assert not output.exists()
