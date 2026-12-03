"""Unit tests for the rolling top-q cohort selector.

Every frame here is synthetic Polars data; no tape, fixture, sibling repository
or ``var/`` directory is read.  The tests pin the frozen contract: per-month
size, eligibility, ranking and tie-break, point-in-time behaviour, the
deterministic random control and the turnover arithmetic.
"""

from __future__ import annotations

import polars as pl
import pytest

from backend.data.factors.rolling import (
    ADAPTIVE_MEMBER_COLUMN,
    DEFAULT_RANDOM_SEED,
    RANDOM_MEMBER_COLUMN,
    ROLLING_MEMBER_COLUMN,
    eligible_wallets,
    monthly_turnover,
    select_random_cohort,
    select_rolling_cohort,
    select_rolling_cohort_by_month,
)


def _make_panel(rows: list[dict]) -> pl.DataFrame:
    """Build a synthetic point-in-time panel from per-row dicts."""
    months = sorted({int(row["month_index"]) for row in rows})
    labels = {index: f"2026-{index:02d}" for index in months}
    return pl.DataFrame(
        {
            "wallet": [row["wallet"] for row in rows],
            "month_index": pl.Series(
                [int(row["month_index"]) for row in rows], dtype=pl.Int32
            ),
            "month": [labels[int(row["month_index"])] for row in rows],
            "month_end": pl.Series(
                [
                    # Deterministic placeholder; never used by the selector.
                    None
                    for _ in rows
                ],
                dtype=pl.Datetime("us", "UTC"),
            ),
            "resolved_markets_count": pl.Series(
                [int(row.get("markets", 30)) for row in rows], dtype=pl.Int64
            ),
            "cum_notional_usd": pl.Series(
                [float(row.get("notional", 50_000.0)) for row in rows],
                dtype=pl.Float64,
            ),
            "active_within_31d": pl.Series(
                [bool(row.get("active", True)) for row in rows], dtype=pl.Boolean
            ),
            "shrunk_roi": pl.Series(
                [row.get("shrunk_roi") for row in rows], dtype=pl.Float64
            ),
            "notional_shrunk_roi": pl.Series(
                [row.get("notional_shrunk_roi") for row in rows], dtype=pl.Float64
            ),
        }
    )


def _members(panel: pl.DataFrame, column: str) -> set[tuple[int, str]]:
    """``(month_index, wallet)`` pairs flagged in ``column``."""
    selected = panel.filter(pl.col(column))
    return set(zip(selected["month_index"].to_list(), selected["wallet"].to_list()))


def _rows_for_month(
    month_index: int, wallets: list[str], **overrides
) -> list[dict]:
    rows = []
    for position, wallet in enumerate(wallets):
        row = {
            "wallet": wallet,
            "month_index": month_index,
            "shrunk_roi": float(position),
            "notional_shrunk_roi": float(position),
        }
        row.update(overrides)
        rows.append(row)
    return rows


def test_per_month_size_rounds_and_floors_at_one() -> None:
    wallets = [f"w{position:02d}" for position in range(37)]
    panel = _make_panel(_rows_for_month(1, wallets))

    ten_percent = select_rolling_cohort(panel, q=0.10)
    assert ten_percent[ROLLING_MEMBER_COLUMN].sum() == 4  # round(3.7) == 4

    tiny = select_rolling_cohort(panel, q=0.001)
    assert tiny[ROLLING_MEMBER_COLUMN].sum() == 1  # round(0.037) -> 0 -> floor 1


def test_size_is_per_month_not_across_the_whole_panel() -> None:
    rows = _rows_for_month(1, [f"a{position:02d}" for position in range(10)])
    rows += _rows_for_month(2, [f"b{position:02d}" for position in range(10)])
    panel = _make_panel(rows)

    result = select_rolling_cohort(panel, q=0.3)

    for month_index in (1, 2):
        assert result.filter(pl.col("month_index") == month_index)[
            ROLLING_MEMBER_COLUMN
        ].sum() == 3


def test_selection_is_drawn_from_the_full_pool_beyond_fifty() -> None:
    wallets = [f"w{position:03d}" for position in range(60)]
    rows = _rows_for_month(1, wallets)
    # One ineligible wallet with the best metric must never be selected.
    rows.append(
        {
            "wallet": "zzz_ineligible",
            "month_index": 1,
            "shrunk_roi": 999.0,
            "active": False,
        }
    )
    panel = _make_panel(rows)

    result = select_rolling_cohort(panel, q=0.9)

    assert result[ROLLING_MEMBER_COLUMN].sum() == 54  # round(0.9 * 60)
    assert "zzz_ineligible" not in set(
        result.filter(pl.col(ROLLING_MEMBER_COLUMN))["wallet"].to_list()
    )
    eligible = eligible_wallets(panel)
    assert _members(result, ROLLING_MEMBER_COLUMN) <= _members(
        eligible.with_columns(pl.lit(True).alias(ROLLING_MEMBER_COLUMN)),
        ROLLING_MEMBER_COLUMN,
    )


def test_ranking_is_metric_descending_with_wallet_ascending_tie_break() -> None:
    rows = [
        {"wallet": "w_a", "month_index": 1, "shrunk_roi": 0.20},
        {"wallet": "w_b", "month_index": 1, "shrunk_roi": 0.20},
        {"wallet": "w_c", "month_index": 1, "shrunk_roi": 0.30},
        {"wallet": "w_d", "month_index": 1, "shrunk_roi": 0.10},
        {"wallet": "w_e", "month_index": 1, "shrunk_roi": 0.05},
    ]
    panel = _make_panel(rows)

    result = select_rolling_cohort(panel, q=0.6)  # size 3

    assert _members(result, ROLLING_MEMBER_COLUMN) == {
        (1, "w_c"),
        (1, "w_a"),
        (1, "w_b"),
    }


def test_selection_ignores_a_forward_looking_reordering_column() -> None:
    wallets = [f"w{position:02d}" for position in range(12)]
    rows = _rows_for_month(1, wallets)
    panel = _make_panel(rows)
    before = select_rolling_cohort(panel, q=0.25)

    # forward_roi is deliberately anti-correlated with shrunk_roi: ranking by
    # it would pick the opposite cohort, so a point-in-time selector must not.
    enriched = panel.with_columns(
        pl.Series(
            "forward_roi",
            [float(-position) for position in range(len(wallets))],
            dtype=pl.Float64,
        )
    )
    after = select_rolling_cohort(enriched, q=0.25)

    assert _members(before, ROLLING_MEMBER_COLUMN) == _members(
        after, ROLLING_MEMBER_COLUMN
    )


def test_ineligible_rows_get_false_even_when_they_rank_high() -> None:
    rows = _rows_for_month(1, [f"w{position:02d}" for position in range(6)])
    rows[5]["markets"] = 5  # too few resolved markets
    rows[4]["notional"] = 100.0  # below the notional floor
    rows[3]["active"] = False  # not active
    panel = _make_panel(rows)

    result = select_rolling_cohort(panel, q=0.5)

    flags = dict(zip(result["wallet"].to_list(), result[ROLLING_MEMBER_COLUMN].to_list()))
    assert flags["w05"] is False
    assert flags["w04"] is False
    assert flags["w03"] is False


def test_random_control_is_order_independent_and_size_matched() -> None:
    wallets = [f"w{position:02d}" for position in range(20)]
    rows = _rows_for_month(1, wallets) + _rows_for_month(2, wallets)
    panel = _make_panel(rows)

    rolling = select_rolling_cohort(panel, q=0.25)
    random_once = select_random_cohort(panel, q=0.25, seed=DEFAULT_RANDOM_SEED)
    random_twice = select_random_cohort(panel, q=0.25, seed=DEFAULT_RANDOM_SEED)

    reversed_panel = panel.reverse()
    random_reversed = select_random_cohort(
        reversed_panel, q=0.25, seed=DEFAULT_RANDOM_SEED
    )

    assert _members(random_once, RANDOM_MEMBER_COLUMN) == _members(
        random_twice, RANDOM_MEMBER_COLUMN
    )
    assert _members(random_once, RANDOM_MEMBER_COLUMN) == _members(
        random_reversed, RANDOM_MEMBER_COLUMN
    )
    for month_index in (1, 2):
        rolling_count = rolling.filter(pl.col("month_index") == month_index)[
            ROLLING_MEMBER_COLUMN
        ].sum()
        random_count = random_once.filter(pl.col("month_index") == month_index)[
            RANDOM_MEMBER_COLUMN
        ].sum()
        assert rolling_count == random_count == 5


def test_a_different_seed_changes_membership() -> None:
    wallets = [f"w{position:02d}" for position in range(20)]
    panel = _make_panel(_rows_for_month(1, wallets))

    first = select_random_cohort(panel, q=0.5, seed=DEFAULT_RANDOM_SEED)
    second = select_random_cohort(panel, q=0.5, seed=DEFAULT_RANDOM_SEED + 1)

    assert _members(first, RANDOM_MEMBER_COLUMN) != _members(
        second, RANDOM_MEMBER_COLUMN
    )


def test_monthly_turnover_arithmetic_and_edge_cases() -> None:
    rows = [
        {"wallet": "a", "month_index": 1, "member": True},
        {"wallet": "b", "month_index": 1, "member": True},
        {"wallet": "a", "month_index": 2, "member": True},
        {"wallet": "c", "month_index": 2, "member": True},
        {"wallet": "a", "month_index": 3, "member": True},
    ]
    panel = _make_panel(rows).with_columns(pl.Series("member", [row["member"] for row in rows]))

    assert monthly_turnover(panel, member_column="member") == [
        {"month": "2026-01", "members": 2, "turnover": None},
        {"month": "2026-02", "members": 2, "turnover": 0.5},
        {"month": "2026-03", "members": 1, "turnover": 0.5},
    ]


def test_monthly_turnover_is_none_after_an_empty_month() -> None:
    rows = [
        {"wallet": "a", "month_index": 1, "member": False},
        {"wallet": "b", "month_index": 1, "member": False},
        {"wallet": "a", "month_index": 2, "member": True},
        {"wallet": "b", "month_index": 2, "member": False},
        {"wallet": "a", "month_index": 3, "member": True},
        {"wallet": "b", "month_index": 3, "member": True},
    ]
    panel = _make_panel(rows).with_columns(pl.Series("member", [row["member"] for row in rows]))

    assert monthly_turnover(panel, member_column="member") == [
        {"month": "2026-01", "members": 0, "turnover": None},
        {"month": "2026-02", "members": 1, "turnover": None},
        {"month": "2026-03", "members": 2, "turnover": 0.0},
    ]


def test_monthly_turnover_honours_a_custom_month_label_column() -> None:
    rows = [
        {"wallet": "a", "month_index": 1, "member": True, "label": "January"},
        {"wallet": "b", "month_index": 2, "member": True, "label": "February"},
    ]
    panel = _make_panel(rows).with_columns(
        pl.Series("member", [True, True]),
        pl.Series("label", ["January", "February"]),
    )

    assert monthly_turnover(
        panel, member_column="member", month_column="label"
    ) == [
        {"month": "January", "members": 1, "turnover": None},
        {"month": "February", "members": 1, "turnover": 1.0},
    ]


def test_empty_panel_yields_an_empty_boolean_column_and_no_turnover() -> None:
    panel = _make_panel([])

    rolled = select_rolling_cohort(panel, q=0.2)
    randomised = select_random_cohort(panel, q=0.2)

    assert rolled.height == 0
    assert rolled.schema[ROLLING_MEMBER_COLUMN] == pl.Boolean
    assert randomised.schema[RANDOM_MEMBER_COLUMN] == pl.Boolean
    assert monthly_turnover(rolled, member_column=ROLLING_MEMBER_COLUMN) == []


def test_eligibility_filters_each_condition() -> None:
    rows = [
        {"wallet": "ok", "month_index": 1},
        {"wallet": "inactive", "month_index": 1, "active": False},
        {"wallet": "few_markets", "month_index": 1, "markets": 19},
        {"wallet": "low_notional", "month_index": 1, "notional": 9_999.0},
    ]
    panel = _make_panel(rows)

    eligible = eligible_wallets(panel)

    assert eligible["wallet"].to_list() == ["ok"]


@pytest.mark.parametrize("q", [0, 0.0, 1.5, -0.1, True, False, float("nan")])
def test_invalid_q_raises_naming_the_field(q) -> None:
    panel = _make_panel(_rows_for_month(1, ["a", "b"]))

    with pytest.raises(ValueError, match="q"):
        select_rolling_cohort(panel, q=q)
    with pytest.raises(ValueError, match="q"):
        select_random_cohort(panel, q=q)


def test_unknown_metric_raises_naming_the_field() -> None:
    panel = _make_panel(_rows_for_month(1, ["a", "b"]))

    with pytest.raises(ValueError, match="metric"):
        select_rolling_cohort(panel, q=0.5, metric="raw_roi")


@pytest.mark.parametrize("out_column", ["wallet", "month", "month_index", "month_end"])
def test_reserved_out_column_raises(out_column: str) -> None:
    panel = _make_panel(_rows_for_month(1, ["a", "b"]))

    with pytest.raises(ValueError, match="out_column"):
        select_rolling_cohort(panel, q=0.5, out_column=out_column)


def test_existing_out_column_raises() -> None:
    panel = _make_panel(_rows_for_month(1, ["a", "b"]))
    panel = panel.with_columns(pl.lit(False).alias("already_here"))

    with pytest.raises(ValueError, match="out_column"):
        select_rolling_cohort(panel, q=0.5, out_column="already_here")


def test_missing_required_column_raises_naming_it() -> None:
    panel = _make_panel(_rows_for_month(1, ["a", "b"])).drop("cum_notional_usd")

    with pytest.raises(ValueError, match="cum_notional_usd"):
        select_rolling_cohort(panel, q=0.5)


def test_adaptive_per_month_q_yields_different_sizes() -> None:
    rows = _rows_for_month(1, [f"a{position:02d}" for position in range(10)])
    rows += _rows_for_month(2, [f"b{position:02d}" for position in range(20)])
    panel = _make_panel(rows)

    result = select_rolling_cohort_by_month(panel, q_by_month={1: 0.3, 2: 0.5})

    assert result.filter(pl.col("month_index") == 1)[
        ADAPTIVE_MEMBER_COLUMN
    ].sum() == 3
    assert result.filter(pl.col("month_index") == 2)[
        ADAPTIVE_MEMBER_COLUMN
    ].sum() == 10


def test_adaptive_each_month_matches_the_fixed_q_selector() -> None:
    rows = _rows_for_month(1, [f"a{position:02d}" for position in range(10)])
    rows += _rows_for_month(2, [f"b{position:02d}" for position in range(10)])
    panel = _make_panel(rows)

    adaptive = select_rolling_cohort_by_month(panel, q_by_month={1: 0.2, 2: 0.8})
    month_one = select_rolling_cohort(
        panel.filter(pl.col("month_index") == 1), q=0.2
    )
    month_two = select_rolling_cohort(
        panel.filter(pl.col("month_index") == 2), q=0.8
    )

    assert _members(adaptive, ADAPTIVE_MEMBER_COLUMN) == _members(
        month_one, ROLLING_MEMBER_COLUMN
    ) | _members(month_two, ROLLING_MEMBER_COLUMN)


def test_adaptive_month_absent_from_mapping_gets_no_members() -> None:
    rows = _rows_for_month(1, [f"a{position:02d}" for position in range(6)])
    rows += _rows_for_month(2, [f"b{position:02d}" for position in range(6)])
    panel = _make_panel(rows)

    result = select_rolling_cohort_by_month(panel, q_by_month={1: 0.5})

    assert result.filter(pl.col("month_index") == 1)[
        ADAPTIVE_MEMBER_COLUMN
    ].sum() == 3
    assert result.filter(pl.col("month_index") == 2)[
        ADAPTIVE_MEMBER_COLUMN
    ].sum() == 0


def test_adaptive_floors_each_month_at_one_member() -> None:
    rows = _rows_for_month(1, [f"a{position:02d}" for position in range(5)])
    rows += _rows_for_month(2, [f"b{position:02d}" for position in range(5)])
    panel = _make_panel(rows)

    result = select_rolling_cohort_by_month(panel, q_by_month={1: 0.001, 2: 0.2})

    assert result.filter(pl.col("month_index") == 1)[
        ADAPTIVE_MEMBER_COLUMN
    ].sum() == 1
    assert result.filter(pl.col("month_index") == 2)[
        ADAPTIVE_MEMBER_COLUMN
    ].sum() == 1


def test_adaptive_ranking_uses_metric_desc_wallet_asc_tie_break() -> None:
    rows = [
        {"wallet": "w_a", "month_index": 1, "shrunk_roi": 0.20},
        {"wallet": "w_b", "month_index": 1, "shrunk_roi": 0.20},
        {"wallet": "w_c", "month_index": 1, "shrunk_roi": 0.30},
        {"wallet": "w_d", "month_index": 1, "shrunk_roi": 0.10},
    ]
    panel = _make_panel(rows)

    result = select_rolling_cohort_by_month(panel, q_by_month={1: 0.5})

    assert _members(result, ADAPTIVE_MEMBER_COLUMN) == {
        (1, "w_c"),
        (1, "w_a"),
    }


def test_adaptive_ignores_ineligible_rows_and_forward_columns() -> None:
    rows = _rows_for_month(1, [f"w{position:02d}" for position in range(8)])
    rows.append(
        {
            "wallet": "zzz_ineligible",
            "month_index": 1,
            "shrunk_roi": 999.0,
            "active": False,
        }
    )
    panel = _make_panel(rows)
    before = select_rolling_cohort_by_month(panel, q_by_month={1: 0.5})

    enriched = panel.with_columns(
        pl.Series(
            "forward_roi",
            [float(-position) for position in range(panel.height)],
            dtype=pl.Float64,
        )
    )
    after = select_rolling_cohort_by_month(enriched, q_by_month={1: 0.5})

    assert _members(before, ADAPTIVE_MEMBER_COLUMN) == _members(
        after, ADAPTIVE_MEMBER_COLUMN
    )
    assert "zzz_ineligible" not in {
        wallet for _, wallet in _members(after, ADAPTIVE_MEMBER_COLUMN)
    }


def test_adaptive_is_deterministic_under_reversed_row_order() -> None:
    rows = _rows_for_month(1, [f"a{position:02d}" for position in range(12)])
    rows += _rows_for_month(2, [f"b{position:02d}" for position in range(12)])
    panel = _make_panel(rows)

    forward = select_rolling_cohort_by_month(
        panel, q_by_month={1: 0.25, 2: 0.75}
    )
    backward = select_rolling_cohort_by_month(
        panel.reverse(), q_by_month={1: 0.25, 2: 0.75}
    )

    assert _members(forward, ADAPTIVE_MEMBER_COLUMN) == _members(
        backward, ADAPTIVE_MEMBER_COLUMN
    )


def test_adaptive_does_not_mutate_input_and_preserves_row_order() -> None:
    panel = _make_panel(_rows_for_month(1, ["a", "b", "c"]))
    wallets_before = panel["wallet"].to_list()

    result = select_rolling_cohort_by_month(panel, q_by_month={1: 0.5})

    assert ADAPTIVE_MEMBER_COLUMN not in panel.columns
    assert result.columns == [*panel.columns, ADAPTIVE_MEMBER_COLUMN]
    assert result["wallet"].to_list() == wallets_before
    assert result.schema[ADAPTIVE_MEMBER_COLUMN] == pl.Boolean


def test_adaptive_empty_panel_returns_typed_empty_frame() -> None:
    panel = _make_panel([])

    result = select_rolling_cohort_by_month(panel, q_by_month={})

    assert result.height == 0
    assert result.schema[ADAPTIVE_MEMBER_COLUMN] == pl.Boolean


@pytest.mark.parametrize("month_index", [9, "1", True, 1.0])
def test_adaptive_key_must_be_a_present_panel_int(month_index) -> None:
    panel = _make_panel(_rows_for_month(1, ["a", "b"]))

    with pytest.raises(ValueError, match="q_by_month"):
        select_rolling_cohort_by_month(panel, q_by_month={month_index: 0.5})


@pytest.mark.parametrize("q", [0, 0.0, 1.5, -0.1, True, False, float("nan")])
def test_adaptive_invalid_q_raises_naming_q_by_month(q) -> None:
    panel = _make_panel(_rows_for_month(1, ["a", "b"]))

    with pytest.raises(ValueError, match="q"):
        select_rolling_cohort_by_month(panel, q_by_month={1: q})


def test_adaptive_reuses_out_column_and_metric_validation() -> None:
    panel = _make_panel(_rows_for_month(1, ["a", "b"]))

    with pytest.raises(ValueError, match="out_column"):
        select_rolling_cohort_by_month(
            panel, q_by_month={1: 0.5}, out_column="wallet"
        )
    with pytest.raises(ValueError, match="metric"):
        select_rolling_cohort_by_month(
            panel, q_by_month={1: 0.5}, metric="raw_roi"
        )
    custom = select_rolling_cohort_by_month(
        panel, q_by_month={1: 0.5}, out_column="chosen"
    )
    assert "chosen" in custom.columns
