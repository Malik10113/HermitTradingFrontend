"""End-to-end tests for the factor artifact store and the builder CLI.

Everything runs on the checked-in synthetic ``wallet_factor_fixture``: the fill
tape, lifecycle, settlement and results are generated in ``tmp_path`` and every
configuration path is monkeypatched, so no test reaches the sibling repository,
the network or the real ``var/``.  Intermediate frames are never hand-crafted:
the assertions drive the real pipeline
``extract_wallet_events -> compute_trader_factors_as_of -> fit_factor_regression
-> score_traders_and_consensus`` through ``build_factor_artifacts`` and the four
read functions.

``_build()`` is memoised per (parameters, data version): the first call in the
session is a real build, later calls re-materialise those artifacts under the
current ``var/`` instead of rebuilding, so the version gate still decides when
a build must run again.
"""

from __future__ import annotations

import json
import runpy
from dataclasses import replace
from pathlib import Path

import polars as pl
import pyarrow.parquet as pq
import pytest
from polars.testing import assert_frame_equal

from backend import config
from backend.data.versions import factor_data_version
from backend.data.factors import (
    CORE_18_FACTORS,
    FACTOR_DEFINITIONS,
    build_factor_artifacts,
    compute_trader_factors_as_of,
    extract_wallet_events,
    get_factor_model_summary,
    get_market_consensus,
    get_trader_profile,
    query_top_traders,
)
from backend.data.factors import store as store_module
from backend.data.factors import tape as tape_module
from backend.data.factors.regression import FactorRegressionError, fit_factor_regression
from tests.data.conftest import (
    WALLET_FACTOR_BUILD_PARAMS,
    _FACTOR_FILES,
    reuse_or_build,
)

from tests.data import factor_contracts as contracts

REPO_ROOT = Path(__file__).resolve().parents[2]


def _build(**overrides):
    params = dict(WALLET_FACTOR_BUILD_PARAMS)
    params.update(overrides)
    return reuse_or_build("factor", build_factor_artifacts, params, _FACTOR_FILES)


def _query(**overrides):
    params = {"min_resolved_markets": 1, "min_notional_usd": 0.0}
    params.update(overrides)
    return query_top_traders(**params)


# ---------------------------------------------------------------------------
# Builder artifacts
# ---------------------------------------------------------------------------


def test_build_factor_artifacts_writes_events_panel_and_fit(wallet_factor_fixture) -> None:
    result = _build()

    assert result["data_version"].startswith("sha256:")
    assert result["snapshot_count"] >= 3
    assert result["trader_count"] == len(wallet_factor_fixture.wallets)
    assert result["observation_count"] > 30

    events = pl.read_parquet(result["events_path"])
    assert events.height == len(wallet_factor_fixture.fills) * 2 == 42
    assert "resolved_ts" in events.columns
    assert "resolved_ts_utc" in events.columns

    panel = pl.read_parquet(result["panel_path"])
    for column in (
        "snapshot_utc",
        "as_of_ts",
        "wallet",
        "rank",
        "metric",
        "metric_value",
        "resolved_markets_count",
        "factor_completeness",
        *CORE_18_FACTORS,
        *(f"{factor}_z" for factor in CORE_18_FACTORS),
    ):
        assert column in panel.columns, column
    assert set(panel["wallet"].to_list()) == set(wallet_factor_fixture.wallets)
    assert panel["resolved_markets_count"].max() > 0

    payload = json.loads(Path(result["model_fit_path"]).read_text())
    assert payload["data_version"] == result["data_version"]
    assert payload["target"] == "composite"
    assert payload["estimator"] in {"ridge", "elastic_net"}
    assert len(payload["coefficients"]) == len(CORE_18_FACTORS)
    assert len(payload["factors"]) == len(CORE_18_FACTORS)
    assert set(payload["factor_ids"] if "factor_ids" in payload else [
        item["factor_id"] for item in payload["coefficients"]
    ]) == set(CORE_18_FACTORS)
    assert isinstance(payload["fixed_effects_flat"], dict)
    assert payload["train_window"]["end_utc"] <= payload["holdout_window"]["end_utc"]


# ---------------------------------------------------------------------------
# Streaming event cache
# ---------------------------------------------------------------------------


def test_load_events_streams_the_cache_then_short_circuits(
    wallet_factor_fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = Path(config.TRADER_TAPE_EVENTS_PATH)
    assert not cache.exists()

    events = store_module._load_events()

    assert cache.exists()
    assert events.height == len(wallet_factor_fixture.fills) * 2 == 42
    eager = extract_wallet_events()
    # The cache read restores the logical contract except the raw hash, which
    # is represented by its order-preserving fingerprint.
    assert_frame_equal(
        events.drop("tx_fingerprint"), eager.drop("transaction_hash")
    )
    assert events.get_column("tx_fingerprint").equals(
        eager.select(
            tape_module._fingerprint_expr().alias("tx_fingerprint")
        ).get_column("tx_fingerprint")
    )

    # The second call is a cache hit: neither extractor may run again.
    def forbidden(*args, **kwargs):
        raise AssertionError("a cache hit must not re-extract the tape")

    monkeypatch.setattr(
        store_module, "extract_wallet_events_to_parquet", forbidden
    )
    monkeypatch.setattr(store_module, "extract_wallet_events", forbidden)
    assert_frame_equal(store_module._load_events(), events)


def test_load_events_without_write_cache_leaves_no_cache(
    wallet_factor_fixture,
) -> None:
    cache = Path(config.TRADER_TAPE_EVENTS_PATH)
    events = store_module._load_events(write_cache=False)

    assert events.height == 42
    assert not cache.exists()


def test_build_factor_artifacts_never_materialises_the_eager_event_frame(
    wallet_factor_fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    ds = wallet_factor_fixture
    calls: list[str] = []
    real_read_parquet = pl.read_parquet

    def forbidden(*args, **kwargs):
        calls.append("eager")
        raise AssertionError("build must stream the tape, never read it whole")

    def guarded_read(source, *args, **kwargs):
        if Path(source) == Path(ds.tape):
            calls.append(str(source))
            raise AssertionError("the full tape must never be read into a frame")
        return real_read_parquet(source, *args, **kwargs)

    monkeypatch.setattr(store_module, "extract_wallet_events", forbidden)
    monkeypatch.setattr(tape_module, "extract_wallet_events", forbidden)
    monkeypatch.setattr(pl, "read_parquet", guarded_read)

    result = _build()

    assert calls == []
    assert Path(result["events_path"]).exists()
    assert pl.read_parquet(result["events_path"]).height == 42
    assert result["observation_count"] > 30


def test_every_factor_populates_when_tape_feeds_compute(wallet_factor_fixture) -> None:
    events = extract_wallet_events()
    as_of = events["timestamp_utc"].max()
    factors = compute_trader_factors_as_of(as_of, events)

    assert factors.height == len(wallet_factor_fixture.wallets)
    assert factors["resolved_markets_count"].min() > 0
    for factor in CORE_18_FACTORS:
        assert factors[factor].null_count() < factors.height, factor
        assert factors[f"{factor}_z"].null_count() == 0, factor


# ---------------------------------------------------------------------------
# Read model
# ---------------------------------------------------------------------------


def test_query_top_traders_returns_the_wire_shape(wallet_factor_fixture) -> None:
    _build()
    result = _query()

    assert result["data_version"].startswith("sha256:")
    assert result["as_of_utc"].endswith("Z")
    assert result["metric"] == "shrunk_roi"
    assert result["factor_definitions"] == list(FACTOR_DEFINITIONS)
    assert result["available_snapshots"]
    assert result["traders"]

    metrics = [row["metric_value"] for row in result["traders"]]
    assert metrics == sorted(metrics, reverse=True)
    for row in result["traders"]:
        assert row["metric"] == "shrunk_roi"
        assert row["metric_value"] is not None
        assert set(row["factors"]) == set(CORE_18_FACTORS)
        assert set(row["factor_z_scores"]) == set(CORE_18_FACTORS)
        assert 0.0 <= row["factor_completeness"] <= 1.0
        assert row["normalized_weight"] >= 0.0
    total = sum(row["normalized_weight"] for row in result["traders"])
    assert total == pytest.approx(1.0)


def test_query_top_traders_works_before_the_artifacts_exist(wallet_factor_fixture) -> None:
    # Nothing is built here: the events are extracted and the model is fitted
    # on demand, proving the read path does not require a prior CLI run.
    result = _query()
    assert result["traders"]
    assert result["available_snapshots"] == []


def test_get_trader_profile_links_markets_and_factor_contributions(
    wallet_factor_fixture,
) -> None:
    _build()
    profile = get_trader_profile("0xalpha")

    assert profile["wallet"] == "0xalpha"
    assert profile["summary"]["wallet"] == "0xalpha"
    # The profile summary mirrors ``query_top_traders``: no value the
    # leaderboard computes is allowed to come back "not available".
    assert profile["summary"]["predicted_alpha"] is not None
    assert profile["summary"]["factor_completeness"] is not None
    assert "best_league" in profile["summary"]
    assert set(profile["summary"]["factors"]) == set(CORE_18_FACTORS)
    assert set(profile["summary"]["factor_z_scores"]) == set(CORE_18_FACTORS)
    leaderboard = _query(min_resolved_markets=0, min_notional_usd=0.0)
    ranked = next(
        row for row in leaderboard["traders"] if row["wallet"] == "0xalpha"
    )
    for row in profile["factor_breakdown"]:
        fid = row["factor_id"]
        assert row["z_score"] == ranked["factor_z_scores"][fid], fid
        assert row["raw_value"] == ranked["factors"][fid], fid
    assert profile["summary"]["best_league"] == ranked["best_league"]
    assert profile["summary"]["factor_completeness"] == pytest.approx(
        ranked["factor_completeness"]
    )
    assert len(profile["factor_breakdown"]) == len(CORE_18_FACTORS)
    for row in profile["factor_breakdown"]:
        assert row["factor_id"] in CORE_18_FACTORS
        assert row["unit"]
        assert isinstance(row["higher_is_better"], bool)
    # A one-wallet profile must still carry cohort z-scores (not a degenerate
    # all-zero vector) so its contributions are meaningful.
    assert any(
        item["z_score"] not in (None, 0.0) for item in profile["factor_breakdown"]
    )
    assert any(
        item["contribution"] not in (None, 0.0)
        for item in profile["factor_breakdown"]
    )
    assert profile["league_breakdown"]
    assert profile["recent_markets"]
    for row in profile["recent_markets"]:
        assert row["instrument_id"].endswith(".POLYMARKET")
        assert row["condition_id"]
        assert row["token_symbol"] in {"YES", "NO"}
        assert row["last_trade_ts_utc"].endswith("Z")

    with pytest.raises(KeyError):
        get_trader_profile("0xnot-a-wallet")


@pytest.fixture()
def causal_as_of_fixture(
    wallet_factor_fixture, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """The wallet fixture with one observed end postponed past the cutoff.

    ``resolved_ts`` is floored at ``event_date + 1 day``, so the two fixtures
    played on 2025-03-09 (``cond-lal-away``, ``cond-fl1-away``) resolve at
    2025-03-10T00:00Z even though their observed ends land earlier that
    evening.  Postponing the Bun fixture's observed end to 2025-03-11T00:00Z
    leaves exactly one outcome past the cutoff, which keeps the as-of boundary
    exercised instead of trivially including every resolution.

    The lifecycle is a shared session input, so the edit goes to a private copy
    and the configuration is pointed at it: rewriting the shared file in place
    would move the data version for every later test.
    """
    lifecycle = tmp_path / "causal_match_lifecycle.parquet"
    frame = contracts.with_postponed_end(
        pl.read_parquet(wallet_factor_fixture.lifecycle),
        contracts.POSTPONED_MATCH_KEY,
        contracts.utc(contracts.POSTPONED_RESOLVED_TS),
    )
    frame.write_parquet(lifecycle)
    monkeypatch.setattr(config, "LIFECYCLE_PATH", lifecycle)
    return replace(wallet_factor_fixture, lifecycle=lifecycle)


def test_get_factor_model_summary_honours_a_causal_as_of(
    causal_as_of_fixture,
) -> None:
    _build()
    cutoff = contracts.iso_z(contracts.STORE_AS_OF_TS)
    summary = get_factor_model_summary(as_of=cutoff)
    # No snapshot feature and no resolved outcome after the cutoff may enter
    # the fit, so both windows must end at or before it.
    assert summary["train_window"]["end_utc"] <= cutoff
    assert summary["holdout_window"]["end_utc"] <= cutoff
    # The floored 2025-03-09 legs resolve exactly at the cutoff and stay in the
    # panel; the postponed Bun match is the one outcome the cutoff must drop.
    cutoff_ts = contracts.STORE_AS_OF_TS
    resolved = {
        row["condition_id"]: row["resolved_ts"]
        for row in store_module._load_events()
        .select("condition_id", "resolved_ts")
        .unique()
        .iter_rows(named=True)
    }
    assert resolved["cond-bun-home"] > cutoff_ts
    assert resolved["cond-lal-away"] == cutoff_ts
    assert resolved["cond-fl1-away"] == cutoff_ts


def test_get_factor_model_summary_uses_the_frontend_aliases(wallet_factor_fixture) -> None:
    _build()
    summary = get_factor_model_summary()

    assert summary["estimator"] in {"ridge", "elastic_net"}
    assert summary["l2_alpha"] == 10.0
    assert summary["l1_ratio"] == 0.0
    assert len(summary["coefficients"]) == len(CORE_18_FACTORS)
    assert set(summary["train_window"]) == {"start_utc", "end_utc"}
    assert set(summary["holdout_window"]) == {"start_utc", "end_utc"}
    assert summary["train_window"]["start_utc"].endswith("Z")
    assert summary["right_censored_excluded_count"] >= 0
    # Flat ``namespace:level`` keys are what ``normaliseFactorModelSummary``
    # reads; the reference level folds into the intercept and is absent.
    assert any(key.startswith("league:") for key in summary["fixed_effects"])
    assert all(
        isinstance(value, float) for value in summary["fixed_effects"].values()
    )


def test_get_market_consensus_returns_one_row_per_condition(wallet_factor_fixture) -> None:
    _build()
    result = get_market_consensus(limit=50)

    assert result["data_version"].startswith("sha256:")
    assert result["markets"]
    conditions = [row["condition_id"] for row in result["markets"]]
    assert len(conditions) == len(set(conditions))
    for row in result["markets"]:
        assert row["match_key"]
        assert row["league"] in {"epl", "lal", "bun", "fl1"}
        assert row["leg"] in {"home", "draw", "away"}
        assert row["phase"] in {"pre_match", "in_play", "post_match", "unknown"}
        assert row["instrument_id"].endswith("-YES.POLYMARKET")
        assert 0.0 <= row["raw_crowd_prob"] <= 1.0
        assert row["participating_top_traders"] >= 0

    filtered = get_market_consensus(league="epl")
    assert {row["league"] for row in filtered["markets"]} == {"epl"}

    first = result["markets"][0]["condition_id"]
    one = get_market_consensus(condition_id=first)
    assert [row["condition_id"] for row in one["markets"]] == [first]

    assert get_market_consensus(limit=1)["markets"].__len__() == 1
    assert get_market_consensus(limit=0)["markets"] == []


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def test_builder_cli_runs_and_prints_the_data_version(
    wallet_factor_fixture, capsys
) -> None:
    module = runpy.run_path(str(REPO_ROOT / "scripts/build_trader_factors.py"))
    code = module["main"](
        ["--min-resolved-markets", "1", "--min-notional-usd", "0", "--target", "composite"]
    )
    assert code == 0
    output = capsys.readouterr().out
    assert "data_version=sha256:" in output
    assert "panel_path=" in output
    assert "snapshots=" in output


# ---------------------------------------------------------------------------
# Cross-module regression seams
# ---------------------------------------------------------------------------


def _weight_panel(weight: float) -> list[dict]:
    rows: list[dict] = []
    for index in range(32):
        row: dict[str, object] = {
            "wallet": f"0xw{index:02d}",
            "condition_id": f"cond-{index}",
            "resolved_ts": f"2025-{index % 12 + 1:02d}-01T12:00:00Z",
            "token_settlement": 1.0,
            "league": "epl",
            "leg": "home",
            "future_clv": float(index) / 10.0,
            "obs_weight": weight if index == 0 else 1.0,
        }
        row.update({fid: float(index) / 20.0 for fid in CORE_18_FACTORS})
        rows.append(row)
    return rows


def test_an_explicit_zero_weight_is_rejected_not_replaced_by_one() -> None:
    with pytest.raises(FactorRegressionError, match="strictly positive"):
        fit_factor_regression(
            _weight_panel(0.0), target="clv", weight_column="obs_weight", n_folds=0
        )
    # A positive weight on the same panel is accepted, so the failure above is
    # the zero and not some unrelated validation.
    fit_factor_regression(
        _weight_panel(1.0), target="clv", weight_column="obs_weight", n_folds=0
    )


# ---------------------------------------------------------------------------
# Event-cache sidecar and the one-pass builder
# ---------------------------------------------------------------------------


def _counting_extractor(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    calls: list[int] = []
    real = store_module.extract_wallet_events_to_parquet

    def counting(*args, **kwargs):
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(store_module, "extract_wallet_events_to_parquet", counting)
    return calls


def _forbid_extraction(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*args, **kwargs):
        raise AssertionError("a reusable event cache must not re-extract the tape")

    monkeypatch.setattr(store_module, "extract_wallet_events_to_parquet", forbidden)


def test_ensure_events_cache_adopts_a_valid_cache_without_a_sidecar(
    wallet_factor_fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = Path(config.TRADER_TAPE_EVENTS_PATH)
    assert store_module._ensure_events_cache() == cache
    meta_path = store_module._events_meta_path(cache)
    assert meta_path == cache.with_name("trader_tape_events.meta.json")
    meta_path.unlink()

    _forbid_extraction(monkeypatch)
    assert store_module._ensure_events_cache() == cache

    payload = json.loads(meta_path.read_text())
    assert payload == {
        "data_version": factor_data_version(),
        "row_count": pq.ParquetFile(cache).metadata.num_rows,
    }
    assert payload["row_count"] == 42


def test_ensure_events_cache_hits_the_sidecar_without_extracting(
    wallet_factor_fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = Path(config.TRADER_TAPE_EVENTS_PATH)
    store_module._ensure_events_cache()
    _forbid_extraction(monkeypatch)
    assert store_module._ensure_events_cache() == cache
    assert (cache.parent / "trader_tape_events.meta.json").exists()


def test_ensure_events_cache_re_extracts_a_stale_sidecar(
    wallet_factor_fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = Path(config.TRADER_TAPE_EVENTS_PATH)
    store_module._ensure_events_cache()
    meta_path = store_module._events_meta_path(cache)
    meta_path.write_text(
        json.dumps({"data_version": "sha256:stale", "row_count": 42})
    )
    calls = _counting_extractor(monkeypatch)
    assert store_module._ensure_events_cache() == cache
    assert calls
    payload = json.loads(meta_path.read_text())
    assert payload["data_version"] == factor_data_version()
    assert payload["row_count"] == 42


def test_ensure_events_cache_re_extracts_a_corrupt_sidecar(
    wallet_factor_fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = Path(config.TRADER_TAPE_EVENTS_PATH)
    store_module._ensure_events_cache()
    store_module._events_meta_path(cache).write_text("{not valid json")
    calls = _counting_extractor(monkeypatch)
    assert store_module._ensure_events_cache() == cache
    assert calls


def test_ensure_events_cache_re_extracts_a_corrupt_cache_footer(
    wallet_factor_fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = Path(config.TRADER_TAPE_EVENTS_PATH)
    store_module._ensure_events_cache()
    cache.write_bytes(b"this is not a parquet file")
    calls = _counting_extractor(monkeypatch)
    assert store_module._ensure_events_cache() == cache
    assert calls
    assert pl.read_parquet(cache).height == 42


def test_snapshot_moments_from_the_parquet_footer_match_the_frame(
    wallet_factor_fixture,
) -> None:
    _build()
    cache = Path(config.TRADER_TAPE_EVENTS_PATH)
    events = pl.read_parquet(cache)
    assert store_module._snapshot_moments(
        None, None, events_path=cache
    ) == store_module._snapshot_moments(events, None)


def _slow_build_reference() -> tuple[pl.DataFrame, pl.DataFrame, dict, list]:
    """The pre-optimisation path: one rank and one factor pass per snapshot."""
    events = store_module._read_panel_events(Path(config.TRADER_TAPE_EVENTS_PATH))
    moments = store_module._snapshot_moments(events, None)
    params = {
        "top_k": 50,
        "min_resolved_markets": 1,
        "min_notional_usd": 0.0,
        "shrinkage_lambda": 30.0,
    }
    snapshot_rows: list[dict] = []
    factor_frames: list[pl.DataFrame] = []
    for moment in moments:
        factors, ranking = store_module._factor_rows(events, moment, **params)
        factor_frames.append(factors)
        ranked = {row["wallet"]: row for row in ranking}
        moment_iso = store_module._iso(moment)
        for factor_row in factors.iter_rows(named=True):
            row = dict(factor_row)
            row.update(
                {
                    "snapshot_utc": moment_iso,
                    "rank": ranked.get(row["wallet"], {}).get("rank"),
                    "metric": ranked.get(row["wallet"], {}).get(
                        "metric", "shrunk_roi"
                    ),
                    "metric_value": ranked.get(row["wallet"], {}).get(
                        "metric_value"
                    ),
                }
            )
            snapshot_rows.append(row)
    panel = store_module._float_frame(pl.DataFrame(snapshot_rows)).sort(
        ["snapshot_utc", "wallet"]
    )
    observations = store_module._observation_rows(
        events, moments, factor_frames=factor_frames, **params
    )
    fit = store_module._fit_panel(
        observations, target="composite", l2_alpha=10.0, l1_ratio=0.0
    )
    return panel, observations, fit, moments


def _assert_payload_parity(actual, expected, path: str = "") -> None:
    if isinstance(expected, dict):
        assert isinstance(actual, dict), path
        assert set(actual) == set(expected), path
        for key in expected:
            _assert_payload_parity(actual[key], expected[key], f"{path}.{key}")
    elif isinstance(expected, list):
        assert isinstance(actual, list) and len(actual) == len(expected), path
        for index, item in enumerate(expected):
            _assert_payload_parity(actual[index], item, f"{path}[{index}]")
    elif isinstance(expected, bool) or expected is None or isinstance(expected, str):
        assert actual == expected, path
    elif isinstance(expected, (int, float)):
        assert actual == pytest.approx(expected, rel=1e-9, abs=1e-12), path
    else:
        assert actual == expected, path


def test_build_factor_artifacts_matches_the_slow_reference(
    wallet_factor_fixture,
) -> None:
    result = _build()
    panel = pl.read_parquet(result["panel_path"])
    slow_panel, slow_observations, slow_fit, moments = _slow_build_reference()

    assert result["snapshot_count"] == len(moments)
    assert result["observation_count"] == slow_observations.height
    assert result["trader_count"] == slow_panel.get_column("wallet").n_unique()
    assert_frame_equal(
        panel,
        slow_panel,
        check_exact=False,
        rel_tol=1e-9,
        abs_tol=1e-12,
    )
    payload = json.loads(Path(result["model_fit_path"]).read_text())
    expected = store_module._jsonable(
        {"data_version": result["data_version"], **slow_fit}
    )
    _assert_payload_parity(payload, expected)


def test_observation_rows_with_precomputed_condition_volume_matches(
    wallet_factor_fixture,
) -> None:
    _build()
    cache = Path(config.TRADER_TAPE_EVENTS_PATH)
    events = store_module._read_panel_events(cache)
    prepared = store_module.prepare_event_frame(cache)
    moments = store_module._snapshot_moments(events, None)
    params = {
        "top_k": 50,
        "min_resolved_markets": 1,
        "min_notional_usd": 0.0,
        "shrinkage_lambda": 30.0,
    }
    factor_frames = [
        store_module._factor_rows(events, moment, **params)[0]
        for moment in moments
    ]
    legacy = store_module._observation_rows(
        events, moments, factor_frames=factor_frames, **params
    )
    volume = store_module._condition_volume_by_moment(prepared, moments)
    fast = store_module._observation_rows(
        prepared,
        moments,
        factor_frames=factor_frames,
        condition_volume=volume,
        **params,
    )
    assert legacy.height == fast.height
    assert_frame_equal(
        legacy,
        fast,
        check_exact=False,
        rel_tol=1e-9,
        abs_tol=1e-12,
    )


def test_point_in_time_stats_reproduce_the_frame_ranking(
    wallet_factor_fixture,
) -> None:
    """The DuckDB aggregates must rank exactly like the in-memory pass."""
    cache = store_module._ensure_events_cache()
    events = store_module._read_panel_events(cache)
    moments = store_module._snapshot_moments(events, None)
    stats = store_module._point_in_time_stats(cache, moments)

    expected = store_module.rank_top_traders_many_as_of(
        events,
        moments,
        min_resolved_markets=1,
        min_notional_usd=0.0,
    )
    actual = store_module._rank_many_from_buckets(
        stats.fill_stats,
        stats.clv_stats,
        stats.condition_stats,
        epochs=stats.epochs,
        moment_dts=moments,
        metric="shrunk_roi",
        top_k=50,
        min_resolved_markets=1,
        min_notional_usd=0.0,
        shrinkage_lambda=30.0,
    )
    assert len(actual) == len(expected)
    for got, want in zip(actual, expected):
        assert [row["wallet"] for row in got] == [row["wallet"] for row in want]
        for row, expected_row in zip(got, want):
            for key, value in expected_row.items():
                if isinstance(value, float):
                    assert row[key] == pytest.approx(value, rel=1e-9, abs=1e-12)
                else:
                    assert row[key] == value


def test_point_in_time_context_matches_the_whole_frame_context(
    wallet_factor_fixture,
) -> None:
    """Every prior and the fill-size views equal the whole-frame computation."""
    from backend.data.factors.compute import (
        _condition_fill_size_map,
        _market_table,
        _population_context,
        prepare_event_frame,
    )

    cache = store_module._ensure_events_cache()
    events = store_module._read_panel_events(cache)
    moments = store_module._snapshot_moments(events, None)
    prepared = prepare_event_frame(cache)
    stats = store_module._point_in_time_stats(cache, moments)

    for index, moment in enumerate(moments):
        cutoff = int(moment.timestamp())
        window = prepared.filter(pl.col("timestamp") <= cutoff)
        expected = _population_context(
            window, _market_table(window, cutoff), cutoff
        )
        actual, sizes = store_module._point_in_time_context(stats, index)
        for key in ("roi", "pre_clv", "inplay_markout"):
            if expected[key] is None:
                assert actual[key] is None, key
            else:
                assert actual[key] == pytest.approx(
                    expected[key], rel=1e-9, abs=1e-12
                ), key
        for key in ("league", "leg", "bucket"):
            assert set(actual[key]) == set(expected[key])
            for label, value in expected[key].items():
                assert actual[key][label] == pytest.approx(
                    value, rel=1e-9, abs=1e-12
                )
        assert set(actual["condition_usd"]) == set(expected["condition_usd"])
        for condition, value in expected["condition_usd"].items():
            assert actual["condition_usd"][condition] == pytest.approx(
                value, rel=1e-9, abs=1e-12
            )
        assert set(actual["baseline_price"]) == set(expected["baseline_price"])
        for key, value in expected["baseline_price"].items():
            assert actual["baseline_price"][key] == pytest.approx(
                value, rel=1e-9, abs=1e-12
            )
        expected_sizes = _condition_fill_size_map(window)
        assert set(sizes) == set(expected_sizes)
        for condition, values in expected_sizes.items():
            assert sizes[condition].tolist() == values.tolist()
