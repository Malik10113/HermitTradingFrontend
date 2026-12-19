"""C3 edge-map core: entry construction, buckets, cluster bootstrap, BH, stability.

Every frame is built in-test from literals or a seeded generator; nothing reads
files, the network or the sibling repository.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

import numpy as np
import polars as pl
import pytest

from backend.data.challenge.edge_map import (
    EDGE_MAP_VERSION,
    BucketGrid,
    EdgeMapParams,
    bh_adjust,
    bucket_table,
    buyer_entries,
    mark_candidates,
    monthly_table,
    params_hash,
    stability,
)

BASE = datetime(2025, 3, 1, 12, tzinfo=timezone.utc)

SCHEMA = {
    "ts": pl.Datetime("us", "UTC"),
    "match_id": pl.String,
    "token_id": pl.String,
    "is_yes": pl.Boolean,
    "price_yes": pl.Float64,
    "shares": pl.Float64,
    "usd": pl.Float64,
    "taker_buy": pl.Boolean,
    "phase": pl.String,
    "seconds_to_kickoff": pl.Float64,
    "league": pl.String,
    "yes_outcome": pl.Int64,
    "trailing_usd_1h": pl.Float64,
}
DEFAULT = {
    "ts": BASE,
    "match_id": "m1",
    "token_id": "m1-yes",
    "is_yes": True,
    "price_yes": 0.3,
    "shares": 10.0,
    "usd": 3.0,
    "taker_buy": True,
    "phase": "pre_match",
    "seconds_to_kickoff": 3600.0,
    "league": "epl",
    "yes_outcome": 1,
    "trailing_usd_1h": 5000.0,
}
NO_FEE = EdgeMapParams(fee_rate=0.0, min_entries=1, min_matches=1)


def _fills(recs: list[dict]) -> pl.DataFrame:
    return pl.DataFrame([{**DEFAULT, **r} for r in recs], schema=SCHEMA)


def _planted(prefix: str, n_matches: int, per_match: int, price_yes: float, p_win: float, seed: int) -> list[dict]:
    """Independent Bernoulli(p_win) outcomes per fill, one match id per block of fills."""
    rng = np.random.default_rng(seed)
    recs: list[dict] = []
    for m in range(n_matches):
        outs = rng.random(per_match) < p_win
        for j in range(per_match):
            recs.append(
                {
                    "ts": BASE + timedelta(seconds=m * per_match + j),
                    "match_id": f"{prefix}{m:03d}",
                    "token_id": f"{prefix}{m:03d}-yes",
                    "price_yes": price_yes,
                    "yes_outcome": int(outs[j]),
                    "seconds_to_kickoff": 7200.0,  # 120 min before kickoff -> pre:60-360
                }
            )
    return recs


# ----------------------------------------------------------------- entries


def test_version_and_yes_no_outcome_flip():
    assert EDGE_MAP_VERSION == "challenge.edge_map.v1"
    fills = _fills(
        [
            {"is_yes": True, "price_yes": 0.3, "yes_outcome": 1},
            {"is_yes": False, "price_yes": 0.3, "yes_outcome": 1, "token_id": "m1-no"},
        ]
    )
    entries, counts = buyer_entries(fills, EdgeMapParams())
    rows = entries.sort("side").to_dicts()
    yes, no = rows[1], rows[0]
    assert (yes["side"], yes["price"], yes["outcome"]) == ("YES", pytest.approx(0.3), 1.0)
    assert (no["side"], no["price"], no["outcome"]) == ("NO", pytest.approx(0.7), 0.0)
    assert yes["edge_per_share"] == pytest.approx(1 - 0.3 - 0.05 * 0.3 * 0.7)
    assert no["edge_per_share"] == pytest.approx(0 - 0.7 - 0.05 * 0.7 * 0.3)
    assert counts["kept"] == 2


def test_taker_sells_excluded_and_counted():
    fills = _fills(
        [
            {},
            {"taker_buy": False},
            {"taker_buy": False, "match_id": "m2"},
        ]
    )
    entries, counts = buyer_entries(fills, NO_FEE)
    assert entries.height == 1
    assert counts["not_taker_buy"] == 2
    assert counts["kept"] == 1
    assert sum(counts.values()) == fills.height


def test_phase_unknown_post_and_null_phase_excluded_and_counted():
    fills = _fills(
        [
            {},
            {"phase": "unknown", "seconds_to_kickoff": None},
            {"phase": None},
            {"phase": "post", "seconds_to_kickoff": -7200.0},
            {"phase": "pre_match", "seconds_to_kickoff": None},
        ]
    )
    entries, counts = buyer_entries(fills, NO_FEE)
    assert entries.height == 1
    assert counts["phase_unknown"] == 3
    assert counts["phase_post"] == 1
    assert counts["kept"] == 1
    assert sum(counts.values()) == fills.height


def test_null_outcome_and_price_out_of_grid_excluded_and_counted():
    fills = _fills(
        [
            {},
            {"yes_outcome": None, "match_id": "m2"},
            {"price_yes": 0.96, "match_id": "m3"},  # YES at 0.96 >= 0.95
            {"is_yes": False, "price_yes": 0.04, "match_id": "m4"},  # NO at 0.96
            {"price_yes": 0.04, "match_id": "m5"},  # YES at 0.04 < 0.05
            {"price_yes": 0.05, "match_id": "m6"},  # boundary, kept
        ]
    )
    entries, counts = buyer_entries(fills, NO_FEE)
    assert counts["null_outcome"] == 1
    assert counts["price_out_of_grid"] == 3
    assert counts["kept"] == 2
    assert sum(counts.values()) == fills.height


def test_price_band_edges_are_half_open():
    prices = [0.05, 0.149, 0.15, 0.85, 0.9499]
    fills = _fills([{"price_yes": p, "match_id": f"m{i}"} for i, p in enumerate(prices)])
    entries, counts = buyer_entries(fills, NO_FEE)
    bands = dict(zip(entries["price"].to_list(), entries["price_band"].to_list()))
    assert bands[0.05] == "0.05-0.15"
    assert bands[0.149] == "0.05-0.15"
    assert bands[0.15] == "0.15-0.25"
    assert bands[0.85] == "0.85-0.95"
    assert bands[0.9499] == "0.85-0.95"
    assert counts["kept"] == 5


def test_fee_is_rate_times_p_times_one_minus_p():
    fills = _fills([{"price_yes": 0.5, "is_yes": True}])
    entries, _ = buyer_entries(fills, EdgeMapParams(fee_rate=0.05))
    assert entries["fee_per_share"][0] == pytest.approx(0.0125)
    assert entries["edge_per_share"][0] == pytest.approx(1 - 0.5 - 0.0125)


def test_dated_fee_rate_fn_replaces_rate_and_zero_gives_zero_fee():
    fills = _fills([{"price_yes": 0.5}])
    zero, _ = buyer_entries(fills, EdgeMapParams(fee_rate=0.05), fee_rate_fn=lambda _ts: 0.0)
    assert zero["fee_per_share"][0] == 0.0
    assert zero["edge_per_share"][0] == pytest.approx(0.5)
    dated, _ = buyer_entries(fills, EdgeMapParams(fee_rate=0.05), fee_rate_fn=lambda _ts: 0.03)
    assert dated["fee_per_share"][0] == pytest.approx(0.03 * 0.25)


def test_half_spread_subtracts_from_edge():
    fills = _fills([{"price_yes": 0.4, "yes_outcome": 1}])
    base, _ = buyer_entries(fills, EdgeMapParams(fee_rate=0.0))
    spread, _ = buyer_entries(fills, EdgeMapParams(fee_rate=0.0, half_spread=0.005))
    assert base["edge_per_share"][0] - spread["edge_per_share"][0] == pytest.approx(0.005)


def test_timing_labels_at_boundaries():
    pre = {0.0: "pre:0-15", 900.0: "pre:15-60", 3600.0: "pre:60-360", 21600.0: "pre:360-1440", 86400.0: "pre:1440+"}
    fills = _fills([{"seconds_to_kickoff": s, "match_id": f"p{i}"} for i, s in enumerate(pre)])
    entries, _ = buyer_entries(fills, NO_FEE)
    got = dict(zip(entries["match_id"].to_list(), entries["timing"].to_list()))
    for i, label in enumerate(pre.values()):
        assert got[f"p{i}"] == label

    inplay = {0.0: "inplay:0-30", -1799.0: "inplay:0-30", -1800.0: "inplay:30-60", -3599.0: "inplay:30-60", -3600.0: "inplay:60+"}
    fills = _fills(
        [{"phase": "in_play", "seconds_to_kickoff": s, "match_id": f"i{i}"} for i, s in enumerate(inplay)]
    )
    entries, _ = buyer_entries(fills, NO_FEE)
    got = dict(zip(entries["match_id"].to_list(), entries["timing"].to_list()))
    for i, label in enumerate(inplay.values()):
        assert got[f"i{i}"] == label


def test_liquidity_bands_and_unknown():
    liq = {None: "liq:unknown", 999.9: "liq:<1k", 1000.0: "liq:1k-10k", 9999.0: "liq:1k-10k", 10000.0: "liq:10k+"}
    fills = _fills([{"trailing_usd_1h": v, "match_id": f"l{i}"} for i, v in enumerate(liq)])
    entries, _ = buyer_entries(fills, NO_FEE)
    got = dict(zip(entries["match_id"].to_list(), entries["liquidity_band"].to_list()))
    for i, label in enumerate(liq.values()):
        assert got[f"l{i}"] == label


def test_naive_ts_raises():
    fills = _fills([{}]).with_columns(pl.col("ts").dt.replace_time_zone(None))
    with pytest.raises(ValueError, match="naive"):
        buyer_entries(fills, NO_FEE)


def test_missing_column_raises_naming_it():
    fills = _fills([{}]).drop("league")
    with pytest.raises(ValueError, match="league"):
        buyer_entries(fills, NO_FEE)


def test_shares_and_fill_weights_differ_on_unequal_shares():
    fills = _fills(
        [
            {"price_yes": 0.5, "yes_outcome": 1, "shares": 10.0, "match_id": "a"},
            {"price_yes": 0.5, "yes_outcome": 0, "shares": 1.0, "match_id": "b"},
        ]
    )
    params_fill = EdgeMapParams(fee_rate=0.0, min_entries=1, min_matches=1)
    params_shares = EdgeMapParams(fee_rate=0.0, weight="shares", min_entries=1, min_matches=1)
    e_fill, _ = buyer_entries(fills, params_fill)
    e_shares, _ = buyer_entries(fills, params_shares)
    assert e_fill["weight"].to_list() == [1.0, 1.0]
    assert e_shares["weight"].to_list() == [10.0, 1.0]
    t_fill = bucket_table(e_fill, params_fill, ("price_band",)).row(0, named=True)
    t_shares = bucket_table(e_shares, params_shares, ("price_band",)).row(0, named=True)
    assert t_fill["edge_mean"] == pytest.approx((0.5 + -0.5) / 2)
    assert t_shares["edge_mean"] == pytest.approx((10 * 0.5 + 1 * -0.5) / 11)
    assert t_fill["edge_mean"] != pytest.approx(t_shares["edge_mean"])


# ----------------------------------------------------------- buckets & bootstrap


def _entries_from(recs: list[dict], params: EdgeMapParams) -> pl.DataFrame:
    entries, _ = buyer_entries(_fills(recs), params)
    return entries


def test_planted_positive_cell_significant_and_zero_cell_not():
    params = EdgeMapParams(fee_rate=0.0, min_entries=500, min_matches=30)
    recs = _planted("pos", 40, 15, price_yes=0.5, p_win=0.7, seed=1) + _planted(
        "zer", 40, 15, price_yes=0.2, p_win=0.2, seed=2
    )
    table = bucket_table(_entries_from(recs, params), params, ("price_band",)).sort("price_band")
    rows = {r["price_band"]: r for r in table.to_dicts()}
    pos, zer = rows["0.50-0.65"], rows["0.15-0.25"]
    assert pos["n_matches"] == 40 and pos["n_entries"] == 600
    assert pos["edge_mean"] == pytest.approx(0.2, abs=0.08)
    assert pos["p_value"] < 0.01
    assert pos["ci_lo"] > 0
    assert zer["p_value"] > 0.01
    assert zer["ci_lo"] < 0 < zer["ci_hi"]
    assert pos["eligible"] and zer["eligible"]


def test_ineligible_cells_and_null_interval_for_single_match():
    params = EdgeMapParams(fee_rate=0.0)  # defaults: min_entries 500, min_matches 30
    recs = _planted("s", 5, 10, price_yes=0.5, p_win=0.6, seed=3) + [{"match_id": "solo", "price_yes": 0.3}]
    table = bucket_table(_entries_from(recs, params), params, ("price_band",))
    rows = {r["price_band"]: r for r in table.to_dicts()}
    big = rows["0.50-0.65"]
    assert big["eligible"] is False  # 50 entries < 500 and 5 matches < 30
    assert big["p_value"] is not None and big["ci_lo"] is not None
    solo = rows["0.25-0.35"]
    assert solo["n_matches"] == 1
    assert solo["eligible"] is False
    assert solo["p_value"] is None and solo["ci_lo"] is None and solo["ci_hi"] is None


def test_eligibility_requires_both_thresholds():
    params = EdgeMapParams(fee_rate=0.0, min_entries=20, min_matches=30)
    recs = _planted("e", 10, 30, price_yes=0.5, p_win=0.5, seed=4)  # 300 entries, 10 matches
    row = bucket_table(_entries_from(recs, params), params, ("price_band",)).row(0, named=True)
    assert row["n_entries"] == 300 and row["n_matches"] == 10
    assert row["eligible"] is False
    params_ok = EdgeMapParams(fee_rate=0.0, min_entries=20, min_matches=10)
    row_ok = bucket_table(_entries_from(recs, params_ok), params_ok, ("price_band",)).row(0, named=True)
    assert row_ok["eligible"] is True


def test_bootstrap_reproducible_and_independent_of_row_order():
    params = EdgeMapParams(fee_rate=0.0, n_boot=500)
    entries = _entries_from(_planted("g", 40, 10, price_yes=0.5, p_win=0.55, seed=5), params)
    first = bucket_table(entries, params, ("price_band", "timing"))
    again = bucket_table(entries, params, ("price_band", "timing"))
    shuffled = bucket_table(entries.sample(fraction=1.0, shuffle=True, seed=9), params, ("price_band", "timing"))
    assert first.equals(again)
    assert first.equals(shuffled)
    other_seed = bucket_table(entries, EdgeMapParams(fee_rate=0.0, n_boot=500, seed=7), ("price_band", "timing"))
    assert not first.equals(other_seed)


def test_bucket_table_rejects_bad_dims_and_sorts_output():
    params = EdgeMapParams(fee_rate=0.0)
    entries = _entries_from(_planted("d", 3, 4, price_yes=0.5, p_win=0.5, seed=6), params)
    with pytest.raises(ValueError, match="unknown dimension"):
        bucket_table(entries, params, ("nope",))
    with pytest.raises(ValueError, match="at least one"):
        bucket_table(entries, params, ())
    out = bucket_table(entries, params, ("price_band", "timing"))
    assert out.columns[:2] == ["price_band", "timing"]
    assert out.sort(["price_band", "timing"]).equals(out)


def test_monthly_table_weighted_mean_and_count():
    params = EdgeMapParams(fee_rate=0.0)
    fills = _fills(
        [
            {"price_yes": 0.5, "yes_outcome": 1, "shares": 3.0, "match_id": "a"},
            {"price_yes": 0.5, "yes_outcome": 0, "shares": 1.0, "match_id": "b", "ts": BASE + timedelta(days=40)},
        ]
    )
    entries, _ = buyer_entries(fills, EdgeMapParams(fee_rate=0.0, weight="shares"))
    mt = monthly_table(entries, ("price_band",)).sort("month")
    assert mt["month"].to_list() == ["2025-03", "2025-04"]
    assert mt["n_entries"].to_list() == [1, 1]
    assert mt["edge_mean"].to_list() == pytest.approx([0.5, -0.5])


# ----------------------------------------------------------------- BH & stability


def test_bh_adjust_hand_vector():
    got = bh_adjust([0.01, 0.04, 0.03, 0.2], 0.1)
    assert [r for _, r in got] == [True, True, True, False]
    qs = [q for q, _ in got]
    assert qs == pytest.approx([0.04, 0.16 / 3, 0.16 / 3, 0.2])


def test_bh_adjust_nulls_pass_through():
    got = bh_adjust([None, 0.01, None, 0.2], 0.1)
    assert got[0] == (None, False)
    assert got[2] == (None, False)
    assert got[1][1] is True and got[1][0] == pytest.approx(0.02)
    assert got[3] == (pytest.approx(0.2), False)
    assert bh_adjust([None, None], 0.1) == [(None, False), (None, False)]


def test_mark_candidates_family_is_eligible_rows_only():
    params = EdgeMapParams(fdr_q=0.10)
    table = pl.DataFrame(
        {
            "price_band": ["a", "b", "c"],
            "p_value": [0.001, 0.0001, 0.5],
            "eligible": [True, False, True],
        }
    )
    out = mark_candidates(table, params).to_dicts()
    # family = {a: 0.001, c: 0.5}; m=2; a passes 1*0.1/2, c does not
    assert out[0]["bh_reject"] is True and out[0]["candidate_estimate"] is True
    assert out[1]["bh_reject"] is False and out[1]["candidate_estimate"] is False and out[1]["q_value"] is None
    assert out[2]["bh_reject"] is False and out[2]["candidate_estimate"] is False


def test_stability_share_and_flag():
    params = EdgeMapParams()  # stable_min_entries 50, stable_share 2/3
    monthly = pl.DataFrame(
        {
            "price_band": ["A", "A", "A", "A", "B", "B", "B", "B"],
            "month": ["2026-01", "2026-02", "2026-03", "2026-04", "2026-01", "2026-02", "2026-03", "2026-04"],
            "n_entries": [60, 60, 60, 10, 60, 60, 60, 10],
            "edge_mean": [0.1, 0.2, -0.1, 0.5, -0.1, -0.1, 0.1, 0.5],
        }
    )
    out = stability(monthly, ("price_band",), params).sort("price_band").to_dicts()
    a, b = out
    assert a["n_months_qualifying"] == 3  # the 10-entry month is excluded
    assert a["share_positive"] == pytest.approx(2 / 3)
    assert a["stable"] is True
    assert b["n_months_qualifying"] == 3
    assert b["share_positive"] == pytest.approx(1 / 3)
    assert b["stable"] is False


def test_stability_null_share_and_not_stable_when_no_qualifying_month():
    """docs-003: zero qualifying months is not available for share, and never stable."""
    monthly = pl.DataFrame(
        {"price_band": ["A"], "month": ["2026-01"], "n_entries": [3], "edge_mean": [0.2]}
    )
    row = stability(monthly, ("price_band",), EdgeMapParams()).row(0, named=True)
    assert row["n_months_qualifying"] == 0
    assert row["share_positive"] is None
    assert row["stable"] is False


def _stab_row(qualifying: list[float], params: EdgeMapParams | None = None) -> dict:
    """One cell ('A') whose qualifying months have the given edge means, plus one thin month."""
    months = [f"2026-{i + 1:02d}" for i in range(len(qualifying))]
    monthly = pl.DataFrame(
        {
            "price_band": ["A"] * len(qualifying),
            "month": months,
            "n_entries": [60] * len(qualifying),
            "edge_mean": qualifying,
        }
    )
    return stability(monthly, ("price_band",), params or EdgeMapParams()).row(0, named=True)


def test_stability_zero_qualifying_months_not_stable():
    monthly = pl.DataFrame(
        {"price_band": ["A", "A"], "month": ["2026-01", "2026-02"], "n_entries": [10, 49], "edge_mean": [0.3, 0.3]}
    )
    row = stability(monthly, ("price_band",), EdgeMapParams()).row(0, named=True)
    assert row["n_months_qualifying"] == 0
    assert row["share_positive"] is None
    assert row["stable"] is False


def test_stability_one_qualifying_positive_month_is_not_stable():
    row = _stab_row([0.25])
    assert row["n_months_qualifying"] == 1
    assert row["share_positive"] == pytest.approx(1.0)
    assert row["stable"] is False


def test_stability_two_qualifying_positive_months_is_not_stable():
    row = _stab_row([0.25, 0.10])
    assert row["n_months_qualifying"] == 2
    assert row["share_positive"] == pytest.approx(1.0)
    assert row["stable"] is False


def test_stability_three_qualifying_months_needs_share_threshold():
    assert _stab_row([0.25, 0.10, 0.05])["stable"] is True  # 3/3 positive
    assert _stab_row([0.25, 0.10, -0.05])["stable"] is True  # 2/3 >= 2/3
    assert _stab_row([0.25, -0.10, -0.05])["stable"] is False  # 1/3 < 2/3


def test_stable_min_months_is_a_registered_parameter():
    lowered = EdgeMapParams(stable_min_months=1)
    assert _stab_row([0.25], lowered)["stable"] is True
    with pytest.raises(ValueError, match="stable_min_months"):
        stability(
            pl.DataFrame({"price_band": ["A"], "month": ["2026-01"], "n_entries": [60], "edge_mean": [0.2]}),
            ("price_band",),
            EdgeMapParams(stable_min_months=0),
        )


# ----------------------------------------------------------------- params hash


def test_params_hash_stable_and_sensitive_to_every_field():
    base = EdgeMapParams()
    assert params_hash(base) == params_hash(EdgeMapParams())
    assert len(params_hash(base)) == 64
    changed = [
        EdgeMapParams(fee_rate=0.03),
        EdgeMapParams(fee_multiplier=2.0),
        EdgeMapParams(half_spread=0.005),
        EdgeMapParams(weight="shares"),
        EdgeMapParams(min_entries=499),
        EdgeMapParams(min_matches=29),
        EdgeMapParams(fdr_q=0.05),
        EdgeMapParams(n_boot=1999),
        EdgeMapParams(seed=1),
        EdgeMapParams(stable_share=0.5),
        EdgeMapParams(stable_min_entries=49),
        EdgeMapParams(stable_min_months=2),
        EdgeMapParams(grid=BucketGrid(price_edges=(0.05, 0.5, 0.95))),
        EdgeMapParams(grid=BucketGrid(inplay_minutes_edges=(0.0, 30.0, math.inf))),
    ]
    hashes = {params_hash(p) for p in changed}
    assert len(hashes) == len(changed)
    assert params_hash(base) not in hashes


# ----------------------------------------------------------------- F3 review fixes


def test_monthly_ci_columns_present_and_non_null_with_two_matches():
    """F3-005: monthly rows carry the per-month cluster bootstrap interval."""
    params = EdgeMapParams(fee_rate=0.0, n_boot=300)
    recs = _planted("mo", 4, 10, price_yes=0.5, p_win=0.6, seed=7)  # 4 matches, all in 2025-03
    recs.append({"match_id": "solo", "token_id": "solo-yes", "price_yes": 0.3, "ts": BASE + timedelta(days=40)})
    entries = _entries_from(recs, params)
    rows = monthly_table(entries, ("price_band",), params).to_dicts()
    march = next(r for r in rows if r["month"] == "2025-03")
    assert march["n_matches"] == 4
    assert march["ci_lo"] is not None and march["ci_hi"] is not None
    assert march["ci_lo"] <= march["ci_hi"]
    april = next(r for r in rows if r["month"] == "2025-04")
    assert april["n_matches"] == 1
    assert april["ci_lo"] is None and april["ci_hi"] is None  # one match: no interval, never 0
    assert "ci_lo" not in monthly_table(entries, ("price_band",)).columns  # params not given: no interval


def test_band_liquidity_edges_must_start_at_zero_and_end_at_inf():
    """F3-006: a liquidity grid that does not cover [0, inf) is refused, not mislabelled."""
    fills = _fills([{"trailing_usd_1h": 50000.0}])
    bounded = EdgeMapParams(grid=BucketGrid(liquidity_edges_usd=(0.0, 1000.0, 10000.0)), fee_rate=0.0)
    with pytest.raises(ValueError, match="liquidity_edges_usd"):
        buyer_entries(fills, bounded)
    not_zero = EdgeMapParams(grid=BucketGrid(liquidity_edges_usd=(1000.0, 10000.0, math.inf)), fee_rate=0.0)
    with pytest.raises(ValueError, match="liquidity_edges_usd"):
        buyer_entries(fills, not_zero)
    open_pre = EdgeMapParams(grid=BucketGrid(pre_minutes_edges=(0.0, 15.0, 60.0)), fee_rate=0.0)
    with pytest.raises(ValueError, match="pre_minutes_edges"):
        buyer_entries(fills, open_pre)
    entries, _ = buyer_entries(fills, EdgeMapParams(fee_rate=0.0))
    assert entries["liquidity_band"][0] == "liq:10k+"
