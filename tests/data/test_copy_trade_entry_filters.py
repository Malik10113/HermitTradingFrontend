"""Stage 3 entry-filter library: coverage, leakage, clustering and selection.

Every fixture is hand-built.  Nothing here reads the tape, ``var/``, the clock
or the network; the point is the contract, not a data run.
"""

from __future__ import annotations

import json
import math
from datetime import datetime, timezone

import pytest

from backend.data.copy_trade import entry_filter_contracts as contracts
from backend.data.copy_trade import entry_filters as library
from backend.data.copy_trade.entry_filters import (
    FILTER_FIELD,
    SKIP_REASONS,
    FilterSpec,
    apply_filter,
    evaluate,
    holm_adjust,
    monthly_net,
    run_matrix,
    select_specs,
    specs_for_family,
)


def _settled_ts(month: str) -> int | None:
    """An exit inside ``month``: one hour after its first instant (UTC).

    ``None`` for a label that is not ``YYYY-MM``; such a row is never settled.
    """

    year, sep, mon = month.partition("-")
    if not sep:
        return None
    start = datetime(int(year), int(mon), 1, tzinfo=timezone.utc)
    return int(start.timestamp()) + 3600


def _row(
    *,
    month: str = "2026-01",
    cohort: str = "A",
    delay: int = 30,
    condition: str = "c1",
    price: float | None = 0.05,
    roi: float | None = 0.1,
    net: float | None = 1.0,
    exit_kind: str = "settlement",
    insufficient: bool = False,
) -> dict:
    return {
        "cohort": cohort,
        "delay_seconds": delay,
        "wallet": "w1",
        "condition_id": condition,
        "decision_month": month,
        "exit_ts": _settled_ts(month),
        "signal_price": price,
        "wallet_settlement_roi": roi,
        "wallet_insufficient_history": insufficient,
        "exit_kind": exit_kind,
        "net_pnl_excl_fees_usd": net,
    }


# ---------------------------------------------------------------------------
# specs and band membership
# ---------------------------------------------------------------------------


def test_specs_for_family_reads_the_frozen_bands():
    price = specs_for_family("price_band")
    roi = specs_for_family("wallet_roi")
    assert tuple((s.label, s.low, s.high) for s in price) == contracts.PRICE_BANDS
    assert tuple((s.label, s.low, s.high) for s in roi) == contracts.WALLET_ROI_BANDS
    assert all(isinstance(spec, FilterSpec) for spec in price)


def test_specs_for_unknown_family_raises():
    with pytest.raises(ValueError, match="unknown filter family"):
        specs_for_family("league")


def test_band_membership_includes_the_low_edge_not_the_high_edge():
    spec = specs_for_family("price_band")[1]  # p010_025 [0.1, 0.25)
    kept, counters = apply_filter(
        [_row(price=0.1), _row(price=0.249), _row(price=0.25), _row(price=0.099)],
        spec,
    )
    assert len(kept) == 2
    assert counters == {
        "kept": 2,
        "unknown_feature": 0,
        "insufficient_history": 0,
        "out_of_band": 2,
    }


def test_last_price_band_closes_at_one_but_not_the_others():
    bands = specs_for_family("price_band")
    kept_last, _ = apply_filter([_row(price=1.0)], bands[-1])
    kept_first, counters_first = apply_filter([_row(price=1.0)], bands[0])
    assert len(kept_last) == 1
    assert kept_first == []
    assert counters_first["out_of_band"] == 1


def test_open_wallet_roi_bands_accept_the_tails():
    roi = specs_for_family("wallet_roi")
    low_tail, _ = apply_filter([_row(roi=-9.0)], roi[0])
    high_tail, _ = apply_filter([_row(roi=9.0)], roi[-1])
    assert len(low_tail) == 1 and len(high_tail) == 1
    boundary, _ = apply_filter([_row(roi=-0.2)], roi[1])
    assert len(boundary) == 1  # -0.2 belongs to the upper band


# ---------------------------------------------------------------------------
# coverage: a partition, never a silent drop
# ---------------------------------------------------------------------------


def test_coverage_partition_and_missing_feature_values():
    rows = [
        _row(price=0.05),
        _row(price=None),
        _row(price=0.05, insufficient=True),
        _row(price=0.2),
        _row(price=float("nan")),
        _row(price=0.05, insufficient=False, roi=None),
    ]
    spec = specs_for_family("price_band")[0]
    kept, counters = apply_filter(rows, spec)

    assert set(counters) == {"kept", *SKIP_REASONS}
    assert sum(counters.values()) == len(rows)
    assert counters["unknown_feature"] == 2  # null price and NaN price
    assert counters["insufficient_history"] == 1
    assert counters["out_of_band"] == 1
    # The unrelated null ROI does not affect a price-band spec.
    assert counters["kept"] == 2


def test_insufficient_history_is_never_kept_even_with_a_valid_value():
    rows = [_row(roi=0.7, insufficient=True)]
    for spec in specs_for_family("wallet_roi"):
        kept, counters = apply_filter(rows, spec)
        assert kept == []
        assert counters["insufficient_history"] == 1
        assert counters["kept"] == 0


def test_kept_rows_are_shallow_copies():
    source = _row(price=0.05)
    kept, _ = apply_filter([source], specs_for_family("price_band")[0])
    assert kept[0] == source
    assert kept[0] is not source
    kept[0]["annotated"] = True
    assert "annotated" not in source


def test_apply_filter_rejects_an_unregistered_family():
    with pytest.raises(ValueError, match="unknown filter family"):
        apply_filter([_row()], FilterSpec(family="league", label="epl", low=None, high=None))


def test_filter_field_matches_the_contract():
    assert FILTER_FIELD is contracts.FILTER_FIELD
    assert FILTER_FIELD == {
        "price_band": "signal_price",
        "wallet_roi": "wallet_settlement_roi",
    }


# ---------------------------------------------------------------------------
# monthly net and unresolved rows
# ---------------------------------------------------------------------------


def test_unresolved_rows_are_counted_not_zeroed():
    rows = [
        _row(month="2026-01", net=2.0),
        _row(month="2026-01", net=None, exit_kind="unresolved"),
        _row(month="2026-02", net=-0.5),
    ]
    monthly = monthly_net(rows)
    assert monthly == [
        {"month": "2026-01", "n": 2, "n_resolved": 1, "net_pnl_usd": 2.0},
        {"month": "2026-02", "n": 1, "n_resolved": 1, "net_pnl_usd": -0.5},
    ]

    result = evaluate(rows, n_boot=100, seed=0)
    assert result["n"] == 3
    assert result["unresolved"] == 1
    assert result["n_resolved"] == 2
    assert result["net_pnl_usd"] == pytest.approx(1.5)
    assert result["mean_pnl_usd"] == pytest.approx(0.75)
    assert result["win_rate"] == pytest.approx(0.5)


def test_monthly_net_does_not_fabricate_an_empty_month():
    assert monthly_net([]) == []
    # A month with only unresolved rows exists (it has trades) but has no net:
    # ``None``, never a fabricated 0.0.
    assert monthly_net([_row(month="2026-03", net=None)]) == [
        {"month": "2026-03", "n": 1, "n_resolved": 0, "net_pnl_usd": None}
    ]


def test_zero_resolved_rows_have_no_net_mean_or_win_rate():
    rows = [
        _row(month="2026-01", condition="c1", net=None, exit_kind="unresolved"),
        _row(month="2026-01", condition="c2", net=None, exit_kind="unresolved"),
    ]
    result = evaluate(rows, n_boot=100, seed=0)
    assert result["n"] == 2
    assert result["n_resolved"] == 0
    assert result["unresolved"] == 2
    assert result["net_pnl_usd"] is None
    assert result["mean_pnl_usd"] is None
    assert result["win_rate"] is None
    assert result["clustered_ci"] is None
    assert all(
        entry["n_resolved"] == 0 and entry["net_pnl_usd"] is None
        for entry in result["per_condition"]
    )


def test_per_condition_reports_its_own_resolved_count():
    rows = [
        _row(condition="c1", net=1.0),
        _row(condition="c1", net=None, exit_kind="unresolved"),
        _row(condition="c2", net=None, exit_kind="unresolved"),
    ]
    result = evaluate(rows, n_boot=100, seed=0)
    by_condition = {entry["condition_id"]: entry for entry in result["per_condition"]}
    assert by_condition["c1"] == {
        "condition_id": "c1",
        "n": 2,
        "n_resolved": 1,
        "net_pnl_usd": 1.0,
    }
    assert by_condition["c2"] == {
        "condition_id": "c2",
        "n": 1,
        "n_resolved": 0,
        "net_pnl_usd": None,
    }


# ---------------------------------------------------------------------------
# expanding selection can only read earlier months
# ---------------------------------------------------------------------------


def _leak_rows(month_nets: dict[str, float]) -> list[dict]:
    return [
        _row(month=month, net=net, condition=f"{month}-c{index % 2}")
        for month, net in month_nets.items()
        for index in range(4)
    ]


def _mutate_future(rows: list[dict], from_month: str, value: float) -> list[dict]:
    mutated = [dict(row) for row in rows]
    for row in mutated:
        if row["decision_month"] >= from_month:
            row["net_pnl_excl_fees_usd"] = value
    return mutated


def test_february_selection_ignores_february_and_later_nets():
    rows = _leak_rows({"2026-01": 1.0, "2026-02": 1.0, "2026-03": 1.0})
    mutated = _mutate_future(rows, "2026-02", -100.0)
    spec = specs_for_family("price_band")[0]

    clean = select_specs(rows, mode="expanding", spec=spec, min_selection_trades=3)
    dirty = select_specs(mutated, mode="expanding", spec=spec, min_selection_trades=3)

    clean_feb = next(m for m in clean["months"] if m["month"] == "2026-02")
    dirty_feb = next(m for m in dirty["months"] if m["month"] == "2026-02")
    assert clean_feb["selected"] is True
    assert dirty_feb["selected"] is True  # decided on January alone
    assert dirty_feb["reason"] == clean_feb["reason"] is None


def test_selected_net_is_stable_when_the_selected_month_is_never_chosen():
    # January loses money, so February is never selected: mutating February's
    # rows cannot move the selected total, which is empty in both copies.
    rows = _leak_rows({"2026-01": -1.0, "2026-02": 5.0})
    mutated = _mutate_future(rows, "2026-02", 1_000.0)
    spec = specs_for_family("price_band")[0]

    clean = select_specs(rows, mode="expanding", spec=spec, min_selection_trades=3)
    dirty = select_specs(mutated, mode="expanding", spec=spec, min_selection_trades=3)

    assert clean["selected_months"] == []
    assert dirty["selected_months"] == []
    # Nothing selected has no net: ``None``, not a fabricated 0.0.
    assert clean["selected_net_pnl_usd"] is None
    assert dirty["selected_net_pnl_usd"] is None
    assert clean["selected_n"] == dirty["selected_n"] == 0
    feb = next(m for m in clean["months"] if m["month"] == "2026-02")
    assert feb["selected"] is False
    assert feb["reason"] == "prior_net_nonpositive"


def test_first_month_is_insufficient_prior_and_selection_carries_forward():
    rows = _leak_rows({"2026-01": 2.0, "2026-02": 2.0, "2026-03": -5.0})
    spec = specs_for_family("price_band")[0]
    path = select_specs(rows, mode="expanding", spec=spec, min_selection_trades=3)
    jan, feb, mar = path["months"]
    assert (jan["selected"], jan["reason"]) == (False, "insufficient_prior")
    assert (feb["selected"], feb["reason"]) == (True, None)
    # March reads January + February (both positive), not its own loss.
    assert (mar["selected"], mar["reason"]) == (True, None)
    assert path["selected_months"] == ["2026-02", "2026-03"]
    assert path["selected_n"] == 8


def test_unresolved_month_counts_rows_but_not_a_positive_net():
    rows = _leak_rows({"2026-01": 2.0}) + [
        _row(month="2026-02", condition=f"2026-02-c{index}", net=None)
        for index in range(4)
    ]
    spec = specs_for_family("price_band")[0]
    path = select_specs(rows, mode="expanding", spec=spec, min_selection_trades=3)
    feb = next(month for month in path["months"] if month["month"] == "2026-02")
    assert feb["n"] == 4
    assert feb["n_resolved"] == 0
    assert feb["net_pnl_usd"] is None
    # February is selected on January alone; its own missing net adds nothing.
    assert feb["selected"] is True
    # Only February is selected, and every selected row is unresolved: the
    # selected net is ``None``, never a fabricated zero.
    assert path["selected_months"] == ["2026-02"]
    assert path["selected_net_pnl_usd"] is None


def test_full_sample_selects_every_month_in_sample():
    rows = _leak_rows({"2026-01": -1.0, "2026-02": 1.0})
    spec = specs_for_family("price_band")[0]
    path = select_specs(rows, mode="full_sample", spec=spec)
    assert path["mode"] == "full_sample"
    assert all(m["selected"] and m["reason"] == "in_sample" for m in path["months"])
    assert path["selected_months"] == ["2026-01", "2026-02"]


def test_select_specs_rejects_an_unknown_mode():
    with pytest.raises(ValueError, match="unknown selection mode"):
        select_specs([], mode="rolling", spec=specs_for_family("price_band")[0])


# ---------------------------------------------------------------------------
# clustered interval
# ---------------------------------------------------------------------------


def _ci_rows(values: list[float], clusters: list[str]) -> list[dict]:
    return [
        {
            "condition_id": cluster,
            "net_pnl_excl_fees_usd": value,
            "exit_kind": "settlement",
        }
        for value, cluster in zip(values, clusters)
    ]


def test_clustering_by_condition_widens_the_interval():
    values = [1.0, 1.0, 0.0, 0.0, 2.0, 2.0, -1.0, 0.5]
    grouped = _ci_rows(values, ["c1", "c1", "c2", "c2", "c3", "c3", "c4", "c4"])
    split = _ci_rows(values, [f"c{index}" for index in range(len(values))])

    grouped_ci = evaluate(grouped, n_boot=1000, seed=0)["clustered_ci"]
    split_ci = evaluate(split, n_boot=1000, seed=0)["clustered_ci"]

    assert grouped_ci is not None and split_ci is not None
    grouped_width = grouped_ci["ci_high"] - grouped_ci["ci_low"]
    split_width = split_ci["ci_high"] - split_ci["ci_low"]
    assert grouped_width >= split_width


def test_one_cluster_leaves_the_interval_unavailable():
    result = evaluate(_ci_rows([1.0, -1.0], ["c1", "c1"]), n_boot=100, seed=0)
    assert result["clustered_ci"] is None
    assert result["n"] == 2


# ---------------------------------------------------------------------------
# multiplicity
# ---------------------------------------------------------------------------


def test_holm_keeps_order_and_is_never_below_the_raw_value():
    entries = [
        {"label": "a", "p_raw": 0.01},
        {"label": "b", "p_raw": None},
        {"label": "c", "p_raw": 0.04},
        {"label": "d", "p_raw": 0.03},
    ]
    adjusted = holm_adjust(entries)
    assert [item["label"] for item in adjusted] == ["a", "b", "c", "d"]
    assert adjusted[1] == {"label": "b", "p_raw": None, "p_adj": None}
    for item in adjusted:
        if item["p_raw"] is not None:
            assert item["p_adj"] >= item["p_raw"]
            assert item["p_adj"] <= 1.0
    # Holm step-down: the smallest raw p is multiplied by the family size.
    assert adjusted[0]["p_adj"] == pytest.approx(0.03)
    assert adjusted[3]["p_adj"] == pytest.approx(0.06)


# ---------------------------------------------------------------------------
# the matrix cell
# ---------------------------------------------------------------------------


def _matrix_rows() -> list[dict]:
    rows: list[dict] = []
    for month in ("2026-01", "2026-02"):
        for index in range(6):
            rows.append(
                _row(
                    month=month,
                    condition=f"{month}-c{index % 3}",
                    price=0.05 + 0.02 * index,
                    roi=-0.3 + 0.1 * index,
                    net=0.5 if index % 2 == 0 else -0.25,
                )
            )
        rows.append(
            _row(month=month, condition=f"{month}-c9", net=None, exit_kind="unresolved")
        )
    # A different cohort and delay must not leak into the cell.
    rows.append(_row(month="2026-01", cohort="B", net=99.0))
    rows.append(_row(month="2026-01", delay=0, net=99.0))
    return rows


def test_run_matrix_is_deterministic_and_json_safe():
    rows = _matrix_rows()
    first = run_matrix(rows, family="price_band", cohort="A", delay_s=30, mode="expanding")
    second = run_matrix(rows, family="price_band", cohort="A", delay_s=30, mode="expanding")

    assert first == second
    assert json.loads(json.dumps(first, allow_nan=False)) == first

    assert first["family"] == "price_band"
    assert first["cohort"] == "A"
    assert first["delay_s"] == 30
    assert first["mode"] == "expanding"
    assert first["n_rows"] == 14  # 12 cohort-A rows at delay 30; 2 excluded
    assert first["baseline"]["n"] == 14
    assert first["baseline"]["net_pnl_usd"] == pytest.approx(2 * (3 * 0.5 - 3 * 0.25))


def test_run_matrix_coverage_partitions_and_holm_is_applied():
    cell = run_matrix(
        _matrix_rows(), family="wallet_roi", cohort="A", delay_s=30, mode="full_sample"
    )
    labels = [spec["label"] for spec in cell["specs"]]
    assert labels == [label for label, _, _ in contracts.WALLET_ROI_BANDS]
    for spec in cell["specs"]:
        assert sum(spec["coverage"].values()) == cell["n_rows"]
        assert spec["coverage"]["insufficient_history"] == 0
        if spec["p_raw"] is not None:
            assert spec["p_adj"] >= spec["p_raw"]
        assert spec["walk_forward"]["mode"] == "full_sample"


def test_run_matrix_paired_test_is_none_below_two_shared_months():
    rows = [
        _row(month="2026-01", condition="c1", net=1.0),
        _row(month="2026-01", condition="c2", net=-0.5),
    ]
    cell = run_matrix(rows, family="price_band", cohort="A", delay_s=30, mode="full_sample")
    priced = next(spec for spec in cell["specs"] if spec["label"] == "p000_010")
    assert priced["paired"]["n"] == 1
    assert priced["paired"]["p_two_sided"] is None
    assert priced["p_raw"] is None
    assert priced["p_adj"] is None


def _paired_month_rows(april_band_net: float = 10.0) -> list[dict]:
    """Four months: February and March selected, April never selected."""

    monthly = {
        "2026-01": (1.0, 1.0),
        "2026-02": (2.0, 3.0),
        "2026-03": (-3.0, 1.0),
        "2026-04": (april_band_net, 5.0),
    }
    rows: list[dict] = []
    for month, (band_net, other_net) in monthly.items():
        # The band under test (price 0.05) has four rows; the out-of-band rows
        # make the band's monthly net differ from the baseline's.
        for index in range(4):
            rows.append(
                _row(
                    month=month,
                    condition=f"{month}-band{index % 2}",
                    price=0.05,
                    net=band_net,
                )
            )
        for index in range(2):
            rows.append(
                _row(
                    month=month,
                    condition=f"{month}-other{index % 2}",
                    price=0.5,
                    net=other_net,
                )
            )
    return rows


def _mutate_out_of_band_month(rows: list[dict], month: str, net: float) -> list[dict]:
    """Change only the rows outside the tested band in ``month``.

    The paired difference is the baseline minus the band, so mutating a kept
    row moves both sides equally; an out-of-band row moves the baseline only.
    """

    mutated = [dict(row) for row in rows]
    for row in mutated:
        if row["decision_month"] == month and row["signal_price"] == 0.5:
            row["net_pnl_excl_fees_usd"] = net
    return mutated


def test_expanding_paired_p_ignores_unselected_months():
    clean_rows = _paired_month_rows()
    dirty_rows = _mutate_out_of_band_month(clean_rows, "2026-04", 50.0)
    clean = run_matrix(
        clean_rows,
        family="price_band",
        cohort="A",
        delay_s=30,
        mode="expanding",
        min_selection_trades=3,
    )
    dirty = run_matrix(
        dirty_rows,
        family="price_band",
        cohort="A",
        delay_s=30,
        mode="expanding",
        min_selection_trades=3,
    )
    full_clean = run_matrix(
        clean_rows,
        family="price_band",
        cohort="A",
        delay_s=30,
        mode="full_sample",
    )
    full_dirty = run_matrix(
        dirty_rows,
        family="price_band",
        cohort="A",
        delay_s=30,
        mode="full_sample",
    )

    def priced(cell):
        return next(spec for spec in cell["specs"] if spec["label"] == "p000_010")

    expanding_clean = priced(clean)
    expanding_dirty = priced(dirty)
    assert expanding_clean["walk_forward"]["months"][-1]["month"] == "2026-04"
    assert expanding_clean["walk_forward"]["months"][-1]["selected"] is False
    assert expanding_clean["paired_months"] == ["2026-02", "2026-03"]
    assert expanding_clean["p_raw"] is not None
    assert expanding_clean["p_raw"] == expanding_dirty["p_raw"]

    # The full-sample test reads every shared month, so the same mutation
    # moves its p-value.
    assert priced(full_clean)["paired_months"] == [
        "2026-01",
        "2026-02",
        "2026-03",
        "2026-04",
    ]
    assert priced(full_clean)["p_raw"] != priced(full_dirty)["p_raw"]


def test_run_matrix_forwards_the_registered_bootstrap(monkeypatch):
    calls: list[dict] = []
    real_evaluate = library.evaluate

    def spy(rows, **kwargs):
        calls.append(kwargs)
        return real_evaluate(rows, **kwargs)

    monkeypatch.setattr(library, "evaluate", spy)
    run_matrix(_matrix_rows(), family="wallet_roi", cohort="A", delay_s=30, mode="full_sample")
    assert calls, "evaluate was never called"
    for kwargs in calls:
        assert kwargs == {"n_boot": 1000, "seed": 0, "alpha": 0.05}


def test_run_matrix_rejects_cohort_b_with_expanding():
    with pytest.raises(ValueError, match="not registered for cohort 'B'"):
        run_matrix([], family="price_band", cohort="B", delay_s=30, mode="expanding")


def test_run_matrix_keeps_null_nets_out_of_the_resolved_count():
    rows = [
        _row(month="2026-01", condition="c1", net=None, exit_kind="unresolved"),
        _row(month="2026-01", condition="c2", net=None, exit_kind="unresolved"),
        _row(month="2026-01", condition="c3", net=1.0),
    ]
    cell = run_matrix(rows, family="price_band", cohort="A", delay_s=30, mode="expanding")
    assert cell["baseline"]["n"] == 3
    assert cell["baseline"]["n_resolved"] == 1
    assert cell["baseline"]["net_pnl_usd"] == pytest.approx(1.0)
    assert any(spec["evaluated"]["unresolved"] >= 1 for spec in cell["specs"])
    for spec in cell["specs"]:
        evaluated = spec["evaluated"]
        if evaluated["n_resolved"]:
            assert math.isfinite(evaluated["net_pnl_usd"])
        else:
            assert evaluated["net_pnl_usd"] is None


def test_run_matrix_baseline_net_is_none_when_nothing_resolved():
    rows = [
        _row(month="2026-01", condition="c1", net=None, exit_kind="unresolved"),
        _row(month="2026-01", condition="c2", net=None, exit_kind="unresolved"),
    ]
    cell = run_matrix(rows, family="price_band", cohort="A", delay_s=30, mode="full_sample")
    assert cell["baseline"]["n"] == 2
    assert cell["baseline"]["n_resolved"] == 0
    # No resolved row means no net; ``0.0`` would be a fabricated number.
    assert cell["baseline"]["net_pnl_usd"] is None


def test_run_matrix_rejects_an_unknown_family():
    with pytest.raises(ValueError, match="unknown filter family"):
        run_matrix([], family="league", cohort="A", delay_s=30, mode="expanding")
