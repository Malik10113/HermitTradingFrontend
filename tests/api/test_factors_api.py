"""HTTP contract tests for the top-trader factor endpoints.

Every test runs on the checked-in ``wallet_factor_fixture``: the fill tape,
results, lifecycle and settlement are written into ``tmp_path`` and every
configuration path is monkeypatched, so nothing reads the sibling repository,
the network or the real ``var/``.  The artifact build is part of the fixture
setup, not a mock: the routes read the same stored fit the CLI writes.
"""

from __future__ import annotations

from datetime import datetime, timezone

import polars as pl
import pytest
from fastapi.testclient import TestClient

from backend import config
from backend.data.factors import CORE_18_FACTORS, build_factor_artifacts
from backend.main import app
from tests.data.conftest import (  # noqa: F401 - pytest fixtures
    WALLET_FACTOR_BUILD_PARAMS,
    _FACTOR_FILES,
    materialize_factor_artifacts,
    materialize_monthly_leaderboards,
    reuse_or_build,
    wallet_factor_artifacts,
    wallet_factor_fixture,
)

# The synthetic wallets are too small to clear the production sample floors,
# so the tests pass the same relaxed floors the store tests use.  The floors
# are part of the documented query surface, not a test-only bypass.
RELAXED = {"min_resolved_markets": 0, "min_notional_usd": 0}


@pytest.fixture(scope="session")
def factor_artifacts(wallet_factor_artifacts):
    """The factor artifacts built once for the session, shared read-only.

    Nothing here rebuilds per test: ``client`` copies the stored artifacts into
    the test's private ``var/``, which is what the routes read.
    """
    return wallet_factor_artifacts


@pytest.fixture()
def client(factor_artifacts, wallet_factor_fixture, tmp_path, monkeypatch):
    from backend.jobs import state

    materialize_factor_artifacts(factor_artifacts.factor)
    materialize_monthly_leaderboards(factor_artifacts.leaderboards_path)
    # The app lifespan initialises SQLite; keep it off the real state file.
    monkeypatch.setattr(state, "APP_DB", tmp_path / "app.db")
    with TestClient(app) as test_client:
        yield test_client


#: The 2025-03-01 fixture condition whose observed end is postponed below.  Of
#: the two conditions dated 2025-03-01 (both floored to 2025-03-02T00:00Z) it is
#: the only one that carries ``0xfoxtrot``, so postponing its resolution is what
#: makes a cutoff between 2025-03-02T00:00Z and 2025-03-03T00:00Z see a proper
#: subset of the roster.
POSTPONED_MATCH_KEY = "bun-bay-bvb-2025-03-01"


@pytest.fixture()
def postponed_client(wallet_factor_fixture, tmp_path, monkeypatch):
    """Client over artifacts whose bun-home outcome resolves on 2025-03-04.

    Under the floored resolution rule every 2025-03-01 condition resolves at
    ``event_date + 1 day`` (``2025-03-02T00:00Z``), and the two of them jointly
    carry all six fixture wallets, so no single ``as_of`` can show only part of
    the roster.  The lifecycle is a shared session input, so the observed end of
    one condition is postponed in a private copy before the artifacts are
    built, exactly as a rescheduled match would move its own end later.
    """
    from backend.jobs import state

    lifecycle = tmp_path / "postponed_match_lifecycle.parquet"
    frame = pl.read_parquet(wallet_factor_fixture.lifecycle).with_columns(
        pl.when(pl.col("match_key") == POSTPONED_MATCH_KEY)
        .then(pl.lit(datetime(2025, 3, 4, tzinfo=timezone.utc)))
        .otherwise(pl.col("actual_end_utc"))
        .alias("actual_end_utc")
    )
    frame.write_parquet(lifecycle)
    monkeypatch.setattr(config, "LIFECYCLE_PATH", lifecycle)
    reuse_or_build(
        "factor",
        build_factor_artifacts,
        dict(WALLET_FACTOR_BUILD_PARAMS),
        _FACTOR_FILES,
    )
    monkeypatch.setattr(state, "APP_DB", tmp_path / "app.db")
    with TestClient(app) as test_client:
        yield test_client


def _traders(client: TestClient, **params) -> list[dict]:
    response = client.get("/api/factors/top-traders", params={**RELAXED, **params})
    assert response.status_code == 200, response.text
    return response.json()["traders"]


def test_top_traders_returns_the_ranked_wire_shape(client) -> None:
    response = client.get("/api/factors/top-traders", params=RELAXED)
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["data_version"].startswith("sha256:")
    assert body["as_of_utc"].endswith("Z")
    assert body["metric"] == "shrunk_roi"
    assert len(body["factor_definitions"]) == len(CORE_18_FACTORS) == 18
    assert {row["id"] for row in body["factor_definitions"]} == set(CORE_18_FACTORS)
    assert body["traders"]

    for metric in ("shrunk_roi", "net_pnl_usd", "shrunk_clv"):
        rows = _traders(client, metric=metric)
        assert rows, metric
        assert [row["rank"] for row in rows] == list(range(1, len(rows) + 1))
        assert [row["metric"] for row in rows] == [metric] * len(rows)
        for row in rows:
            assert set(row["factors"]) == set(CORE_18_FACTORS)
            assert set(row["factor_z_scores"]) == set(CORE_18_FACTORS)
        # Nulls (a wallet with no CLV sample) sort last; the rest descend.
        values = [row["metric_value"] for row in rows]
        present = [value for value in values if value is not None]
        assert present == sorted(present, reverse=True), metric
        assert values[: len(present)] == present, metric


def test_top_traders_is_point_in_time(postponed_client) -> None:
    client = postponed_client
    full = _traders(client)
    assert {row["wallet"] for row in full}

    before_all = client.get(
        "/api/factors/top-traders",
        params={**RELAXED, "as_of": "2024-01-01T00:00:00Z"},
    )
    assert before_all.status_code == 200, before_all.text
    assert before_all.json()["as_of_utc"] == "2024-01-01T00:00:00Z"
    assert before_all.json()["traders"] == []

    # 2025-03-02T12:00Z resolves the epl-home condition only: bun-home (the
    # postponed 0xfoxtrot carrier) resolves 2025-03-04T00:00Z and every
    # 2025-03-02 or later condition resolves no earlier than 2025-03-03T00:00Z.
    cutoff = "2025-03-02T12:00:00Z"
    middle = _traders(client, as_of=cutoff)
    assert middle
    assert {row["wallet"] for row in middle} < {row["wallet"] for row in full}
    for row in middle:
        assert row["last_trade_ts_utc"] is not None
        assert row["last_trade_ts_utc"] <= cutoff, row["wallet"]


def test_top_traders_rejects_bad_parameters(client) -> None:
    bad_metric = client.get(
        "/api/factors/top-traders", params={**RELAXED, "metric": "sharpe"}
    )
    assert bad_metric.status_code == 422
    body = bad_metric.json()
    assert body["code"] == "invalid_parameter"
    assert body["message"]
    assert body["details"]["field"] == "metric"
    assert body["details"]["allowed"] == ["shrunk_roi", "net_pnl_usd", "shrunk_clv"]

    bad_as_of = client.get(
        "/api/factors/top-traders", params={**RELAXED, "as_of": "not-a-timestamp"}
    )
    assert bad_as_of.status_code == 422
    assert bad_as_of.json()["code"] == "invalid_parameter"
    assert bad_as_of.json()["message"]

    no_roles = client.get(
        "/api/factors/top-traders",
        params={**RELAXED, "include_maker": "false", "include_taker": "false"},
    )
    assert no_roles.status_code == 422
    assert no_roles.json()["code"] == "invalid_parameter"

    out_of_range = client.get(
        "/api/factors/top-traders", params={**RELAXED, "top_k": 0}
    )
    assert out_of_range.status_code == 422


def test_trader_profile_exposes_factors_leagues_and_markets(client) -> None:
    response = client.get("/api/factors/traders/0xalpha")
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["wallet"] == "0xalpha"
    assert body["summary"]["wallet"] == "0xalpha"
    assert body["summary"]["predicted_alpha"] is not None
    assert body["summary"]["factor_completeness"] is not None
    leaderboard = _traders(client)
    ranked = next(row for row in leaderboard if row["wallet"] == "0xalpha")
    for row in body["factor_breakdown"]:
        assert (
            row["z_score"] == ranked["factor_z_scores"][row["factor_id"]]
        ), row["factor_id"]
    assert body["as_of_utc"].endswith("Z")
    assert body["data_version"].startswith("sha256:")
    assert len(body["factor_breakdown"]) == len(CORE_18_FACTORS)
    assert {row["factor_id"] for row in body["factor_breakdown"]} == set(
        CORE_18_FACTORS
    )
    for row in body["factor_breakdown"]:
        assert row["unit"]
        assert isinstance(row["higher_is_better"], bool)
    assert body["league_breakdown"]
    assert body["recent_markets"]
    for row in body["recent_markets"]:
        assert row["condition_id"]
        assert row["instrument_id"].endswith(".POLYMARKET")
        assert row["token_symbol"] in {"YES", "NO"}


def test_trader_profile_unknown_wallet_is_a_typed_404(client) -> None:
    response = client.get("/api/factors/traders/0xnot-a-wallet")
    assert response.status_code == 404
    body = response.json()
    assert body["code"] == "trader_not_found"
    assert "0xnot-a-wallet" in body["message"]
    assert body["details"] == {"wallet": "0xnot-a-wallet", "as_of": None}


def test_factor_model_reports_fit_metrics_and_fixed_effects(client) -> None:
    response = client.get("/api/factors/model")
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["data_version"].startswith("sha256:")
    assert body["target"] == "composite"
    assert body["estimator"] in {"ridge", "elastic_net"}
    assert body["train_metrics"] is not None
    assert body["holdout_metrics"] is not None
    assert len(body["coefficients"]) == len(CORE_18_FACTORS)
    assert {
        row.get("factor_id") for row in body["coefficients"]
    } == set(CORE_18_FACTORS)
    assert body["train_window"]["start_utc"].endswith("Z")
    assert body["train_window"]["end_utc"].endswith("Z")
    assert body["holdout_window"]["start_utc"].endswith("Z")
    assert body["holdout_window"]["end_utc"].endswith("Z")
    assert body["train_window"]["end_utc"] <= body["holdout_window"]["end_utc"]
    assert isinstance(body["fixed_effects"], dict)
    assert body["fixed_effects"]
    assert all(":" in key for key in body["fixed_effects"])
    assert all(isinstance(value, float) for value in body["fixed_effects"].values())


def test_factor_model_rejects_an_unknown_target(client) -> None:
    response = client.get("/api/factors/model", params={"target": "sharpe"})
    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "invalid_parameter"
    assert body["details"]["field"] == "target"
    assert body["details"]["allowed"] == [
        "composite",
        "net_return",
        "clv",
        "markout_6h",
    ]

    bad_as_of = client.get("/api/factors/model", params={"as_of": "yesterday"})
    assert bad_as_of.status_code == 422
    assert bad_as_of.json()["code"] == "invalid_parameter"


def test_consensus_returns_rows_and_filters_by_league_and_condition(client) -> None:
    response = client.get("/api/factors/consensus")
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["data_version"].startswith("sha256:")
    assert body["as_of_utc"].endswith("Z")
    assert body["markets"]
    conditions = [row["condition_id"] for row in body["markets"]]
    assert len(conditions) == len(set(conditions))
    for row in body["markets"]:
        assert row["league"] in {"epl", "lal", "bun", "fl1"}
        assert 0.0 <= row["raw_crowd_prob"] <= 1.0
        assert row["instrument_id"].endswith(".POLYMARKET")

    by_league = client.get("/api/factors/consensus", params={"league": "epl"})
    assert by_league.status_code == 200
    assert {row["league"] for row in by_league.json()["markets"]} == {"epl"}

    condition = conditions[0]
    one = client.get(
        "/api/factors/consensus", params={"condition_id": condition}
    )
    assert one.status_code == 200
    assert [row["condition_id"] for row in one.json()["markets"]] == [condition]


def test_monthly_leaderboards_cover_every_month_and_project_the_metric(client) -> None:
    response = client.get(
        "/api/factors/top-traders/monthly",
        params={**RELAXED, "metric": "shrunk_roi"},
    )
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["data_version"].startswith("sha256:")
    assert body["metric"] == "shrunk_roi"
    assert body["top_k"] == 50
    assert body["source"] in {"stored", "rebuilt"}
    assert body["window_start_utc"].endswith("Z")
    assert body["window_end_utc"].endswith("Z")
    assert [period["month"] for period in body["months"]] == ["2025-02", "2025-03"]
    assert body["months"][0]["traders"] == []
    march = body["months"][-1]
    assert march["as_of_utc"] == "2025-03-31T23:59:59.999999Z"
    assert march["window_start_utc"] == body["window_start_utc"]
    assert march["traders"]
    assert [row["rank"] for row in march["traders"]] == list(
        range(1, len(march["traders"]) + 1)
    )
    assert all(row["metric"] == "shrunk_roi" for row in march["traders"])

    by_pnl = client.get(
        "/api/factors/top-traders/monthly",
        params={**RELAXED, "metric": "net_pnl_usd"},
    )
    assert by_pnl.status_code == 200
    assert all(
        row["metric"] == "net_pnl_usd" for row in by_pnl.json()["months"][-1]["traders"]
    )


def test_monthly_leaderboards_reject_bad_parameters(client) -> None:
    bad_metric = client.get(
        "/api/factors/top-traders/monthly", params={"metric": "sharpe"}
    )
    assert bad_metric.status_code == 422
    assert bad_metric.json()["code"] == "invalid_parameter"
    assert bad_metric.json()["details"]["field"] == "metric"

    too_many = client.get(
        "/api/factors/top-traders/monthly", params={"top_k": 99}
    )
    assert too_many.status_code == 422


# The v2 leaderboard rows carry the notional and lifecycle inputs behind the
# cohort split; the API must pass every one through unchanged.
V2_MONTHLY_ROW_FIELDS = (
    "notional_shrunk_roi",
    "total_notional_usd",
    "all_notional_usd",
    "days_since_last_trade",
    "active_within_31d",
    "active_in_month",
    "pre_kickoff_roi",
    "in_play_roi",
    "no_buy_notional_share",
    "mid_band_notional_share",
    "clv_coverage_ratio",
    "is_a2_scalable_sharp",
    "is_a3_whale_sharp",
    "first_trade_ts_utc",
    "last_trade_ts_utc",
)


def _monthly(client: TestClient, **params) -> dict:
    response = client.get(
        "/api/factors/top-traders/monthly", params={**RELAXED, **params}
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_monthly_leaderboards_default_to_the_unfiltered_board(client) -> None:
    body = _monthly(client)

    assert body["active_only"] is False
    assert body["cohort"] == "all"


def test_monthly_leaderboards_expose_v2_notional_and_cohort_row_fields(client) -> None:
    body = _monthly(client)
    traders = body["months"][-1]["traders"]
    assert traders

    for row in traders:
        assert set(V2_MONTHLY_ROW_FIELDS) <= set(row)
        assert isinstance(row["active_within_31d"], bool)
        assert isinstance(row["active_in_month"], bool)
        assert isinstance(row["is_a2_scalable_sharp"], bool)
        assert isinstance(row["is_a3_whale_sharp"], bool)
        assert isinstance(row["total_notional_usd"], (int, float))
        assert isinstance(row["all_notional_usd"], (int, float))
        assert 0.0 <= row["no_buy_notional_share"] <= 1.0
        assert 0.0 <= row["mid_band_notional_share"] <= 1.0
        assert 0.0 <= row["clv_coverage_ratio"] <= 1.0
        if row["first_trade_ts_utc"] is not None:
            assert row["first_trade_ts_utc"].endswith("Z")


def test_monthly_leaderboards_active_only_filters_every_month(client) -> None:
    baseline = _monthly(client)
    filtered = _monthly(client, active_only="true")

    assert filtered["active_only"] is True
    assert filtered["cohort"] == "all"
    for month, base_month in zip(
        filtered["months"], baseline["months"], strict=True
    ):
        assert month["month"] == base_month["month"]
        assert month["traders"] == [
            row for row in base_month["traders"] if row["active_within_31d"]
        ]
        assert all(row["active_within_31d"] is True for row in month["traders"])


@pytest.mark.parametrize(
    ("cohort", "flag"),
    [
        ("a2_scalable_sharp", "is_a2_scalable_sharp"),
        ("a3_whale_sharp", "is_a3_whale_sharp"),
    ],
)
def test_monthly_leaderboards_cohort_filters_every_month(
    client, cohort: str, flag: str
) -> None:
    baseline = _monthly(client)
    filtered = _monthly(client, cohort=cohort)

    assert filtered["cohort"] == cohort
    assert filtered["active_only"] is False
    for month, base_month in zip(
        filtered["months"], baseline["months"], strict=True
    ):
        assert month["traders"] == [
            row for row in base_month["traders"] if row[flag]
        ]
        assert all(row[flag] is True for row in month["traders"])


def test_monthly_leaderboards_forward_filters_to_the_query(client, monkeypatch) -> None:
    import backend.data.factors as factors

    calls: list[dict] = []
    original = factors.query_top_traders_monthly

    def spy(*args, **kwargs):
        calls.append(kwargs)
        return original(*args, **kwargs)

    monkeypatch.setattr(factors, "query_top_traders_monthly", spy)

    body = _monthly(client, active_only="true", cohort="a2_scalable_sharp")

    assert body["active_only"] is True
    assert body["cohort"] == "a2_scalable_sharp"
    assert calls
    assert calls[-1]["active_only"] is True
    assert calls[-1]["cohort"] == "a2_scalable_sharp"


def test_monthly_leaderboards_reject_unknown_cohort(client) -> None:
    response = client.get(
        "/api/factors/top-traders/monthly", params={"cohort": "nonsense"}
    )
    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "invalid_parameter"
    assert body["details"]["field"] == "cohort"
    assert body["details"]["allowed"] == [
        "all",
        "a2_scalable_sharp",
        "a3_whale_sharp",
    ]
    for preset in body["details"]["allowed"]:
        assert preset in body["message"]
