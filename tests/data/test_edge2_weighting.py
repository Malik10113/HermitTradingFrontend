"""edge2 weighting tests (atom-owned; extend, do not delete the import smoke test)."""

import math

import polars as pl
import pytest

from backend.data.challenge.edge2 import weighting
from backend.data.challenge.edge2.common import empty_estimates
from backend.data.challenge.edge2.contracts import ESTIMATE_SCHEMA, Inputs, TOKEN_SCHEMA


def test_weighting_imports():
    assert weighting.__doc__


_COLS = {"match_key": pl.Utf8, "price": pl.Float64, "outcome": pl.Float64, "fee": pl.Float64,
         "price_band": pl.Utf8, "timing": pl.Utf8}


def _entries(rows: list[dict]) -> pl.DataFrame:
    if not rows:
        return pl.DataFrame(schema=_COLS)
    base = {"match_key": "m", "price": 0.5, "outcome": 1.0, "fee": 0.0125,
            "price_band": "0.35-0.50", "timing": "pre:0-15"}
    return pl.DataFrame([{**base, **r} for r in rows], schema=_COLS)


def _inputs(entries: pl.DataFrame) -> Inputs:
    return Inputs(entries=entries, tokens=pl.DataFrame(schema=TOKEN_SCHEMA),
                  snapshots=pl.DataFrame())


def _run(method, entries: pl.DataFrame) -> pl.DataFrame:
    state = method.fit(_inputs(entries), {})
    return method.estimate(state, _inputs(entries), {})


MATCH = next(m for m in weighting.METHODS if m.name == "settle_match")
FILL = next(m for m in weighting.METHODS if m.name == "settle_fill")

# edge per share with price 0.5, fee 0.0125: outcome 1 -> 0.4875, outcome 0 -> -0.5125
WIN = 1.0 - 0.5 - 0.0125
LOSS = 0.0 - 0.5 - 0.0125


def _two_match_frame() -> pl.DataFrame:
    # match A: 9 fills, all winning; match B: 1 fill, losing.
    rows = [{"match_key": "A", "outcome": 1.0} for _ in range(9)]
    rows.append({"match_key": "B", "outcome": 0.0})
    return _entries(rows)


def test_match_weighted_is_mean_of_match_means():
    out = _run(MATCH, _two_match_frame())
    row = out.row(0, named=True)
    # mean of (WIN, LOSS) = (WIN + LOSS) / 2
    assert row["edge"] == pytest.approx((WIN + LOSS) / 2)
    assert row["n_entries"] == 10
    assert row["n_matches"] == 2
    assert row["method"] == "settle_match"
    assert row["estimand"] == "settle_edge_match_weighted"


def test_fill_weighted_is_row_mean():
    out = _run(FILL, _two_match_frame())
    row = out.row(0, named=True)
    # (9 * WIN + LOSS) / 10 = 0.3875
    assert row["edge"] == pytest.approx((9 * WIN + LOSS) / 10)
    assert row["edge"] == pytest.approx(0.3875)
    assert row["n_entries"] == 10
    assert row["n_matches"] == 2
    assert row["method"] == "settle_fill"
    assert row["estimand"] == "settle_edge_fill_weighted"


def test_match_and_fill_weights_differ_on_unbalanced_matches():
    entries = _two_match_frame()
    m = _run(MATCH, entries).row(0, named=True)["edge"]
    f = _run(FILL, entries).row(0, named=True)["edge"]
    assert m != pytest.approx(f)


def test_fee_is_subtracted():
    # Two matches, one fill each, outcome 1 at price 0.5: fee 0.05 * 0.5 * 0.5 = 0.0125.
    entries = pl.DataFrame({
        "match_key": ["A", "B"], "price": [0.5, 0.5], "outcome": [1.0, 1.0],
        "fee": [0.0125, 0.0125], "price_band": ["0.35-0.50"] * 2, "timing": ["pre:0-15"] * 2,
    })
    row = _run(MATCH, entries).row(0, named=True)
    assert row["edge"] == pytest.approx(1.0 - 0.5 - 0.0125)
    assert row["edge"] == pytest.approx(0.4875)


def test_one_row_per_cell_and_sorted():
    entries = pl.DataFrame({
        "match_key": ["A", "B", "C", "D"],
        "price": [0.5, 0.5, 0.9, 0.9],
        "outcome": [1.0, 0.0, 1.0, 1.0],
        "fee": [0.0125, 0.0125, 0.0045, 0.0045],
        "price_band": ["0.85-0.95", "0.85-0.95", "0.35-0.50", "0.35-0.50"],
        "timing": ["pre:0-15", "inplay:0-30", "pre:0-15", "pre:0-15"],
    })
    out = _run(MATCH, entries)
    keys = list(zip(out["price_band"].to_list(), out["timing"].to_list()))
    assert keys == sorted(keys)
    assert len(keys) == len(set(keys)) == 3
    assert out.filter((pl.col("price_band") == "0.35-0.50") & (pl.col("timing") == "pre:0-15")).height == 1


def test_cell_with_single_match_has_null_se_and_ci():
    entries = _entries([{"match_key": "A", "outcome": 1.0}])
    row = _run(FILL, entries).row(0, named=True)
    assert row["n_matches"] == 1
    assert row["edge"] == pytest.approx(WIN)
    assert row["se"] is None or math.isnan(row["se"])
    assert row["ci_lo"] is None and row["ci_hi"] is None


@pytest.mark.parametrize("method", [MATCH, FILL])
def test_schema_is_exact(method):
    out = _run(method, _two_match_frame())
    assert out.schema == pl.DataFrame(schema=ESTIMATE_SCHEMA).schema
    assert list(out.columns) == list(ESTIMATE_SCHEMA)
    assert out["clv"].null_count() == out.height
    assert out["calib"].null_count() == out.height
    assert out["note"].to_list() == [""] * out.height


@pytest.mark.parametrize("method", [MATCH, FILL])
def test_empty_input_returns_empty_estimates(method):
    empty = _entries([])
    out = _run(method, empty)
    assert out.height == 0
    assert out.schema == empty_estimates().schema
    assert list(out.columns) == list(ESTIMATE_SCHEMA)


def test_fit_returns_none():
    assert weighting._fit(_inputs(_two_match_frame()), {}) is None


def test_se_values():
    # Match A: 9 fills at edge 1.0; match B: 1 fill at edge 0.0 (price 0, fee 0, so edge = outcome).
    rows = [{"match_key": "A", "outcome": 1.0, "price": 0.0, "fee": 0.0} for _ in range(9)]
    rows.append({"match_key": "B", "outcome": 0.0, "price": 0.0, "fee": 0.0})
    entries = _entries(rows)
    m = _run(MATCH, entries).row(0, named=True)
    f = _run(FILL, entries).row(0, named=True)
    # Match-weighted: per-match means (1, 0): sd(ddof=1) = sqrt(0.5), se = sqrt(0.5) / sqrt(2) = 0.5.
    assert m["edge"] == pytest.approx(0.5, abs=1e-12)
    assert m["se"] == pytest.approx(0.5, abs=1e-12)
    # Fill-weighted: row mean 0.9; sandwich sum of r^2 = 0.81 + 0.81, times k/(k-1) = 2, sqrt / 10 = 0.18.
    assert f["edge"] == pytest.approx(0.9, abs=1e-12)
    assert f["se"] == pytest.approx(0.18, abs=1e-12)
