"""Monthly cumulative leaderboards on the synthetic wallet fixture.

The builder must agree with the established point-in-time ranking at every
month end.  These tests drive both paths on the same checked-in fill tape; no
network, sibling repository or real ``var/`` is touched.
"""

from __future__ import annotations

import json
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import polars as pl

from backend import config
from backend.data.factors import (
    MONTHLY_COHORT_PRESETS,
    RANKING_METRICS,
    build_monthly_leaderboards,
    compute_notional_shrunk_roi,
    extract_wallet_events,
    query_top_traders_monthly,
    rank_top_traders_as_of,
)


MONTH_END = "2025-03-31T23:59:59.999999Z"


def _build(**overrides):
    params = {
        "min_resolved_markets": 1,
        "min_notional_usd": 0.0,
        "top_k": 50,
        "write": True,
    }
    params.update(overrides)
    return build_monthly_leaderboards(**params)


def _compare_rows(expected, actual):
    assert [row["wallet"] for row in expected] == [row["wallet"] for row in actual]
    assert [row["rank"] for row in actual] == list(range(1, len(actual) + 1))
    for want, got in zip(expected, actual):
        assert got["metric"] == want["metric"]
        for field in (
            "metric_value",
            "shrunk_roi",
            "net_pnl_usd",
            "shrunk_clv",
            "resolved_markets_count",
            "total_notional_usd",
            "win_rate",
            "maker_share",
        ):
            if want[field] is None:
                assert got[field] is None, (field, want["wallet"])
            else:
                assert got[field] == pytest.approx(want[field], rel=1e-9, abs=1e-12)


def test_monthly_leaderboards_match_the_point_in_time_ranking(
    wallet_factor_fixture,
) -> None:
    _build()
    events = extract_wallet_events()
    payload = json.loads(Path(config.TRADER_MONTHLY_LEADERBOARDS_PATH).read_text())

    assert payload["data_version"].startswith("sha256:")
    assert payload["window_start_utc"].endswith("Z")
    assert payload["window_end_utc"].endswith("Z")
    assert len(payload["months"]) == 2
    assert payload["months"][0]["month"] == "2025-02"
    assert payload["months"][0]["leaderboards"] == {
        metric: [] for metric in RANKING_METRICS
    }
    month = payload["months"][1]
    assert month["month"] == "2025-03"
    assert month["as_of_utc"] == MONTH_END
    assert month["window_start_utc"] == payload["window_start_utc"]

    for metric in RANKING_METRICS:
        expected = rank_top_traders_as_of(
            MONTH_END,
            events,
            metric=metric,
            min_resolved_markets=1,
            min_notional_usd=0.0,
            top_k=50,
        )
        assert expected, metric
        _compare_rows(expected, month["leaderboards"][metric])


def test_query_projects_the_stored_artifact(wallet_factor_fixture) -> None:
    _build()
    for metric in RANKING_METRICS:
        result = query_top_traders_monthly(metric=metric)
        assert result["source"] == "stored"
        assert result["metric"] == metric
        assert result["top_k"] == 50
        assert result["min_resolved_markets"] == 1
        assert len(result["months"]) == 2
        period = result["months"][-1]
        assert period["month"] == "2025-03"
        assert period["as_of_utc"] == MONTH_END
        assert period["traders"]
        assert [row["rank"] for row in period["traders"]] == list(
            range(1, len(period["traders"]) + 1)
        )
        assert all(row["metric"] == metric for row in period["traders"])


def test_query_rebuilds_a_stale_artifact(wallet_factor_fixture) -> None:
    _build()
    path = Path(config.TRADER_MONTHLY_LEADERBOARDS_PATH)
    payload = json.loads(path.read_text())
    payload["data_version"] = "sha256:stale"
    path.write_text(json.dumps(payload))

    result = query_top_traders_monthly()
    assert result["source"] == "rebuilt"
    assert result["data_version"] != "sha256:stale"
    rebuilt = json.loads(path.read_text())
    assert rebuilt["data_version"] == result["data_version"]


def test_month_ends_cover_every_month_of_the_tape() -> None:
    from backend.data.factors.leaderboards import month_ends_between

    moments = month_ends_between(
        int(datetime(2024, 10, 8, tzinfo=timezone.utc).timestamp()),
        int(datetime(2026, 10, 4, tzinfo=timezone.utc).timestamp()),
    )
    assert len(moments) == 25
    assert moments[0].isoformat().startswith("2024-10-31T23:59:59.999999")
    assert moments[-1].isoformat().startswith("2026-10-31T23:59:59.999999")
    assert all(moment.day >= 28 for moment in moments)



# ---------------------------------------------------------------------------
# v2 notional-aware, cohort, timing and price-band fields
# ---------------------------------------------------------------------------


def _last_month(payload: dict) -> dict:
    return payload["months"][-1]


def _last_month_rows(payload: dict, metric: str = "shrunk_roi") -> list[dict]:
    return _last_month(payload)["leaderboards"][metric]


def _synthetic_row() -> dict:
    """A complete ``_period_row`` input, matching one fixture wallet-month."""
    last = int(datetime(2025, 3, 8, 17, 45, tzinfo=timezone.utc).timestamp())
    first = int(datetime(2025, 2, 28, 15, 0, tzinfo=timezone.utc).timestamp())
    return {
        "rank": 1,
        "wallet": "0xalpha",
        "c_n": 5,
        "f_fills": 7,
        "c_notional": 16800.0,
        "f_notional": 16800.0,
        "c_pnl": 8250.5,
        "raw_roi": 0.49,
        "population_mean_roi": 0.13,
        "shrunk_roi": 0.18,
        "raw_clv": 0.01,
        "shrunk_clv": 0.002,
        "f_clv_c": 5,
        "population_mean_clv": 0.0,
        "win_rate": 0.6,
        "maker_share": 0.42,
        "notional_shrunk_roi": 0.18,
        "f_resolved_notional": 16800.0,
        "f_pre_notional": 10000.0,
        "f_pre_pnl": 500.0,
        "f_inplay_notional": 6800.0,
        "f_inplay_pnl": -100.0,
        "f_no_buy_notional": 0.0,
        "f_mid_band_notional": 15000.0,
        "f_fills_month": 2,
        "f_first": first,
        "f_last": last,
    }


def test_builder_and_query_report_the_v2_schema(wallet_factor_fixture) -> None:
    payload = _build()
    assert payload["schema_version"] == 2
    assert payload["builder"] == "trader_monthly_leaderboards_v2"

    result = query_top_traders_monthly()
    assert result["schema_version"] == 2
    assert result["builder"] == "trader_monthly_leaderboards_v2"
    assert result["active_only"] is False
    assert result["cohort"] == "all"


def test_v2_fields_are_present_and_finite(wallet_factor_fixture) -> None:
    _build()
    rows = _last_month_rows(
        json.loads(Path(config.TRADER_MONTHLY_LEADERBOARDS_PATH).read_text())
    )
    assert rows
    float_fields = (
        "notional_shrunk_roi",
        "pre_kickoff_roi",
        "in_play_roi",
        "no_buy_notional_share",
        "mid_band_notional_share",
        "clv_coverage_ratio",
    )
    for row in rows:
        for field in float_fields:
            assert field in row, (field, row["wallet"])
            if row[field] is not None:
                assert math.isfinite(row[field]), (field, row["wallet"])
        assert isinstance(row["days_since_last_trade"], float)
        assert row["days_since_last_trade"] >= 0.0
        assert isinstance(row["active_within_31d"], bool)
        assert isinstance(row["active_in_month"], bool)
        assert isinstance(row["is_a2_scalable_sharp"], bool)
        assert isinstance(row["is_a3_whale_sharp"], bool)
        for field in (
            "no_buy_notional_share",
            "mid_band_notional_share",
            "clv_coverage_ratio",
        ):
            assert 0.0 <= row[field] <= 1.0, (field, row["wallet"])


def test_notional_shrunk_roi_stays_between_raw_and_population(
    wallet_factor_fixture,
) -> None:
    _build()
    rows = _last_month_rows(
        json.loads(Path(config.TRADER_MONTHLY_LEADERBOARDS_PATH).read_text())
    )
    for row in rows:
        low = min(row["raw_roi"], row["population_mean_roi"])
        high = max(row["raw_roi"], row["population_mean_roi"])
        assert low - 1e-12 <= row["notional_shrunk_roi"] <= high + 1e-12, row["wallet"]


def test_notional_shrunk_roi_equals_the_prior_for_empty_samples() -> None:
    prior = 0.123
    assert compute_notional_shrunk_roi(0.9, prior, 0, 1_000_000.0) == pytest.approx(
        prior
    )
    assert compute_notional_shrunk_roi(0.9, prior, 1000, 0.0) == pytest.approx(prior)
    assert compute_notional_shrunk_roi(0.9, prior, 0, 0.0) == pytest.approx(prior)


def test_timing_rois_are_populated_with_a_known_kickoff(wallet_factor_fixture) -> None:
    _build()
    rows = _last_month_rows(
        json.loads(Path(config.TRADER_MONTHLY_LEADERBOARDS_PATH).read_text())
    )
    for row in rows:
        assert row["pre_kickoff_roi"] is not None, row["wallet"]
        assert row["in_play_roi"] is not None, row["wallet"]


def test_notional_shares_match_hand_computed_fixture(wallet_factor_fixture) -> None:
    _build()
    rows = _last_month_rows(
        json.loads(Path(config.TRADER_MONTHLY_LEADERBOARDS_PATH).read_text())
    )
    bravo = next(row for row in rows if row["wallet"] == "0xbravo")
    # 0xbravo's two NO buys (1100 + 1600) of 16300 total; mid-band fills
    # (0.55, 0.58, 0.56, 0.37, 0.64, 0.33) sum to 13400 of the same 16300.
    assert bravo["no_buy_notional_share"] == pytest.approx(2700.0 / 16300.0)
    assert bravo["mid_band_notional_share"] == pytest.approx(13400.0 / 16300.0)


def test_active_in_month_tracks_the_month_bucket(wallet_factor_fixture) -> None:
    payload = _build()
    assert payload["months"][0]["leaderboards"] == {
        metric: [] for metric in RANKING_METRICS
    }
    rows = _last_month_rows(payload)
    assert rows
    # Every eligible wallet traded in March, the only month that has rows.
    assert all(row["active_in_month"] is True for row in rows)


def test_days_since_last_trade_matches_the_definition(wallet_factor_fixture) -> None:
    payload = _build()
    period = _last_month(payload)
    end = datetime.fromisoformat(period["as_of_utc"].replace("Z", "+00:00"))
    for row in _last_month_rows(payload):
        last = datetime.fromisoformat(row["last_trade_ts_utc"].replace("Z", "+00:00"))
        elapsed = max(0.0, (end - last).total_seconds() / 86_400.0)
        assert row["days_since_last_trade"] == pytest.approx(
            elapsed, rel=1e-9, abs=1e-9
        )
        assert row["active_within_31d"] == (elapsed <= 31.0)


def test_days_since_last_trade_grows_across_month_ends() -> None:
    from backend.data.factors.leaderboards import _period_row

    row = _synthetic_row()
    march_end = datetime(2025, 3, 31, 23, 59, 59, 999999, tzinfo=timezone.utc)
    april_end = datetime(2025, 4, 30, 23, 59, 59, 999999, tzinfo=timezone.utc)
    march = _period_row(row, "shrunk_roi", march_end)
    april = _period_row(row, "shrunk_roi", april_end)
    assert april["days_since_last_trade"] > march["days_since_last_trade"]
    assert march["active_within_31d"] is True
    assert april["active_within_31d"] is False

    empty = _period_row(
        {**row, "f_last": None},
        "shrunk_roi",
        datetime(2025, 3, 31, tzinfo=timezone.utc),
    )
    assert empty["days_since_last_trade"] is None
    assert empty["active_within_31d"] is False


def test_active_only_drops_stale_rows_and_keeps_true_ranks(
    wallet_factor_fixture,
) -> None:
    _build()
    path = Path(config.TRADER_MONTHLY_LEADERBOARDS_PATH)
    payload = json.loads(path.read_text())
    rows = payload["months"][-1]["leaderboards"]["shrunk_roi"]
    stale = next(row for row in rows if row["wallet"] == "0xcharlie")
    stale["active_within_31d"] = False
    path.write_text(json.dumps(payload))

    filtered = query_top_traders_monthly(active_only=True)
    kept = filtered["months"][-1]["traders"]
    assert "0xcharlie" not in [row["wallet"] for row in kept]
    assert filtered["active_only"] is True
    # Stored ranks survive filtering; they are not renumbered.
    assert [row["rank"] for row in kept] == [
        row["rank"] for row in rows if row["wallet"] != "0xcharlie"
    ]

    full = query_top_traders_monthly()
    assert "0xcharlie" in [row["wallet"] for row in full["months"][-1]["traders"]]


def test_cohort_presets_filter_and_all_is_a_no_op(wallet_factor_fixture) -> None:
    _build()
    baseline = query_top_traders_monthly()
    everything = query_top_traders_monthly(cohort="all")
    assert everything["cohort"] == "all"
    assert everything["months"] == baseline["months"]

    scalable = query_top_traders_monthly(cohort="a2_scalable_sharp")
    assert scalable["cohort"] == "a2_scalable_sharp"
    scalable_rows = scalable["months"][-1]["traders"]
    assert [row["wallet"] for row in scalable_rows] == ["0xalpha"]
    assert all(row["is_a2_scalable_sharp"] for row in scalable_rows)

    whale = query_top_traders_monthly(cohort="a3_whale_sharp")
    assert whale["cohort"] == "a3_whale_sharp"
    assert whale["months"][-1]["traders"] == []


def test_invalid_cohort_is_rejected_before_any_read(wallet_factor_fixture) -> None:
    with pytest.raises(ValueError, match="cohort must be one of"):
        query_top_traders_monthly(cohort="not_a_cohort")


def test_unknown_lifecycle_fills_are_excluded_from_both_timing_buckets(
    wallet_factor_fixture,
) -> None:
    """A fill without a ``match_lifecycle`` row must not become in-play.

    ``pre_kickoff`` is NULL when the kickoff is unknown.  Neither the
    pre-kickoff nor the in-play bucket may claim those fills, so their ROIs stay
    ``None`` instead of a fabricated in-play number (AGENTS.md §5).
    """
    lifecycle = pl.read_parquet(wallet_factor_fixture.lifecycle)
    kept = lifecycle.filter(pl.col("match_key") == "epl-ars-che-2025-03-01")
    assert kept.height == 1
    kept.write_parquet(wallet_factor_fixture.lifecycle)

    payload = _build()
    rows = _last_month_rows(payload)
    unknown = next(row for row in rows if row["wallet"] == "0xfoxtrot")
    # Every 0xfoxtrot fill in this month is on a condition without a kickoff.
    assert unknown["pre_kickoff_roi"] is None
    assert unknown["in_play_roi"] is None

    known = next(row for row in rows if row["wallet"] == "0xcharlie")
    assert known["pre_kickoff_roi"] is not None
    assert known["in_play_roi"] is not None


def test_filters_apply_before_the_top_k_slice(wallet_factor_fixture) -> None:
    """A stored period may hold more rows than ``top_k``; filter first, then slice."""
    _build()
    path = Path(config.TRADER_MONTHLY_LEADERBOARDS_PATH)
    payload = json.loads(path.read_text())
    board = payload["months"][-1]["leaderboards"]["shrunk_roi"]
    template = board[0]
    # 40 rows, only the last 15 active: a slice-then-filter would return 0.
    board = []
    for index in range(40):
        row = dict(template)
        row["wallet"] = f"0xstored{index:02d}"
        row["rank"] = index + 1
        row["active_within_31d"] = index >= 25
        row["is_a2_scalable_sharp"] = index % 2 == 0
        board.append(row)
    payload["months"][-1]["leaderboards"]["shrunk_roi"] = board
    path.write_text(json.dumps(payload))

    result = query_top_traders_monthly(top_k=10, active_only=True)
    rows = result["months"][-1]["traders"]
    assert len(rows) == 10
    assert [row["rank"] for row in rows] == list(range(26, 36))
    assert all(row["active_within_31d"] for row in rows)

    cohort_rows = query_top_traders_monthly(
        top_k=5, cohort="a2_scalable_sharp"
    )["months"][-1]["traders"]
    assert len(cohort_rows) == 5
    assert [row["rank"] for row in cohort_rows] == [1, 3, 5, 7, 9]
