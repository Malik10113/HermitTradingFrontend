"""Known-answer, property and rendering tests for edge feedback (C3).

Synthetic data only: every frame is built inline.  Nothing here touches var/ or the sibling repo.
"""

from __future__ import annotations

import re

import numpy as np
import polars as pl
import pytest

from backend.data.copy_trade.edge import attribution as A
from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge import feedback as F


def _frame(records: list[dict]) -> pl.DataFrame:
    """ATTRIBUTION_SCHEMA frame; columns not given in a record are null."""

    full = [{key: rec.get(key) for key in C.ATTRIBUTION_SCHEMA} for rec in records]
    return pl.DataFrame(full, schema=C.ATTRIBUTION_SCHEMA)


def _rec(trade_set: str, match_key: str | None, anticipated: bool | None, edge: float | None, **extra) -> dict:
    base = {
        "trade_set": trade_set,
        "match_key": match_key,
        "anticipated": anticipated,
        "edge_settle": edge,
        "token_key": f"{match_key}:tok",
        "wallet": "w",
        "league": "epl",
        "phase": "in_play",
        "logit_price": 0.0,
    }
    base.update(extra)
    return base


def _known_answer_rows() -> pl.DataFrame:
    # m1: anticipated {0.2, 0.4}, surprise {0.1}
    # m2: anticipated {0.6},      surprise {-0.3, 0.1}
    # m3: flag null, edge 0.9 (excluded and counted)
    return _frame(
        [
            _rec("acted", "m1", True, 0.2),
            _rec("acted", "m1", True, 0.4),
            _rec("acted", "m1", False, 0.1),
            _rec("acted", "m2", True, 0.6),
            _rec("acted", "m2", False, -0.3),
            _rec("acted", "m2", False, 0.1),
            _rec("acted", "m3", None, 0.9),
        ]
    )


# ---------------------------------------------------------------------------
# anticipated_vs_surprise
# ---------------------------------------------------------------------------


def test_known_answer_means_counts_and_difference():
    report = F.anticipated_vs_surprise(_known_answer_rows(), n_boot=200, seed=1)
    block = report["acted"]

    # anticipated mean = (0.2 + 0.4 + 0.6) / 3 = 0.4; surprise mean = (0.1 - 0.3 + 0.1) / 3 = -1/30
    assert block["anticipated"]["mean"] == pytest.approx(0.4, abs=1e-12)
    assert block["surprise"]["mean"] == pytest.approx(-1.0 / 30.0, abs=1e-12)
    assert block["difference"]["mean"] == pytest.approx(0.4 + 1.0 / 30.0, abs=1e-12)

    assert block["n"] == 7
    assert block["n_null_anticipated"] == 1
    assert block["n_matches"] == 2
    assert block["anticipated"]["n"] == 3
    assert block["surprise"]["n"] == 3
    assert block["anticipated"]["n_clusters"] == 2
    assert block["surprise"]["n_clusters"] == 2
    assert block["difference"]["n_clusters"] == 2
    assert block["difference"]["n_rows"] == 6


def test_difference_ci_recomputes_both_means_inside_each_resample():
    # Every match has the same anticipated-minus-surprise gap (0.5 - 0.1 = 0.4), so every
    # resample, whichever matches it draws, must give exactly 0.4.
    rows = _frame(
        [
            _rec("acted", m, flag, edge)
            for m in ("m1", "m2", "m3")
            for flag, edge in ((True, 0.5), (False, 0.1))
        ]
    )
    block = F.anticipated_vs_surprise(rows, n_boot=300, seed=7)["acted"]
    assert block["difference"]["mean"] == pytest.approx(0.4, abs=1e-12)
    assert block["difference"]["lo"] == pytest.approx(0.4, abs=1e-12)
    assert block["difference"]["hi"] == pytest.approx(0.4, abs=1e-12)


def test_difference_ci_covers_true_difference_on_synthetic_data():
    rng = np.random.default_rng(20260101)
    true_ant, true_sur, sd = 0.10, 0.02, 0.20
    records = []
    for i in range(300):
        for _ in range(3):
            records.append(_rec("acted", f"m{i:03d}", True, float(true_ant + sd * rng.standard_normal())))
            records.append(_rec("acted", f"m{i:03d}", False, float(true_sur + sd * rng.standard_normal())))
    report = F.anticipated_vs_surprise(_frame(records), n_boot=1000, seed=C.SEED)["acted"]

    true_diff = true_ant - true_sur
    diff = report["difference"]
    assert diff["lo"] is not None and diff["hi"] is not None
    assert diff["lo"] <= true_diff <= diff["hi"]
    assert diff["lo"] < diff["mean"] < diff["hi"]
    assert report["anticipated"]["lo"] <= true_ant <= report["anticipated"]["hi"]
    assert report["surprise"]["lo"] <= true_sur <= report["surprise"]["hi"]


def test_copied_set_without_flag_is_not_available_not_zero():
    rows = _frame(
        [
            _rec("copied", "m1", None, 0.3, wallet="w1"),
            _rec("copied", "m2", None, -0.1, wallet="w2"),
        ]
    )
    block = F.anticipated_vs_surprise(rows, n_boot=50, seed=3)["copied"]
    assert block["n_null_anticipated"] == 2
    assert block["n_matches"] == 0
    assert block["anticipated"]["mean"] is None and block["anticipated"]["lo"] is None
    assert block["surprise"]["mean"] is None and block["surprise"]["hi"] is None
    assert block["difference"]["mean"] is None and block["difference"]["lo"] is None
    assert block["difference"]["n_rows"] == 0


def test_one_sided_group_gives_no_difference():
    rows = _frame([_rec("random", "m1", True, 0.2), _rec("random", "m2", True, 0.4)])
    block = F.anticipated_vs_surprise(rows, n_boot=50, seed=3)["random"]
    assert block["anticipated"]["mean"] == pytest.approx(0.3, abs=1e-12)
    assert block["surprise"]["mean"] is None
    assert block["difference"]["mean"] is None


def test_null_edge_and_null_match_are_dropped_from_difference():
    rows = _frame(
        [
            _rec("acted", "m1", True, 0.5),
            _rec("acted", "m1", False, 0.1),
            _rec("acted", "m2", True, None),
            _rec("acted", None, False, 0.9),
        ]
    )
    block = F.anticipated_vs_surprise(rows, n_boot=50, seed=3)["acted"]
    assert block["difference"]["mean"] == pytest.approx(0.4, abs=1e-12)
    assert block["difference"]["n_rows"] == 2
    assert block["anticipated"]["n_rows"] == 1


def test_deterministic_for_same_seed_and_seed_only_moves_the_interval():
    a = F.anticipated_vs_surprise(_known_answer_rows(), n_boot=400, seed=11)
    b = F.anticipated_vs_surprise(_known_answer_rows(), n_boot=400, seed=11)
    assert a == b
    c = F.anticipated_vs_surprise(_known_answer_rows(), n_boot=400, seed=12)
    assert c["acted"]["difference"]["mean"] == a["acted"]["difference"]["mean"]


def test_empty_frame_gives_empty_report():
    assert F.anticipated_vs_surprise(_frame([]), n_boot=10, seed=1) == {}


def test_rejects_non_positive_bootstrap_count():
    with pytest.raises(ValueError):
        F.anticipated_vs_surprise(_known_answer_rows(), n_boot=0, seed=1)


# ---------------------------------------------------------------------------
# render_feedback
# ---------------------------------------------------------------------------


def _candidates_from(report_rows: pl.DataFrame) -> list[dict]:
    decomposed = A.decompose(
        report_rows.filter(pl.col("edge_settle").is_not_null()), n_boot=60, seed=5
    )
    return A.rank_candidates(decomposed)


def test_render_contains_exact_input_numbers_and_disclaimer():
    report = F.anticipated_vs_surprise(_known_answer_rows(), n_boot=200, seed=1)
    candidates = [
        {"name": "acted:logit_price", "effect": 0.25, "lo": -0.5, "hi": 1.0, "source": "decompose:acted"},
    ]
    text = F.render_feedback(report, candidates)

    assert text.startswith("# Edge feedback: anticipated vs surprise")
    assert "Historical simulation; diagnostic only; nothing here selects trades or claims profitability." in text
    assert "## Trade set: acted" in text
    assert "0.4000" in text                       # anticipated mean
    assert "-0.0333" in text                      # surprise mean
    assert "0.4333" in text                       # difference
    assert "- acted:logit_price: effect 0.2500, CI low -0.5000, CI high 1.0000, source decompose:acted" in text


def test_render_prints_only_numbers_taken_from_inputs():
    report = F.anticipated_vs_surprise(_known_answer_rows(), n_boot=200, seed=1)
    candidates = [
        {"name": "acted:logit_price", "effect": 0.25, "lo": -0.5, "hi": 1.0, "source": "decompose:acted"},
    ]
    allowed: set[str] = set()
    for block in report.values():
        allowed.add(str(block["n"]))
        allowed.add(str(block["n_matches"]))
        allowed.add(str(block["n_null_anticipated"]))
        for key in ("anticipated", "surprise", "difference"):
            group = block[key]
            allowed.add(str(group["n_clusters"]))
            allowed.add(str(group.get("n_rows", group.get("n"))))
            for value in (group["mean"], group["lo"], group["hi"]):
                if value is not None:
                    allowed.add(f"{value:.4f}")
    for cand in candidates:
        for value in (cand["effect"], cand["lo"], cand["hi"]):
            allowed.add(f"{value:.4f}")

    text = F.render_feedback(report, candidates)
    found = re.findall(r"-?\d+(?:\.\d+)?", text)
    assert found, "expected numbers in the rendered text"
    assert set(found) <= allowed, sorted(set(found) - allowed)


def test_render_marks_missing_values_not_available():
    report = {
        "copied": {
            "n": 2,
            "n_matches": 0,
            "n_null_anticipated": 2,
            "anticipated": {"n": 0, "mean": None, "lo": None, "hi": None, "n_clusters": 0, "n_rows": 0},
            "surprise": {"n": 0, "mean": None, "lo": None, "hi": None, "n_clusters": 0, "n_rows": 0},
            "difference": {"mean": None, "lo": None, "hi": None, "n_clusters": 0, "n_rows": 0},
        }
    }
    candidates = [{"name": "copied:x", "effect": None, "lo": None, "hi": None, "source": "decompose:copied"}]
    text = F.render_feedback(report, candidates)
    assert "not available" in text
    assert "None" not in text
    assert "0.0000" not in text
    assert "- copied:x: effect not available, CI low not available, CI high not available" in text


def test_render_keeps_candidate_order_and_says_so_when_empty():
    report = {}
    first = {"name": "b:first", "effect": 0.1, "lo": 0.0, "hi": 0.2, "source": "s"}
    second = {"name": "a:second", "effect": -0.2, "lo": -0.3, "hi": -0.1, "source": "s"}
    text = F.render_feedback(report, [first, second])
    assert text.index("b:first") < text.index("a:second")
    assert "No trade sets in report." in text
    assert "No candidates." in F.render_feedback(report, [])


def test_render_is_deterministic():
    report = F.anticipated_vs_surprise(_known_answer_rows(), n_boot=200, seed=1)
    assert F.render_feedback(report, []) == F.render_feedback(report, [])


def test_render_with_real_attribution_ranking():
    rows = _frame(
        [
            _rec("acted", f"m{i}", flag, edge, logit_price=lp, league=lg)
            for i, (flag, edge, lp, lg) in enumerate(
                [
                    (True, 0.30, -1.0, "epl"),
                    (False, 0.05, 0.5, "epl"),
                    (True, 0.20, -0.5, "lal"),
                    (False, -0.10, 1.0, "lal"),
                    (True, 0.25, -0.8, "epl"),
                    (False, 0.00, 0.8, "lal"),
                ]
            )
        ]
    )
    report = F.anticipated_vs_surprise(rows, n_boot=100, seed=2)
    candidates = _candidates_from(rows)
    text = F.render_feedback(report, candidates)
    assert text.count("\n- ") == len(candidates)
    for cand in candidates:
        assert cand["name"] in text
