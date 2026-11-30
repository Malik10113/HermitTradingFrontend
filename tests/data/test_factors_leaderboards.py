"""Monthly cumulative leaderboards on the synthetic wallet fixture.

The builder must agree with the established point-in-time ranking at every
month end.  These tests drive both paths on the same checked-in fill tape; no
network, sibling repository or real ``var/`` is touched.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from backend import config
from backend.data.factors import (
    RANKING_METRICS,
    build_monthly_leaderboards,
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

