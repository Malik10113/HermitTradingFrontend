"""Development sample profile: windowed extraction, sample sidecar, cohort cap.

The sample flags exist so a development loop can restream one month of the
football tape instead of all fifteen million fills.  They must not change what
the pipeline *computes*, only how many rows it streams:

* a window that covers the whole fixture produces the same panel and the same
  observations, byte for byte;
* a windowed extraction equals the full extraction filtered to that window,
  in the same order and with the same columns;
* the per-condition lookups stay global, so a markout that prints after the
  window is still observed (a tail markout stays non-null);
* an unsampled build's cache descriptor keeps its historical two keys, and only
  a sampled build records the window;
* ``--max-wallets`` caps each checkpoint's cohort deterministically.

Everything runs on the checked-in synthetic ``wallet_factor_fixture``.
"""

from __future__ import annotations

import json
import shutil
from datetime import datetime
from pathlib import Path

import polars as pl
import pytest
from polars.testing import assert_frame_equal

from backend import config
from backend.data.factors import build_factor_artifacts
from backend.data.factors import store as store_module
from backend.data.factors import tape as tape_module
from tests.data.conftest import WALLET_FACTOR_BUILD_PARAMS

#: The whole synthetic fixture spans 2025-02-28 .. 2025-03-09.
FULL_WINDOW_FROM = "2025-02-01T00:00:00Z"
FULL_WINDOW_TO = "2025-04-01T00:00:00Z"


def _build(**overrides):
    params = dict(WALLET_FACTOR_BUILD_PARAMS)
    params.update(overrides)
    return build_factor_artifacts(**params)


def _epoch(value: str) -> int:
    return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp())


def test_a_full_window_reproduces_the_unsampled_panel_and_observations(
    wallet_factor_fixture,
) -> None:
    baseline = _build()
    baseline_panel = pl.read_parquet(baseline["panel_path"])
    baseline_observations = pl.read_parquet(baseline["observations_path"])
    assert baseline_panel.height > 0
    assert baseline_observations.height > 0
    # Drop the observations cache so the sampled build has to recompute the
    # frame instead of being credited with a cache hit it never earned.
    shutil.rmtree(Path(config.VAR_DIR) / "cache" / "factors", ignore_errors=True)

    sampled = _build(sample_from=FULL_WINDOW_FROM, sample_to=FULL_WINDOW_TO)

    # The factor floats carry DuckDB's summation order, which is not stable
    # between two builds of any input; the values must still be the same.
    sampled_panel = pl.read_parquet(sampled["panel_path"])
    assert_frame_equal(
        sampled_panel,
        baseline_panel,
        rel_tol=1e-12,
        abs_tol=1e-15,
    )
    assert sampled["snapshot_count"] == baseline["snapshot_count"]
    assert sampled["observations_cached"] is False
    assert_frame_equal(
        pl.read_parquet(sampled["observations_path"]),
        baseline_observations,
        rel_tol=1e-12,
        abs_tol=1e-15,
    )


def test_windowed_extraction_equals_the_full_extraction_filtered(
    wallet_factor_fixture, tmp_path: Path
) -> None:
    window_from, window_to = "2025-03-01T00:00:00Z", "2025-03-09T00:00:00Z"
    full_path = tmp_path / "events_full.parquet"
    window_path = tmp_path / "events_window.parquet"
    tape_module.extract_wallet_events_to_parquet(full_path)
    tape_module.extract_wallet_events_to_parquet(
        window_path, timestamp_from=window_from, timestamp_to=window_to
    )

    full = pl.read_parquet(full_path)
    expected = full.filter(
        (pl.col("timestamp") >= _epoch(window_from))
        & (pl.col("timestamp") < _epoch(window_to))
    )
    windowed = pl.read_parquet(window_path)

    assert 0 < expected.height < full.height
    assert windowed.columns == full.columns
    assert_frame_equal(windowed, expected)


def test_a_tail_markout_stays_non_null_because_the_lookups_are_global(
    wallet_factor_fixture, tmp_path: Path
) -> None:
    """The window holds one fill whose 6h reference prints outside it."""
    window_from, window_to = "2025-03-01T00:00:00Z", "2025-03-01T13:00:00Z"
    window_path = tmp_path / "events_window.parquet"
    full_path = tmp_path / "events_full.parquet"
    tape_module.extract_wallet_events_to_parquet(
        window_path, timestamp_from=window_from, timestamp_to=window_to
    )
    tape_module.extract_wallet_events_to_parquet(full_path)

    windowed = pl.read_parquet(window_path)
    assert windowed.height > 0
    home = windowed.filter(pl.col("condition_id") == "cond-epl-home")
    assert home.height > 0
    # The reference price is a print at 16:15Z, three hours after this fill and
    # outside the window: only a global lookup can see it.
    assert home["markout_6h"].null_count() == 0
    assert home["price_yes_6h"].null_count() == 0

    stamps = set(home["timestamp"].to_list())
    full_home = pl.read_parquet(full_path).filter(
        (pl.col("condition_id") == "cond-epl-home")
        & pl.col("timestamp").is_in(sorted(stamps))
    )
    key = ["role", "wallet"]
    assert_frame_equal(
        home.select([*key, "markout_6h"]).sort(key),
        full_home.select([*key, "markout_6h"]).sort(key),
    )


def test_an_unsampled_sidecar_keeps_two_keys_and_a_sample_records_the_window(
    wallet_factor_fixture,
) -> None:
    cache = Path(config.TRADER_TAPE_EVENTS_PATH)
    meta_path = store_module._events_meta_path(cache)
    # Force the writer: the descriptor is only ever written by an extraction.
    meta_path.unlink(missing_ok=True)
    _build()

    payload = json.loads(meta_path.read_text())
    assert set(payload) == {"data_version", "row_count"}
    full_rows = payload["row_count"]
    assert full_rows == pl.read_parquet(cache).height

    window_from, window_to = "2025-03-01T00:00:00Z", "2025-03-05T00:00:00Z"
    # The window only bounds the extracted rows, so the events stage is enough
    # to observe the descriptor; the panel is deliberately not built here.
    _build(sample_from=window_from, sample_to=window_to, stages=["events"])

    sampled = json.loads(meta_path.read_text())
    assert sampled["sample"] == {
        "timestamp_from": _epoch(window_from),
        "timestamp_to": _epoch(window_to),
    }
    assert sampled["data_version"] == payload["data_version"]
    assert sampled["row_count"] == pl.read_parquet(cache).height < full_rows


def test_max_wallets_caps_the_cohort_deterministically(
    wallet_factor_fixture,
) -> None:
    # The panel is the artifact the cap changes; the fit needs a bigger cohort
    # than two wallets can supply on this fixture, so the build stops there.
    baseline = _build(stages=["panel"])
    base_panel = pl.read_parquet(baseline["panel_path"])

    capped = _build(max_wallets=2, stages=["panel"])
    capped_panel = pl.read_parquet(capped["panel_path"])

    # A checkpoint with no ranking yet has no cohort to cap, so it keeps the
    # prepared wallet universe; every ranked checkpoint keeps its top two.
    expected = (
        base_panel.filter(pl.col("rank").is_not_null() & (pl.col("rank") <= 2))
        .select("snapshot_utc", "wallet", "rank")
        .sort(["snapshot_utc", "rank"])
    )
    assert expected.height > 0
    assert_frame_equal(
        capped_panel.filter(pl.col("rank").is_not_null())
        .select("snapshot_utc", "wallet", "rank")
        .sort(["snapshot_utc", "rank"]),
        expected,
    )
    for snapshot in capped_panel["snapshot_utc"].unique().to_list():
        assert set(
            capped_panel.filter(pl.col("snapshot_utc") == snapshot)["wallet"].to_list()
        ) <= set(
            base_panel.filter(pl.col("snapshot_utc") == snapshot)["wallet"].to_list()
        )

    again = _build(max_wallets=2, stages=["panel"])
    assert Path(again["panel_path"]).read_bytes() == Path(
        capped["panel_path"]
    ).read_bytes()


def test_a_window_on_an_in_memory_tape_is_rejected(
    wallet_factor_fixture, tmp_path: Path
) -> None:
    """The eager path derives its lookups from the frame, so a window lies."""
    tape = pl.read_parquet(config.FOOTBALL_TAPE)
    with pytest.raises(ValueError, match="parquet tape path"):
        tape_module.extract_wallet_events_to_parquet(
            tmp_path / "events.parquet",
            tape_path=tape,
            timestamp_from=FULL_WINDOW_FROM,
        )
