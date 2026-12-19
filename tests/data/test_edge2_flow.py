"""edge2 round-3 flow tests (atom-owned; extend, do not delete the import smoke test).

Synthetic entry frames only: nothing here reads the network, the sibling repo or var/."""

from __future__ import annotations

import datetime as dt
import math

import polars as pl

from backend.data.challenge.edge2 import flow
from backend.data.challenge.edge2.contracts import (
    ENTRY_SCHEMA,
    ESTIMATE_SCHEMA,
    SNAPSHOT_SCHEMA,
    TOKEN_SCHEMA,
    Inputs,
)


def test_flow_imports():
    assert flow.__doc__
    assert [m.name for m in flow.METHODS] == ["ofi_split", "trend_split"]
    assert all(m.phase == "pre_match" for m in flow.METHODS)


def _frame(values: list[float | None], col: str) -> pl.DataFrame:
    return pl.DataFrame({col: values}, schema={col: pl.Float64})


def test_ofi_buckets_are_strict_at_the_band_and_none_for_null():
    df = _frame([None, -0.5, -0.3, 0.0, 0.3, 0.31], "ofi_30")
    got = df.select(flow._bucket_ofi(pl.col("ofi_30")).alias("b"))["b"].to_list()
    # -0.3 and +0.3 are inside the band ("mid"): the comparison is strict.
    assert got == ["none", "neg", "mid", "mid", "mid", "pos"]


def test_trend_buckets_are_strict_at_the_band_and_none_for_null():
    df = _frame([None, -0.03, -0.02, 0.0, 0.02, 0.021], "trend_60")
    got = df.select(flow._bucket_trend(pl.col("trend_60")).alias("b"))["b"].to_list()
    assert got == ["none", "down", "flat", "flat", "flat", "up"]


def test_bucket_rounding_removes_float_noise_at_the_band():
    # A trend of exactly 0.02 that carries float noise above the band must still be "flat".
    noisy = 0.02 + 1e-15
    df = _frame([noisy], "trend_60")
    assert df.select(flow._bucket_trend(pl.col("trend_60")))[0, 0] == "flat"


def _entry(**kw) -> dict:
    row = {c: None for c in ENTRY_SCHEMA}
    price = kw.get("price", 0.40)
    row.update({
        "match_key": "epl-a-b-2025-03-01", "condition_id": "c1", "token": "YES", "leg": "home",
        "league": "EPL", "ts": dt.datetime(2025, 3, 1, 11, 30, tzinfo=dt.UTC), "month": "2025-03",
        "phase": "pre_match", "minute": -30.0, "price": price, "outcome": 1.0,
        "fee": 0.05 * price * (1.0 - price), "kickoff_price": 0.50,
        "price_band": None, "timing": None, "ofi_30": None, "trend_60": None,
    })
    row.update(kw)
    return row


def _inputs(rows: list[dict]) -> Inputs:
    return Inputs(
        entries=pl.DataFrame(rows, schema=ENTRY_SCHEMA),
        tokens=pl.DataFrame(schema=TOKEN_SCHEMA),
        snapshots=pl.DataFrame(schema=SNAPSHOT_SCHEMA),
    )


def _method(name: str):
    return next(m for m in flow.METHODS if m.name == name)


def _cell(out: pl.DataFrame, estimand: str, timing: str) -> dict:
    sub = out.filter((pl.col("estimand") == estimand) & (pl.col("timing") == timing))
    assert sub.height == 1, (estimand, timing, out)
    return sub.row(0, named=True)


def test_ofi_split_realised_and_clv_per_bucket():
    rows = [
        _entry(match_key="epl-a-b-2025-03-01", outcome=1.0, ofi_30=-0.5),
        _entry(match_key="epl-c-d-2025-03-01", condition_id="c2", outcome=0.0, ofi_30=-0.9),
    ]
    out = _method("ofi_split").estimate(None, _inputs(rows), {})
    cell = _cell(out, "ofi_split_realised", "pre|ofi=neg")
    # per share: 1 - 0.40 - 0.012 = 0.588 and 0 - 0.40 - 0.012 = -0.412; mean 0.088, sd of
    # the two match means = sqrt(0.5), se = sqrt(0.5) / sqrt(2) = 0.5.
    assert cell["n_entries"] == 2 and cell["n_matches"] == 2
    assert math.isclose(cell["edge"], 0.088, abs_tol=1e-9)
    assert math.isclose(cell["se"], 0.5, abs_tol=1e-9)
    clv = _cell(out, "ofi_split_clv_identity", "pre|ofi=neg")
    # kickoff 0.50 - 0.40 - 0.012 = 0.088 for both rows: no spread, so se = 0.
    assert math.isclose(clv["edge"], 0.088, abs_tol=1e-9) and clv["se"] == 0.0


def test_null_feature_is_its_own_none_bucket_and_minutes_are_gated():
    rows = [
        _entry(match_key="epl-a-b-2025-03-01", ofi_30=None),
        _entry(match_key="epl-c-d-2025-03-01", condition_id="c2", ofi_30=0.1, minute=-0.5),
        _entry(match_key="epl-e-f-2025-03-01", condition_id="c3", ofi_30=0.1, phase="in_play",
               minute=10.0),
    ]
    out = _method("ofi_split").estimate(None, _inputs(rows), {})
    # Only the first row survives: the 0.5-minute row is not <= -1, the in-play row is pre-match only.
    assert out["timing"].unique().to_list() == ["pre|ofi=none"]
    assert _cell(out, "ofi_split_realised", "pre|ofi=none")["n_entries"] == 1
    assert _cell(out, "ofi_split_clv_identity", "pre|ofi=none")["n_entries"] == 1


def test_trend_split_uses_trend_buckets_and_price_band():
    rows = [
        _entry(match_key="epl-a-b-2025-03-01", trend_60=-0.05, outcome=1.0),
        _entry(match_key="epl-c-d-2025-03-01", condition_id="c2", trend_60=0.05, outcome=0.0),
        _entry(match_key="epl-e-f-2025-03-01", condition_id="c3", trend_60=0.0, outcome=0.0,
               price=0.70, fee=0.05 * 0.70 * 0.30),
    ]
    out = _method("trend_split").estimate(None, _inputs(rows), {})
    assert set(out["timing"].to_list()) == {"pre|trend=down", "pre|trend=up", "pre|trend=flat"}
    assert set(out["price_band"].to_list()) == {"0.35-0.50", "0.65-0.75"}
    down = _cell(out, "trend_split_realised", "pre|trend=down")
    assert down["price_band"] == "0.35-0.50" and down["n_entries"] == 1
    assert math.isclose(down["edge"], 1.0 - 0.40 - 0.012, abs_tol=1e-9)
    assert out.filter(pl.col("estimand") == "trend_split_realised").height == 3


def test_no_fit_state_and_empty_input_gives_no_rows():
    assert flow._fit(_inputs([]), {}) is None
    out = _method("ofi_split").estimate(None, _inputs([]), {})
    assert out.height == 0 and out.columns == list(ESTIMATE_SCHEMA)
