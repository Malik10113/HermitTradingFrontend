"""Monthly cumulative leaderboards on the synthetic wallet fixture.

The builder must agree with the established point-in-time ranking at every
month end.  These tests drive both paths on the same checked-in fill tape; no
network, sibling repository or real ``var/`` is touched.
"""

from __future__ import annotations

import json
import math
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import polars as pl
import pyarrow.parquet as pq
from polars.testing import assert_frame_equal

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
from backend.data.factors import leaderboards as leaderboards_module
from backend.data.factors.tape import extract_wallet_events_to_parquet
from backend.data.sources import MissingDatasetError
from backend.data.versions import factor_data_version
from tests.data.conftest import (
    WALLET_LEADERBOARD_BUILD_PARAMS,
    _LEADERBOARD_FILES,
    _SESSION_BUILD_KEYS,
    _build_key,
    reuse_or_build,
)

from tests.data import factor_contracts as contracts


MONTH_END = "2025-03-31T23:59:59.999999Z"

#: The unpatched frame-path builder; a test that wraps it is asserting the
#: frame path ran, so ``_build`` must not answer from the memo.
_COMPACT_EVENTS = leaderboards_module._compact_events


def _build(**overrides):
    params = dict(WALLET_LEADERBOARD_BUILD_PARAMS)
    params.update(overrides)
    if leaderboards_module._compact_events is not _COMPACT_EVENTS:
        # A wrapped ``_compact_events`` means the test inspects the path taken:
        # run the real build instead of serving the stored payload.
        return build_monthly_leaderboards(**params)
    return reuse_or_build(
        "leaderboards", build_monthly_leaderboards, params, _LEADERBOARD_FILES
    )


def _materialise_event_cache() -> Path:
    """Write the canonical wallet-event cache and its freshness sidecar."""
    path = Path(config.TRADER_TAPE_EVENTS_PATH)
    extract_wallet_events_to_parquet(
        path,
        tape_path=config.FOOTBALL_TAPE,
        lifecycle_path=config.LIFECYCLE_PATH,
        settlement_path=config.SETTLEMENT_PATH,
        markets_path=config.MARKETS,
        results_path=config.POLYMARKET_MARKETS,
    )
    rows = pq.ParquetFile(path).metadata.num_rows
    path.with_suffix(".meta.json").write_text(
        json.dumps({"data_version": factor_data_version(), "row_count": rows})
    )
    return path


def _spy_compact_events(monkeypatch) -> list[int]:
    """Wrap ``_compact_events`` so a test can assert the frame path ran."""
    calls: list[int] = []
    original = leaderboards_module._compact_events

    def spy(**kwargs):
        calls.append(1)
        return original(**kwargs)

    monkeypatch.setattr(leaderboards_module, "_compact_events", spy)
    return calls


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


def test_default_build_is_served_from_the_session_memo(
    wallet_factor_fixture, tmp_path, monkeypatch
) -> None:
    """A default per-test build must reuse the session's one real build.

    The session fixture already built these inputs, so a default ``_build()``
    has to compute the same memo key and materialise the stored payload without
    invoking the builder.  The version gate must still bite: pointing the
    lifecycle at a private copy with different content changes the data version,
    so that build misses the memo and runs the builder exactly once.
    """
    params = dict(WALLET_LEADERBOARD_BUILD_PARAMS)
    key = _build_key("leaderboards", params)
    assert key == _SESSION_BUILD_KEYS["leaderboards"]

    invocations: list[int] = []
    original = build_monthly_leaderboards

    def spy(**kwargs):
        invocations.append(1)
        return original(**kwargs)

    monkeypatch.setattr(
        "tests.data.test_factors_leaderboards.build_monthly_leaderboards", spy
    )
    _build()
    assert invocations == [], "the session build was not reused"

    lifecycle = pl.read_parquet(wallet_factor_fixture.lifecycle).filter(
        pl.col("match_key") == "epl-ars-che-2025-03-01"
    )
    private = tmp_path / "private_match_lifecycle.parquet"
    lifecycle.write_parquet(private)
    monkeypatch.setattr(config, "LIFECYCLE_PATH", private)
    assert _build_key("leaderboards", params) != key

    _build()
    assert invocations == [1], "a rewritten input must rebuild"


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


def test_a_stored_v2_artifact_is_rebuilt_by_the_version_gate(
    wallet_factor_fixture,
) -> None:
    """The pre-bump artifact must never be served as current."""
    _build()
    path = Path(config.TRADER_MONTHLY_LEADERBOARDS_PATH)
    payload = json.loads(path.read_text())
    payload["schema_version"] = 2
    path.write_text(json.dumps(payload))

    result = query_top_traders_monthly()
    assert result["source"] == "rebuilt"
    assert result["schema_version"] == 3
    assert json.loads(path.read_text())["schema_version"] == 3


def test_the_markets_fingerprint_is_recorded_and_stable(
    wallet_factor_fixture,
) -> None:
    payload = _build()
    markets = Path(config.MARKETS)
    stat = markets.stat()
    assert payload["markets_path"] == leaderboards_module._markets_inputs()[
        "markets_path"
    ]
    assert payload["markets_fingerprint"] == [
        payload["markets_path"],
        stat.st_size,
        stat.st_mtime_ns,
        pq.ParquetFile(markets).metadata.num_rows,
    ]

    # An unchanged markets file must not churn the fingerprint, so the second
    # read is served from disk rather than rebuilt.
    again = _build()
    assert again["markets_fingerprint"] == payload["markets_fingerprint"]
    assert query_top_traders_monthly()["source"] == "stored"


def test_a_changed_markets_input_rebuilds_the_artifact(
    wallet_factor_fixture, tmp_path, monkeypatch
) -> None:
    payload = _build()
    assert query_top_traders_monthly()["source"] == "stored"

    # The markets table is a shared session input: edit a private copy and point
    # the configuration at it instead of moving the shared file's mtime.
    edited = tmp_path / "markets_reordered.parquet"
    pl.read_parquet(wallet_factor_fixture.markets).write_parquet(edited)
    monkeypatch.setattr(config, "MARKETS", edited)

    assert (
        leaderboards_module._markets_inputs()["markets_fingerprint"]
        != payload["markets_fingerprint"]
    )
    result = query_top_traders_monthly()
    assert result["source"] == "rebuilt"
    stored = json.loads(Path(config.TRADER_MONTHLY_LEADERBOARDS_PATH).read_text())
    assert (
        stored["markets_fingerprint"]
        == leaderboards_module._markets_inputs()["markets_fingerprint"]
    )


def test_the_explicit_markets_path_is_honoured_and_projected(
    wallet_factor_fixture, monkeypatch, tmp_path
) -> None:
    """Only ``condition_id``/``end_date`` are read, and from the named file."""
    expected = _build()
    cache = _materialise_event_cache()
    assert cache.exists()

    projected = tmp_path / "markets_projection.parquet"
    pl.read_parquet(wallet_factor_fixture.markets).select(
        "condition_id", "end_date"
    ).write_parquet(projected)

    calls = _spy_compact_events(monkeypatch)
    # A named markets file is not the cache's markets file, so the cache path
    # must stand down rather than reuse rows derived from the other table.
    assert (
        leaderboards_module._event_cache_path(
            tape_path=None,
            lifecycle_path=None,
            settlement_path=None,
            results_path=None,
            markets_path=projected,
        )
        is None
    )
    payload = _build(markets_path=projected)
    assert calls
    assert payload["months"] == expected["months"]
    assert payload["markets_path"] != expected["markets_path"]
    assert payload["markets_fingerprint"][:2] == [
        payload["markets_path"],
        projected.stat().st_size,
    ]


def _resolved_ts_for(markets_path, condition_id: str) -> list[int]:
    """The ``resolved_ts`` values ``_compact_events`` derives for a condition."""
    events, _first_ts, _last_ts = leaderboards_module._compact_events(
        markets_path=markets_path
    )
    return (
        events.filter(pl.col("condition_id") == condition_id)
        .get_column("resolved_ts")
        .unique()
        .sort()
        .to_list()
    )


def test_two_named_markets_files_resolve_the_same_condition_differently(
    wallet_factor_fixture, tmp_path
) -> None:
    """The named markets file, not any default, must drive ``resolved_ts``.

    The same conditions are written twice and one condition's ``end_date`` is
    pushed past the last month end.  A build that ignored the named file (or
    silently fell back to ``event_date + 1 day``) would yield identical
    resolution instants and identical rankings.
    """
    named = Path(wallet_factor_fixture.markets)
    frame = pl.read_parquet(named)
    shifted_frame = frame.with_columns(
        pl.when(pl.col("condition_id") == contracts.LEADERBOARD_CONDITION_ID)
        .then(pl.lit(contracts.shifted_markets_end(), dtype=frame.schema["end_date"]))
        .otherwise(pl.col("end_date"))
        .alias("end_date")
    )
    shifted = tmp_path / "markets_shifted_end_date.parquet"
    shifted_frame.write_parquet(shifted)

    assert _resolved_ts_for(
        named, contracts.LEADERBOARD_CONDITION_ID
    ) == [contracts.EVENT_DATE_FLOOR_TS]
    assert _resolved_ts_for(
        shifted, contracts.LEADERBOARD_CONDITION_ID
    ) == [contracts.LEADERBOARD_SHIFTED_END_TS]

    baseline = _build(markets_path=named, write=False)
    after = _build(markets_path=shifted, write=False)
    assert after["markets_path"] == str(shifted)
    assert baseline["months"][-1]["month"] == "2025-03"
    assert (
        baseline["months"][-1]["leaderboards"]
        != after["months"][-1]["leaderboards"]
    )


def test_a_missing_markets_file_fails_loudly(wallet_factor_fixture, tmp_path) -> None:
    """An absent markets table named by the caller is an error, not a silence."""
    absent = tmp_path / "absent_markets.parquet"
    with pytest.raises(MissingDatasetError) as excinfo:
        _build(markets_path=absent, write=False)
    message = str(excinfo.value)
    assert "polymarket_markets" in message
    assert str(absent) in message
    assert "docs/DATA_REGISTER.md" in message


def test_a_markets_file_without_end_date_fails_loudly(tmp_path) -> None:
    """A table missing ``end_date`` cannot derive ``resolved_ts``; say so."""
    malformed = tmp_path / "markets_without_end_date.parquet"
    pl.DataFrame({"condition_id": ["cond-epl-home"]}).write_parquet(malformed)
    with pytest.raises(MissingDatasetError) as excinfo:
        leaderboards_module._markets_frame(malformed)
    message = str(excinfo.value)
    assert "polymarket_markets" in message
    assert "end_date" in message
    assert str(malformed) in message


def test_a_markets_frame_without_the_resolution_columns_fails_loudly() -> None:
    """The in-memory path fails the same way as a malformed file."""
    with pytest.raises(MissingDatasetError) as excinfo:
        leaderboards_module._markets_frame(
            pl.DataFrame({"condition_id": ["cond-epl-home"]})
        )
    assert "end_date" in str(excinfo.value)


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
    assert payload["schema_version"] == leaderboards_module.ARTIFACT_SCHEMA_VERSION == 3
    assert payload["builder"] == "trader_monthly_leaderboards_v2"

    result = query_top_traders_monthly()
    assert result["schema_version"] == 3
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
    wallet_factor_fixture, tmp_path, monkeypatch
) -> None:
    """A fill without a ``match_lifecycle`` row must not become in-play.

    ``pre_kickoff`` is NULL when the kickoff is unknown.  Neither the
    pre-kickoff nor the in-play bucket may claim those fills, so their ROIs stay
    ``None`` instead of a fabricated in-play number (AGENTS.md §5).

    The lifecycle is a shared session input, so the projection is written to a
    private copy and the configuration is pointed at it.
    """
    lifecycle = pl.read_parquet(wallet_factor_fixture.lifecycle)
    kept = lifecycle.filter(pl.col("match_key") == "epl-ars-che-2025-03-01")
    assert kept.height == 1
    projected = tmp_path / "kickoff_only_match_lifecycle.parquet"
    kept.write_parquet(projected)
    monkeypatch.setattr(config, "LIFECYCLE_PATH", projected)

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


# ---------------------------------------------------------------------------
# Canonical event-cache fast path (DuckDB) vs the Polars frame path
# ---------------------------------------------------------------------------


def test_monthly_leaderboards_read_the_event_cache_in_duckdb(
    wallet_factor_fixture, monkeypatch
) -> None:
    """The current cache is streamed in DuckDB; the Polars explosion never runs."""
    frame_payload = _build()
    cache = _materialise_event_cache()
    assert (
        leaderboards_module._event_cache_path(
            tape_path=None,
            lifecycle_path=None,
            settlement_path=None,
            results_path=None,
        )
        == cache
    )

    def _forbid_compact_events(**kwargs):
        raise AssertionError(
            "_compact_events must not run when a current event cache exists"
        )

    monkeypatch.setattr(
        leaderboards_module, "_compact_events", _forbid_compact_events
    )
    payload = _build()
    assert payload["months"] == frame_payload["months"]

    events = extract_wallet_events()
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
        _compare_rows(expected, payload["months"][1]["leaderboards"][metric])


def test_cache_and_frame_aggregates_are_identical(
    wallet_factor_fixture, tmp_path
) -> None:
    cache = _materialise_event_cache()
    frame, _first, _last = leaderboards_module._compact_events()
    frame_conditions, frame_fills = leaderboards_module._aggregate(
        frame, cache_dir=tmp_path / "frame"
    )
    cache_conditions, cache_fills = leaderboards_module._aggregate(
        cache, cache_dir=tmp_path / "cache"
    )
    assert_frame_equal(
        frame_conditions, cache_conditions, check_row_order=False, check_exact=True
    )
    assert_frame_equal(
        frame_fills, cache_fills, check_row_order=False, check_exact=True
    )


def test_missing_cache_falls_back_to_the_frame_path(
    wallet_factor_fixture, monkeypatch
) -> None:
    calls = _spy_compact_events(monkeypatch)
    assert not Path(config.TRADER_TAPE_EVENTS_PATH).exists()
    _build()
    assert calls


def test_stale_cache_sidecar_falls_back_to_the_frame_path(
    wallet_factor_fixture, monkeypatch
) -> None:
    cache = _materialise_event_cache()
    rows = pq.ParquetFile(cache).metadata.num_rows
    cache.with_suffix(".meta.json").write_text(
        json.dumps({"data_version": "sha256:stale", "row_count": rows})
    )
    calls = _spy_compact_events(monkeypatch)
    _build()
    assert calls


def test_cache_without_a_version_marker_falls_back_to_the_frame_path(
    wallet_factor_fixture, monkeypatch
) -> None:
    cache = _materialise_event_cache()
    cache.with_suffix(".meta.json").unlink()
    calls = _spy_compact_events(monkeypatch)
    _build()
    assert calls


def test_wrong_schema_cache_falls_back_to_the_frame_path(
    wallet_factor_fixture, monkeypatch
) -> None:
    cache = _materialise_event_cache()
    pl.read_parquet(cache).drop("clv").write_parquet(cache)
    calls = _spy_compact_events(monkeypatch)
    _build()
    assert calls


def test_custom_tape_path_falls_back_to_the_frame_path(
    wallet_factor_fixture, monkeypatch, tmp_path
) -> None:
    _materialise_event_cache()
    custom_tape = tmp_path / "custom_football_moneyline_tape.parquet"
    pl.read_parquet(wallet_factor_fixture.tape).write_parquet(custom_tape)
    calls = _spy_compact_events(monkeypatch)
    _build(tape_path=custom_tape)
    assert calls


def test_custom_join_inputs_fall_back_to_the_frame_path(
    wallet_factor_fixture, monkeypatch
) -> None:
    _materialise_event_cache()
    calls = _spy_compact_events(monkeypatch)
    _build(lifecycle_path=config.LIFECYCLE_PATH)
    _build(settlement_path=config.SETTLEMENT_PATH)
    _build(results_path=config.POLYMARKET_MARKETS)
    assert len(calls) == 3


def test_role_filters_match_on_the_cache_path(
    wallet_factor_fixture, tmp_path
) -> None:
    frame_payloads = {
        "maker": _build(include_maker=False),
        "taker": _build(include_taker=False),
    }
    cache = _materialise_event_cache()
    for key, overrides in (
        ("maker", {"include_maker": False}),
        ("taker", {"include_taker": False}),
    ):
        payload = _build(**overrides)
        assert payload["months"] == frame_payloads[key]["months"]

        frame, _first, _last = leaderboards_module._compact_events(**overrides)
        frame_conditions, frame_fills = leaderboards_module._aggregate(
            frame, cache_dir=tmp_path / f"frame-{key}"
        )
        cache_conditions, cache_fills = leaderboards_module._aggregate(
            cache, cache_dir=tmp_path / f"cache-{key}", **overrides
        )
        assert_frame_equal(
            frame_conditions,
            cache_conditions,
            check_row_order=False,
            check_exact=True,
        )
        assert_frame_equal(
            frame_fills,
            cache_fills,
            check_row_order=False,
            check_exact=True,
        )


def test_unresolved_settlement_guard_keeps_a_finished_market_out_of_the_month_bucket(
    tmp_path,
) -> None:
    """A condition with ``resolved_ts`` but no settlement is not a resolved market.

    ``resolved_ts`` records the match ending, not the outcome being published.
    The month bucket filters on settlement *and* the resolution timestamp, so a
    wallet holding only such a condition must not enter the leaderboard.
    """

    def compact(
        wallet: str,
        condition_id: str,
        *,
        yes_settlement: float | None,
        timestamp: int,
    ) -> dict[str, object]:
        settlement = (
            None if yes_settlement is None else float(yes_settlement)
        )
        return {
            "wallet": wallet,
            "condition_id": condition_id,
            "timestamp": timestamp,
            "log_index": 0,
            "tx_hash": f"tx-{wallet}-{condition_id}",
            "is_yes": True,
            "is_maker": False,
            "signed_tokens": 100.0,
            "cost_usd": 60.0,
            "usd_amount": 60.0,
            "clv": None,
            "yes_settlement": settlement,
            "token_settlement": settlement,
            "resolved_ts": timestamp + 3_600,
            "side": "BUY",
            "exec_price": 0.60,
            "pre_kickoff": None,
        }

    march_first = int(datetime(2025, 3, 3, 12, tzinfo=timezone.utc).timestamp())
    march_last = int(datetime(2025, 3, 20, 12, tzinfo=timezone.utc).timestamp())
    events = pl.DataFrame(
        [
            # Settled: a real resolved market in March.
            compact(
                "0xsettled",
                "cond-settled",
                yes_settlement=1.0,
                timestamp=march_first,
            ),
            # Match finished (resolved_ts set) but the outcome is still null.
            compact(
                "0xfinished",
                "cond-finished",
                yes_settlement=None,
                timestamp=march_first + 60,
            ),
        ]
    )

    conditions, fills = leaderboards_module._aggregate(
        events, cache_dir=tmp_path / "aggregate"
    )
    assert conditions.filter(
        pl.col("wallet") == "0xfinished"
    )["resolved_ts"].is_not_null().all()
    assert conditions.filter(
        pl.col("wallet") == "0xfinished"
    )["yes_settlement"].is_null().all()

    payload = leaderboards_module._rank_payload(
        conditions,
        fills,
        first_ts=march_first,
        last_ts=march_last,
        top_k=50,
        min_resolved_markets=1,
        min_notional_usd=0.0,
        shrinkage_lambda=0.05,
    )
    month = payload["months"][-1]
    assert month["month"] == "2025-03"
    for metric in RANKING_METRICS:
        rows = month["leaderboards"][metric]
        assert [row["wallet"] for row in rows] == ["0xsettled"], metric
        assert rows[0]["resolved_markets_count"] == 1, metric

    # The unresolved wallet still traded March: it is present in the fill
    # aggregate, so its absence above is a settlement decision, not a dropout.
    assert fills.filter(pl.col("wallet") == "0xfinished").height == 1


def test_cache_tie_break_matches_the_single_as_of_ranking(
    wallet_factor_fixture, monkeypatch, tmp_path
) -> None:
    """Two fills tied on ``(timestamp, log_index)`` order by raw transaction hash."""
    tape = pl.read_parquet(wallet_factor_fixture.tape)
    # The cache keeps the hash's order-preserving 64-bit prefix, so this test
    # uses the upstream shape (``0x`` + 64 hex) instead of the fixture's
    # synthetic labels.  The mapping is order-preserving: the sorted labels map
    # to ascending prefixes, so the expected ranking is unchanged.
    labels = sorted(set(tape.get_column("transaction_hash").to_list()) | {"tx-tie-break"})
    hexes = {
        label: "0x" + f"{index:016x}" + "0" * 48
        for index, label in enumerate(labels)
    }
    tied = tape.with_columns(
        pl.col("transaction_hash").replace_strict(hexes).alias("transaction_hash")
    )
    tied_tape = pl.concat(
        [
            tied,
            tied.slice(0, 1).with_columns(
                pl.lit(hexes["tx-tie-break"]).alias("transaction_hash")
            ),
        ]
    )
    custom_tape = tmp_path / "tied_football_moneyline_tape.parquet"
    tied_tape.write_parquet(custom_tape)
    monkeypatch.setattr(config, "FOOTBALL_TAPE", custom_tape)

    _materialise_event_cache()
    payload = _build()
    events = extract_wallet_events(tape_path=custom_tape)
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
        _compare_rows(expected, payload["months"][1]["leaderboards"][metric])
